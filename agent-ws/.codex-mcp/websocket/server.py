import asyncio
import json
import signal
import time
import sys
import takeover
from pairing import public_info
from bridge import Bridge, encode
from rollout import final_answer

TOOLS = []


def tool(name, description, required=(), **types):
    schema = dict(type="object", required=list(required), additionalProperties=False,
                  properties={k: v if isinstance(v, dict) else {"type": v} for k, v in types.items()})
    TOOLS.append(dict(name=name, description=description, inputSchema=schema))


tool("public_fingerprint", "只读查询本机 Agent ID 和 Ed25519 公钥的 SHA-256 指纹，不启动监听。")
tool("health_check", "全局监听状态和队列统计，不启动监听。")
tool("heartbeat", "首次传 start=true 申请监听，核验超时持锁者后可终止旧 MCP 并接管。后续只允许当前 owner 续期。", ["owner"],
     owner="string", start="boolean")
tool("refresh_inventory", "仅当前调度器同步 Codex 本机项目路径。省略 paths 表示读取失败，空数组表示无项目。", ["owner"],
     owner="string", paths={"type":"array", "items":{"type":"string"}})
tool("wait_for_message", "调度器先调用 heartbeat 启动。返回 heartbeat 或 renew 时继续阻塞，候选任务需 claim_task。", ["owner"],
     owner="string", seconds="integer", parallel="boolean")
tool("claim_task", "按桌面端确认的工作目录申请执行权。无项目传空串。仅 claimed 可派发。", ["owner","id","workspace"],
     owner="string", id="string", workspace="string", recoverable="boolean")
tool("begin_dispatch", "原子记录派发意图。仅收到 sending 后调用一次桌面接口。", ["owner","id"],
     owner="string", id="string", threadId="string", previous="string", source="string")
tool("recover_task", "按本地派发记录复查原轮次并回传，不重新发送任务。", ["owner","id"],
     owner="string", id="string", threadId="string", title="string", latestTurn="string",
     turnStatus="string", missing="boolean", defer="boolean")
tool("mark_thread", "关联正在处理的桌面会话。", ["owner","id","threadId"],
     owner="string", id="string", threadId="string", turnId="string")
tool("confirm_idle", "仅在确认中断任务的原会话已经结束后解除对应工作空间占用。", ["owner","id","threadId"],
     owner="string", id="string", threadId="string")
tool("finish", "传 output 或 error，或用已关联的 threadId、turnId 从本机读取终稿。saved 表示已入回传队列，unavailable 表示尚未保存。", ["owner","id"],
     owner="string", id="string", threadId="string", turnId="string", messageId="string",
     output="string", error="string")
tool("release", "结束本调度器监听，保留未确认的消息。", ["owner"], owner="string")


