"""本地 WebSocket 对端，用两条任务验证新建与续聊。"""
import asyncio
import json
import secrets
from uuid import UUID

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

    async def handler(ws):
        nonlocal index, connected
        if connected or finished.done() or ws.request.path != "/ws" or ws.request.headers.get("Origin"):
            return await ws.close(1008)
        connected = True
        try:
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
            connected = False

    async with serve(handler, "127.0.0.1", 1897):
        print("test peer ready", flush=True)
        if not await asyncio.wait_for(finished, 600):
            raise SystemExit("FAILED")
        print("PASS", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
