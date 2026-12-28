"""恢复过程中不得重发、不跨会话取结果、不因 ACK 或重启丢失关联。"""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, ".codex-mcp/websocket")
from bridge import Bridge, config, encode


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        env = patch.dict(os.environ, CODEX_HOME=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.thread = str(uuid4())
        self.path = self.root/"sessions/2026/01/01"/f"rollout-test-{self.thread}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.record("session_meta",id=self.thread)
        self.b = Bridge(self.root/"state",lambda:config({}))
        self.b.network = asyncio.Event().wait
        self.addCleanup(self.b.db.close)
        self.addAsyncCleanup(self.b.close)
        self.assertTrue(self.b.acquire("a"))
        self.b.online = True
        self.b.receive(encode(dict(type="task",id="k",prompt="original")))
        self.assertEqual(self.b.claim("k","",True)["state"],"claimed")

    def record(self, kind, **payload):
        with self.path.open("a") as out:
            print(encode(dict(type=kind,payload=payload)),file=out)

    def turn(self, turn, answer, source="source", prompt="original", method="send_message_to_thread"):
        self.record("event_msg",type="task_started",turn_id=turn)
        self.record("response_item",type="function_call_output",namespace="codex_app",name=method,
                    output=f"<codex_delegation><source_thread_id>{source}</source_thread_id><input>{prompt}</input></codex_delegation>")
        if answer is not None:
            self.record("response_item",type="message",role="assistant",phase="final_answer",
                        content=[dict(type="output_text",text=answer)])
            self.record("event_msg",type="task_complete",turn_id=turn,last_agent_message=answer)

    async def restart(self):
        await self.b.close()
        self.assertTrue(self.b.acquire("b"))
        self.b.online = True
        self.b.heartbeat("b")

    def result(self):
        row = self.b.db.execute("SELECT result FROM jobs WHERE id='k'").fetchone()
        return json.loads(row[0]) if row[0] else None

    async def test_prepared_requeues_once(self):
        await self.restart()
        self.assertEqual(self.b.candidate()["job"]["id"],"k")
        self.b.claim("k","",True)
        self.assertEqual(self.b.begin_dispatch("k")["state"],"sending")
        with self.assertRaises(ValueError):
            self.b.begin_dispatch("k")
        await self.restart()
        self.assertIsNone(self.b.candidate())
        self.assertEqual(self.b.status()["counts"],{"recovering":1})

    async def test_resume_retrieves_exact_turn_not_later_reply(self):
        self.b.begin_dispatch("k",self.thread,"prior","source")
        self.turn("prior","not this")
        self.turn("own","correct")
        self.turn("later","not this either")
        await self.restart()
        args = dict(id="k",threadId=self.thread,latestTurn="later",turnStatus="completed")
        self.assertEqual((await self.b.recover_task("b",args))["state"],"saved")
        self.assertEqual(self.result()["output"],"correct")
        await self.restart()
        self.assertEqual(self.b.status()["counts"],{"outbox":1})
        self.assertFalse(self.b.holds)
        self.b.receive(encode(dict(type="ack",id="k")))
        self.assertEqual(self.b.receive(encode(dict(type="task",id="k",prompt="original"))),self.result())

    async def test_wrong_source_or_prompt_never_match(self):
        self.b.begin_dispatch("k",self.thread,"prior","source")
        await self.restart()
        for wrong in (dict(source="different"),dict(prompt="different"),dict(method="create_thread")):
            self.path.unlink()
            self.record("session_meta",id=self.thread)
            self.turn("prior","prior")
            self.turn("wrong","unrelated",**wrong)
            self.turn("later","also unrelated")
            state = await self.b.recover_task("b",dict(id="k",threadId=self.thread))
            self.assertEqual(state["state"],"pending")
            self.assertIsNone(self.result())

    async def test_pending_then_another_restart(self):
        plan = self.b.begin_dispatch("k",source="source")
        self.turn("own",None,method="create_thread")
        await self.restart()
        args = dict(id="k",threadId=self.thread,title=plan["title"])
        with self.assertRaises(ValueError):
            await self.b.recover_task("b",dict(args,title="other"))
        self.assertEqual((await self.b.recover_task("b",args))["state"],"pending")
        await self.restart()
        self.assertEqual(self.b.recoveries["k"]["threadId"],self.thread)
        self.record("event_msg",type="turn_aborted",turn_id="own")
        self.assertEqual((await self.b.recover_task("b",args))["state"],"saved")
        self.assertEqual(self.result()["error"],"turn_interrupted")

    async def test_unknown_opt_in_only(self):
        self.b.begin_dispatch("k")
        await self.restart()
        self.b.db.execute("UPDATE jobs SET updated=0")
        self.assertEqual((await self.b.recover_task("b",dict(id="k",missing=True)))["state"],"pending")
        self.b.s["auto_release_unknown"] = True
        self.assertEqual((await self.b.recover_task("b",dict(id="k",missing=False)))["state"],"pending")
        self.assertEqual((await self.b.recover_task("b",dict(id="k",missing=True)))["state"],"saved")
        self.assertEqual(self.result()["error"],"dispatch_unknown_check_before_retry")
        self.assertFalse(self.b.holds)