class Server:
    def __init__(self):
        self.bridge = Bridge(defer_queue=True)
        self.waiting = False
        self.starting = False

    async def call(self, name, args):
        b = self.bridge
        if name == "public_fingerprint":
            return public_info(b.folder)
        if name == "health_check":
            return b.status()
        owner = args.get("owner")
        if not isinstance(owner, str) or not owner:
            raise ValueError()
        if name == "heartbeat":
            if args.get("start") is True:
                if b.stop_file.exists():
                    return dict(state="stopped")
                if self.starting:
                    return dict(state="duplicate")
                if b.owner or not b.acquire(owner):
                    self.starting = True
                    try:
                        outcome = await takeover.recover(b, owner)
                    finally:
                        self.starting = False
                    if outcome == "contended":
                        return dict(state="duplicate")
                    if outcome == "duplicate":
                        status = takeover.read_status(b.folder)
                        return dict(state="duplicate", heartbeatAt=status.get("heartbeatAt"),
                                    heartbeatTimeout=status.get("heartbeatTimeout"))
                    if outcome == "stopped":
                        return dict(state="stopped")
                    if outcome in ("unverified", "locked"):
                        return dict(state="takeover_failed", reason=outcome)
                    if outcome in ("SIGTERM", "SIGKILL"):
                        b.recovery = dict(signal=outcome, at=int(time.time()))
            if not b.heartbeat(owner):
                return dict(state="expired")
            reply = dict(state="ready", seconds=b.s["heartbeat_seconds"], recovery=b.recovery, recoverable=True)
            if b.inventory:
                reply["reportSeconds"] = b.s["report_seconds"]
            return reply
        if name == "wait_for_message":
            if self.starting or self.waiting or (b.owner and b.owner != owner):
                return dict(state="duplicate")
            if not b.owner and b.stop_file.exists():
                return dict(state="stopped")
            parallel = args.get("parallel", False)
            if not parallel and not b.owner and not b.acquire(owner):
                return dict(state="duplicate")
            self.waiting = True
            lock = b.lock
            try:
                return await b.next(owner, args.get("seconds"), parallel, managed=True)
            except BaseException:
                if lock is not None:
                    await b.close(expected_lock=lock)
                raise
            finally:
                self.waiting = False
        if not b.live(owner):
            raise ValueError()
        if name == "refresh_inventory" and b.inventory:
            return await b.inventory.refresh(args.get("paths"))
        if name == "release":
            if self.waiting:
                raise ValueError()
            await b.close()
            return dict(state="released")
        if name == "claim_task":
            return b.claim(args["id"], args["workspace"], args.get("recoverable") is True)
        if name == "begin_dispatch":
            return b.begin_dispatch(args["id"],args.get("threadId"),args.get("previous"),args.get("source"))
        if name == "recover_task":
            if args.get("defer") is True:
                return b.start_recovery(args["id"])
            return await b.recover_task(owner, args)
        if name == "confirm_idle":
            return b.confirm_idle(args["id"], args["threadId"])
        if name == "mark_thread":
            return b.mark_thread(args["id"],args["threadId"],args.get("turnId"))
        if name == "finish":
            if sum(k in args for k in ("output", "error", "turnId")) != 1:
                raise ValueError()
            if "turnId" in args:
                key, thread = args["id"], args["threadId"]
                def linked():
                    return b.live(owner) and b.db.execute(
                        "SELECT 1 FROM jobs WHERE id=? AND thread=? AND status='running'",
                        (key, thread)).fetchone() is not None
                if not linked():
                    raise ValueError()
                output = await final_answer(thread, args["turnId"], args.get("messageId"))
                if output is None:
                    return dict(state="unavailable")
                if not linked():
                    raise ValueError()
                return b.finish(key, thread, output)
            return b.finish(args["id"], args.get("threadId"), args.get("output"), args.get("error"))
        raise ValueError()

    async def respond(self, msg):
        reply = dict(jsonrpc="2.0", id=msg["id"])
        method = msg.get("method")
        p = msg.get("params", {})
        try:
            if method == "initialize":
                reply["result"] = dict(protocolVersion=p["protocolVersion"], capabilities={"tools": {}},
                                       serverInfo=dict(name="agent-ws", version="2.0.0"))
            elif method == "tools/list":
                reply["result"] = dict(tools=TOOLS)
            elif method == "tools/call":
                result = await self.call(p["name"], p.get("arguments", {}))
                reply["result"] = dict(content=[dict(type="text", text=encode(result))])
            elif method == "ping":
                reply["result"] = {}
            else:
                reply["error"] = dict(code=-32601, message="Method not found")
        except Exception as exc:
            reply["result"] = dict(isError=True, content=[dict(type="text", text=type(exc).__name__)])
        print(encode(reply), flush=True)


async def main():
    server = Server()
    reader = asyncio.StreamReader(limit=8 * 1024 * 1024)
    loop = asyncio.get_running_loop()
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    calls = {}
    # 优先响应 TERM，沿用 stdio 关闭时的清理流程。
    loop.add_signal_handler(signal.SIGTERM, transport.close)
    while line := await reader.readline():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("method") == "notifications/cancelled":
            task = calls.get(msg["params"]["requestId"])
            if task:
                task.cancel()
        elif "id" in msg:
            calls[msg["id"]] = asyncio.create_task(server.respond(msg))
            calls[msg["id"]].add_done_callback(lambda _, key=msg["id"]: calls.pop(key, None))
    for task in list(calls.values()):
        task.cancel()
    await asyncio.gather(*calls.values(), return_exceptions=True)
    await server.bridge.close()


if __name__ == "__main__":
    asyncio.run(main())
