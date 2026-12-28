"""Codex WebSocket 本地测试对端。只转发页面明确提交的任务。"""
import argparse
import asyncio
from collections import OrderedDict
from datetime import datetime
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


class Console:
    def __init__(self, port, state=ROOT.parents[1]/"state"):
        self.host = f"127.0.0.1:{port}"
        self.origin = "http://" + self.host
        self.worker = None
        self.registration = None
        self.pages = set()
        self.jobs = OrderedDict()
        self.trust = Trust(state, f"ws://{self.host}/ws", self.status)
        self.owners = {}

    def online(self):
        return self.worker is not None and self.trust.allowed(self.worker)

    async def status(self):
        await self.notify(dict(type="status", online=self.online(), trust=self.trust.view()))

    def route(self, conn, req):
        # 只有本机页面可发任务。MCP 是无 Origin 的非浏览器客户端。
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

    async def notify(self, event):
        if self.pages:
            data = encode(event)
            await asyncio.gather(*(page.send(data) for page in self.pages.copy()), return_exceptions=True)

    async def record(self, packet):
        job = self.jobs[packet["id"]]
        event = dict(type="packet", time=datetime.now().isoformat(timespec="milliseconds"), data=packet)
        job.append(event)
        await self.notify(event)

    async def handle_panel(self, ws):
        self.pages.add(ws)
        try:
            await ws.send(encode(dict(type="snapshot", online=self.online(), trust=self.trust.view(),
                                      registration=self.registration if self.online() else None,
                                      events=[e for job in self.jobs.values() for e in job])))
            async for raw in ws:
                try:
                    # MCP 的校验函数返回队列正文，在线路上还需要 task 类型。
                    data = json.loads(raw)
                    if isinstance(data, dict) and data.get("type") == "trust":
                        try:
                            if not await self.trust.decide(data):
                                await ws.send(encode(dict(type="notice", message="配对状态已变化，请核对当前设备。")))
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
                if key in self.jobs:
                    await ws.send(encode(dict(type="notice", message="任务 ID 已存在，请生成新 ID。")))
                    continue
                # 仅在内存保留最近 100 条，未完成的请求不能被移除。
                if len(self.jobs) >= 100:
                    old = next((k for k, v in self.jobs.items() if v and
                                v[-1]["data"]["type"] in ("ack", "error")), None)
                    if not old:
                        await ws.send(encode(dict(type="notice", message="有 100 个任务未完成，请稍后再发。")))
                        continue
                    del self.jobs[old]
                    del self.owners[old]
                else:
                    old = None
                self.jobs[key] = []
                self.owners[key] = self.trust.binding
                if old:
                    await self.notify(dict(type="forget", id=old))
                await self.record(task)
                try:
                    if worker is not self.worker or not self.online():
                        await self.notify(dict(type="notice", message="执行端已变化，未派发该任务。"))
                        continue
                    await worker.send(encode(task))
                except ConnectionClosed:
                    await self.notify(dict(type="notice", message=f"{key} 发送状态不明，请核对原会话后再试。"))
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
                if not isinstance(key, str) or key not in self.jobs:
                    if kind == "error" and key is None:
                        await self.notify(dict(type="notice", message="Codex 拒绝了消息，未提供任务 ID。"))
                    continue
                if self.owners[key] != self.trust.binding:
                    return await ws.close(1008, "wrong_owner")
                history = self.jobs[key]
                if kind not in ("accepted", "result", "error"):
                    continue
                if not any(e["data"]["type"] == kind for e in history):
                    await self.record(packet)
                if kind == "result" and self.trust.allowed(ws):
                    ack = dict(type="ack", id=key)
                    await ws.send(encode(ack))
                    if history[-1]["data"]["type"] != "ack":
                        await self.record(ack)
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
    args = parser.parse_args()
    console = Console(args.port)
    async with serve(console.handle, "127.0.0.1", args.port, process_request=console.route,
                     max_size=None, server_header=None):
        print(f"模拟服务已启动   {console.origin}/   按 Ctrl+C 停止", flush=True)
        if args.open:
            webbrowser.open(console.origin + "/")
        # 由上下文管理器统一关闭监听和已建立的 WebSocket。
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except OSError as error:
        raise SystemExit(f"无法启动本地服务，请检查端口是否已被占用。{error}")
