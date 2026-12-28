"""只使用临时会话和本机随机端口。"""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from test_peer import accept_agent, isolated_store
from websockets.asyncio.server import serve

sys.path.insert(0, ".codex-mcp/websocket")
from bridge import Bridge, config, encode
from rollout import _read, final_answer
from server import Server


class RolloutTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        isolated_store(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.thread, self.turn = str(uuid4()), str(uuid4())
        self.path = self.root / "sessions/2026/12/22" / f"rollout-test-{self.thread}.jsonl"
        self.path.parent.mkdir(parents=True)
        env = patch.dict(os.environ, CODEX_HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.record("session_meta", id=self.thread)
        self.record("event_msg", type="task_started", turn_id=str(uuid4()))
        self.message("旧轮次")
        self.record("event_msg", type="task_started", turn_id=self.turn)
        self.message("中间进度", phase="commentary")

    def record(self, kind, **payload):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(encode(dict(type=kind, payload=payload)) + "\n")

    def message(self, *parts, phase="final_answer"):
        self.record("response_item", type="message", role="assistant", status="completed",
                    id="msg", phase=phase, content=[dict(type="output_text", text=s) for s in parts])

    def complete(self, text):
        self.record("event_msg", type="task_complete", turn_id=self.turn, last_agent_message=text)

    async def test_mismatches_and_incomplete_records(self):
        self.message("正文")
        self.assertIsNone(_read(self.path, self.thread, self.turn, "msg"))
        self.complete("正文")
        self.assertIsNone(_read(self.path, self.thread, self.turn, "wrong"))
        self.assertIsNone(_read(self.path, str(uuid4()), self.turn, "msg"))
        self.assertIsNone(_read(self.path, self.thread, str(uuid4()), "msg"))
        with self.assertRaises(ValueError):
            await final_answer("../*", self.turn)

    async def test_no_final(self):
        self.complete("中间进度")
        self.assertIsNone(_read(self.path, self.thread, self.turn, None))

    async def test_conflicting_final(self):
        self.message("部分正文")
        self.complete("部分正文和结尾")
        self.assertIsNone(_read(self.path, self.thread, self.turn, "msg"))

    async def test_delayed_completion(self):
        self.record("event_msg", type="item_completed", turn_id=self.turn,
                    item=dict(type="AgentMessage", id="msg", phase="final_answer",
                              content=[dict(type="Text", text="终稿")]))
        asyncio.get_running_loop().call_later(.05, self.complete, "终稿")
        self.assertEqual(await final_answer(self.thread, self.turn, "msg"), "终稿")

    async def test_long_websocket_result(self):
        parts = ["  开头\n", "中🌙a\n" * 35000, "末尾\n"]
        text = "".join(parts)
        self.message(*parts)
        self.complete(text)
        connections = asyncio.Queue()
        async def accept(ws):
            await accept_agent(ws, self.root/"state")
            await connections.put(ws)
            await ws.wait_closed()
        async with serve(accept, "127.0.0.1", 0) as peer:
            url = f"ws://127.0.0.1:{peer.sockets[0].getsockname()[1]}/ws"
            b = Bridge(self.root / "state", lambda: config({"WS_URL": url, "WS_REPORT_ENABLED":"false"}))
            with patch("server.Bridge", return_value=b):
                server = Server()
            args = dict(owner="test", id="long", threadId=self.thread)
            try:
                self.assertTrue(b.acquire("test"))
                ws = await asyncio.wait_for(connections.get(), 4)
                await ws.send(encode(dict(type="task", id="long", prompt="test")))
                self.assertEqual(json.loads(await asyncio.wait_for(ws.recv(), 4))["type"], "accepted")
                self.assertEqual((await b.next("test", 1))["state"], "task")
                await server.call("mark_thread", args)
                with self.assertRaises(ValueError):
                    await server.call("finish", dict(args, threadId=str(uuid4()), turnId=self.turn))
                saved = await server.call("finish", dict(args, turnId=self.turn, messageId="msg"))
                self.assertEqual(saved, {"state":"saved"})
                result = json.loads(await asyncio.wait_for(ws.recv(), 4))
                self.assertEqual(result["output"], text)
                await ws.send(encode(dict(type="ack", id="long")))
                for _ in range(100):
                    if b.status()["counts"].get("acked"):
                        break
                    await asyncio.sleep(.01)
                self.assertEqual(b.status()["counts"], {"acked":1})
            finally:
                await b.close()
                b.db.close()
