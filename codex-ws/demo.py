"""本地 WebSocket 对端，用两条任务验证新建与续聊。"""
import asyncio
import json
import secrets
from websockets.asyncio.server import serve


async def main():
    prefix = secrets.token_hex(5)
    finished = asyncio.Event()
    first = dict(type="task", id=prefix+"-1", threadId="00000000-0000-4000-8000-000000000001",
                 prompt="这是调度回环测试，只回复 PONG_1，无需修改文件。", model="gpt-6.3-astra", thinking="low")
    second = dict(type="task", id=prefix+"-2", prompt="续聊回环测试，只回复 PONG_2。",reasoningEffort="low")
    tasks = [first, second]
    index = 0

    async def handler(ws):
        nonlocal index
        if ws.request.path != "/ws" or ws.request.headers.get("Origin"):
            return await ws.close(1008)
        print("connected",flush=True)
        await ws.send(json.dumps(tasks[index]))
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("id") != tasks[index]["id"]:
                continue
            print(msg, flush=True)
            if msg.get("type") == "error":
                finished.set()
                return
            if msg.get("type") != "result":
                continue
            await ws.send(json.dumps(dict(type="ack",id=msg["id"])))
            if msg.get("output","").strip() != "PONG_"+str(index+1):
                print("FAILED",flush=True)
                finished.set()
                return
            if not index:
                second["threadId"] = msg["threadId"]
                index = 1
                await ws.send(json.dumps(second))
            else:
                print("PASS" if second["threadId"] == msg["threadId"] else "FAILED",flush=True)
                finished.set()
                return

    async with serve(handler,"127.0.0.1",1897):
        print("test peer ready",flush=True)
        await asyncio.wait_for(finished.wait(), 600)


if __name__ == "__main__":
    asyncio.run(main())
