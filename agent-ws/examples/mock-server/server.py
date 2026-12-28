"""Codex WebSocket 本地测试对端。只转发页面明确提交的任务。"""
import argparse
import asyncio
import secrets
import sqlite3
from http import HTTPStatus
import json
from pathlib import Path
import sys
import webbrowser

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

ROOT = Path(__file__).resolve().parent
MCP = ROOT.parents[1] / ".codex-mcp" / "websocket"
sys.path.insert(0, str(MCP))
from bridge import request, encode
from trust import Trust
from journal import Journal
import pairing


class Console:
    def __init__(self, port, state=ROOT.parents[1]/"state", tenant=""):
        self.host = f"127.0.0.1:{port}"
        self.origin = "http://" + self.host
        self.worker = None
        self.registration = None
        self.pages = set()
        self.panel_token = secrets.token_urlsafe(32)
        self.trust = Trust(state, f"ws://{self.host}/ws", self.status, tenant)
        self.journal = Journal(state / f"mock-{self.trust.namespace}.sqlite")

    def online(self):
        return self.worker is not None and self.trust.allowed(self.worker)

    async def status(self):
        await self.notify(dict(type="status", online=self.online(), trust=self.trust.view()))

    def route(self, conn, req):
        # Host 和 Origin 只用于过滤来源，管理连接还须单独认证。
        if req.headers.get_all("Host") != [self.host]:
            return conn.respond(HTTPStatus.FORBIDDEN, "Invalid host")
        if req.path in ("/", "/index.html"):
            response = conn.respond(HTTPStatus.OK, (ROOT / "index.html").read_text(encoding="utf-8"))
            del response.headers["Content-Type"]
            response.headers["Content-Type"] = "text/html; charset=utf-8"
            response.headers["Cache-Control"] = "no-store"
            response.headers["Content-Security-Policy"] = (
                f"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                f"connect-src ws://{self.host}; img-src data:; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'none'")
            return response
        if req.path not in ("/ws", "/panel"):
            return conn.respond(HTTPStatus.NOT_FOUND, "Not found")
        expected = [self.origin] if req.path == "/panel" else []
        if req.headers.get_all("Origin") != expected:
            return conn.respond(HTTPStatus.FORBIDDEN, "Invalid origin")
        if req.headers.get("Upgrade", "").lower() != "websocket":
            return conn.respond(HTTPStatus.BAD_REQUEST, "WebSocket required")

    async def send_page(self, page, data):
        # 慢页面不能拖住配对、撤销或业务回执。重新登录后可从持久化快照恢复。
        try:
            await asyncio.wait_for(page.send(data), 3)
        except TimeoutError:
            self.pages.discard(page)
            await page.close(1013, "slow_panel")
        except ConnectionClosed:
            self.pages.discard(page)

    async def notify(self, event):
        if self.pages:
            data = encode(event)
            await asyncio.gather(*(self.send_page(page, data) for page in self.pages.copy()))

    async def handle_panel(self, ws):
        try:
            login = await pairing.frame(ws, 5)
            token = login.get("token")
            if (login.get("type") != "login" or not isinstance(token, str) or not token.isascii()
                    or not secrets.compare_digest(token, self.panel_token)):
                raise pairing.AuthError("panel_unauthorized")
        except (pairing.AuthError, TimeoutError):
            return await ws.close(4401, "panel_unauthorized")
        except ConnectionClosed:
            return
        self.pages.add(ws)
        try:
            await ws.send(encode(dict(type="snapshot", online=self.online(), trust=self.trust.view(),
                                      registration=self.registration if self.online() else None,
                                      events=self.journal.snapshot())))
            async for raw in ws:
                try:
                    # MCP 的校验函数返回队列正文，在线路上还需要 task 类型。
                    data = json.loads(raw)
                    if isinstance(data, dict) and data.get("type") == "trust":
                        try:
                            if not await self.trust.decide(data):
                                message = ("配对已生效，如需停止请撤销信任。"
                                           if data.get("action") == "cancel" and self.trust.status == "trusted"
                                           else "配对状态已变化，请核对当前设备。")
                                await ws.send(encode(dict(type="notice", message=message)))
                        except OSError:
                            await ws.send(encode(dict(type="notice", message="保存信任状态失败，请检查本地目录权限。")))
                        continue
                    task = {"type": "task", **request(data)}
                except (ValueError, TypeError, RecursionError):
                    await ws.send(encode(dict(type="notice", message="参数无效，请检查任务 ID、会话 ID、目录和消息。")))
                    continue
                key = task["id"]
                worker = self.worker
                if not self.online():
                    await ws.send(encode(dict(type="notice", message="Codex 已断开，本次未发送。")))
                    continue
                try:
                    old, event = self.journal.reserve(task, self.trust.binding)
                except ValueError as exc:
                    await ws.send(encode(dict(type="notice", message=str(exc))))
                    continue
                except sqlite3.Error:
                    await ws.send(encode(dict(type="notice", message="任务记录保存失败，未派发。")))
                    continue
                # 归属提交后到发起发送之间不让出执行权，避免切换执行端。
                try:
                    await worker.send(encode(task))
                except ConnectionClosed:
                    await self.notify(dict(type="notice", message=f"{key} 发送状态不明，请核对原会话后再试。"))
                if old:
                    await self.notify(dict(type="forget", id=old))
                await self.notify(event)
        except ConnectionClosed:
            pass
        finally:
            self.pages.discard(ws)

    async def handle(self, ws):
        if ws.request.path == "/panel":
            return await self.handle_panel(ws)
        try:
            if not await self.trust.authenticate(ws):
                return
            self.worker = ws
            await self.status()
            async for raw in ws:
                if not self.trust.allowed(ws):
                    return
                try:
                    packet = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(packet, dict):
                    continue
                key, kind = packet.get("id"), packet.get("type")
                if (packet.get("agentId", self.trust.binding["agentId"]) != self.trust.binding["agentId"]
                        or packet.get("agentType", "CODEX") != "CODEX"):
                    return await ws.close(1008, "identity_conflict")
                if kind == "register":
                    if not packet.get("agentId") or not packet.get("agentType"):
                        return await ws.close(1008, "missing_identity")
                    # 仅保存当前连接的最后一份清单，不进入任务历史和 ACK 流程。
                    self.registration = packet
                    await self.notify(packet)
                    continue
                if kind == "error" and key is None:
                    await self.notify(dict(type="notice", message="Codex 拒绝了消息，未提供任务 ID。"))
                    continue
                if not isinstance(key, str) or kind not in ("accepted", "result", "error"):
                    continue
                binding = self.trust.binding
                try:
                    event = self.journal.record(packet, binding)
                except ValueError as exc:
                    if str(exc) == "wrong_owner":
                        await self.notify(dict(type="notice", message="收到无归属或归属不符的消息，未确认。"))
                        continue
                    return await ws.close(1008, "result_conflict")
                if event:
                    await self.notify(event)
                if kind == "result" and self.trust.allowed(ws):
                    # result 已提交。重复投递时仍须重发 ACK，但事件只记录一次。
                    ack = dict(type="ack", id=key)
                    await ws.send(encode(ack))
                    event = self.journal.record(ack, binding)
                    if event:
                        await self.notify(event)
        except sqlite3.Error:
            await ws.close(1011, "journal_error")
        except ConnectionClosed:
            # 撤销、策略拒绝和异常断线同样释放本次会话。
            pass
        finally:
            if self.worker is ws:
                self.worker = self.registration = None
            await self.trust.release(ws)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=1897)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--tenant", default="", help="本机演示使用的固定 Tenant-Id")
    args = parser.parse_args()
    if not args.tenant.isascii() or args.tenant.strip() != args.tenant or not args.tenant.isprintable():
        parser.error("invalid tenant")
    console = Console(args.port, tenant=args.tenant)
    async with serve(console.handle, "127.0.0.1", args.port, process_request=console.route,
                     max_size=None, server_header=None):
        # 片段不会出现在 HTTP 请求中。无浏览器时只把入口写入同一用户的私有文件。
        link = console.origin + "/#" + console.panel_token
        entry = console.trust.folder / f"panel-{args.port}.json"
        pairing.write_json(entry, dict(url=link))
        try:
            print(f"模拟服务已启动，管理入口保存在 {entry}，按 Ctrl+C 停止", flush=True)
            if args.open:
                webbrowser.open(link)
            await asyncio.Future()
        finally:
            entry.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except OSError as error:
        raise SystemExit(f"无法启动本地服务，请检查端口是否已被占用。{error}")
