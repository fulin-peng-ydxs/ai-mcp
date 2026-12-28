"""本地 WebSocket 对端，用两条任务验证新建与续聊。"""
import asyncio
import json
import secrets
from uuid import UUID
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT/".codex-mcp/websocket"))
sys.path.insert(0, str(ROOT/"examples/mock-server"))
from trust import Trust

from websockets.asyncio.server import serve


async def main():
    prefix = secrets.token_hex(5)
    tasks = [
        dict(type="task", id=prefix+"-1", prompt="这是调度回环测试，只回复 PONG_1，无需修改文件。"),
        dict(type="task", id=prefix+"-2", prompt="续聊回环测试，只回复 PONG_2。"),
    ]
    index = 0
    finished = asyncio.get_running_loop().create_future()
    connected = False

    loop = asyncio.get_running_loop()

    def confirm(view):
        loop.remove_reader(sys.stdin)
        decision = sys.stdin.readline().strip()
        loop.create_task(trust.decide(dict(view, action="approve" if decision == "YES" else "reject")))

    async def status():
        # 不阻塞配对计时器。连接断开或审批过期时同时取消等候终端输入。
        loop.remove_reader(sys.stdin)
        view = trust.view()
        if view["status"] == "pending":
            print("请与 control.py fingerprint 核对", view["agentId"], view["fingerprint"], flush=True)
            print("确认配对并发送两条测试任务请输入 YES，其余拒绝", flush=True)
            loop.add_reader(sys.stdin, confirm, view)
        elif view["status"] in ("rejected", "revoked") and not finished.done():
            finished.set_result(False)

    trust = Trust(ROOT/"state", "ws://127.0.0.1:1897/ws", status)

    if trust.status in ("rejected", "revoked"):
        raise SystemExit("此地址已拒绝或撤销配对，请先在模拟服务中核实并允许重新申请。")

    async def handler(ws):
        nonlocal index, connected
        if connected or finished.done() or ws.request.path != "/ws" or ws.request.headers.get("Origin"):
            return await ws.close(1008)
        connected = True
        try:
            if not await trust.authenticate(ws):
                return
            await ws.send(json.dumps(tasks[index]))
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "result" and msg.get("id") in {task["id"] for task in tasks[:index+1]}:
                    await ws.send(json.dumps(dict(type="ack", id=msg["id"])))
                if msg.get("id") != tasks[index]["id"]:
                    continue
                if msg.get("type") == "error":
                    finished.set_result(False)
                    return
                if msg.get("type") != "result":
                    continue
                if msg.get("ok") is not True or str(msg.get("output")).strip() != f"PONG_{index+1}":
                    finished.set_result(False)
                    return
                thread = str(UUID(str(msg.get("threadId"))))
                if index:
                    finished.set_result(thread == tasks[index]["threadId"])
                    return
                index = 1
                tasks[index]["threadId"] = thread
                await ws.send(json.dumps(tasks[index]))
        except (ValueError, AttributeError):
            finished.set_result(False)
        finally:
            await trust.release(ws)
            connected = False

    async with serve(handler, "127.0.0.1", 1897):
        print("test peer ready", flush=True)
        if not await asyncio.wait_for(finished, 600):
            raise SystemExit("FAILED")
        print("PASS", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
