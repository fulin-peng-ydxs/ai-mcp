"""使用隔离队列和缩短的计时窗口验证调度器失联及接管。"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, ".codex-mcp/websocket")
from bridge import Bridge, config, encode
from server import Server


class HeartbeatTests(unittest.IsolatedAsyncioTestCase):
    def make(self):
        b = Bridge(self.root, lambda: self.settings)
        b.network = asyncio.Event().wait
        self.addCleanup(b.db.close)
        self.addAsyncCleanup(b.close)
        with patch("server.Bridge", return_value=b):
            return Server()

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = config({})
        self.settings[1].update(heartbeat_seconds=.04, heartbeat_timeout_seconds=.2)
        self.a, self.b = self.make(), self.make()
        self.start = dict(owner="first", start=True)
        self.other = dict(owner="other", start=True)
        self.wait = dict(owner="first", parallel=True)
        self.assertEqual((await self.a.call("heartbeat", self.start))["state"], "ready")

    async def test_abandoned_after_wait_and_takeover(self):
        self.assertEqual((await self.a.call("wait_for_message", self.wait))["state"], "heartbeat")
        self.assertEqual((await self.b.call("heartbeat", self.other))["state"], "duplicate")
        for _ in range(4):
            self.assertEqual((await self.a.call("heartbeat", dict(owner="stranger")))["state"], "expired")
            await self.b.call("health_check", {})
            await asyncio.sleep(.06)
        self.assertFalse(self.a.bridge.lock)
        self.assertEqual(json.loads((self.root/"status.json").read_text())["state"], "heartbeat_expired")
        self.assertEqual((await self.b.call("heartbeat", self.other))["state"], "ready")
        self.assertEqual((await self.a.call("wait_for_message", self.wait))["state"], "expired")
        with self.assertRaises(ValueError):
            await self.a.call("release", dict(owner="first"))
        self.assertTrue(self.b.bridge.live("other"))

    async def test_cancel_is_immediate(self):
        t = asyncio.create_task(self.a.call("wait_for_message", self.wait))
        await asyncio.sleep(.01)
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t
        self.assertEqual((await self.b.call("heartbeat", self.other))["state"], "ready")

    async def test_late_timer_cannot_close_new_owner(self):
        b = self.a.bridge
        old = (b.lock, b.deadline)
        await self.a.call("release", dict(owner="first"))
        await self.a.call("heartbeat", self.other)
        b.expire(*old)
        await b.close(expected_lock=old[0])
        self.assertTrue(b.live("other"))

    async def test_keepalive_and_idle_exit(self):
        for _ in range(8):
            self.assertEqual((await self.a.call("wait_for_message", self.wait))["state"], "heartbeat")
        self.assertTrue(self.a.bridge.live("first"))
        self.assertEqual((await self.b.call("heartbeat", self.other))["state"], "duplicate")
        self.a.bridge.s["on_timeout"] = "exit"
        self.a.bridge.idle_until = None
        self.a.bridge.s["heartbeat_seconds"] = .15
        self.a.bridge.s["heartbeat_timeout_seconds"] = .6
        states = []
        for _ in range(9):
            states.append((await self.a.call("wait_for_message", dict(self.wait,seconds=1)))["state"])
            if states[-1] == "exit":
                break
        self.assertIn("heartbeat",states)
        self.assertEqual(states[-1],"exit")
        self.assertIsNone(self.a.bridge.lock)

    async def test_active_loss_preserves_queued_work(self):
        self.a.bridge.online = True
        for key in ["running", "pending"]:
            self.a.bridge.receive(encode(dict(type="task",id=key,prompt=key)))
        await self.a.call("claim_task", dict(owner="first",id="running",workspace=""))
        await asyncio.sleep(.27)
        self.assertEqual((await self.b.call("heartbeat",self.other))["state"], "ready")
        self.assertEqual(self.b.bridge.status()["counts"], {"outbox":1,"queued":1})
        self.assertIsNone(self.b.bridge.candidate())
        self.b.bridge.online = True
        self.assertEqual(self.b.bridge.candidate()["job"]["id"], "pending")
        with self.assertRaises(ValueError):
            await self.a.call("finish",dict(id="running",owner="first",output="stale"))
        result = self.b.bridge.db.execute("SELECT result FROM jobs WHERE id='running'").fetchone()[0]
        self.assertEqual(json.loads(result)["error"], "interrupted_check_before_retry")

    async def test_deadline_during_long_block(self):
        # 模拟等待调用超过预期仍未返回。
        self.a.bridge.s["heartbeat_seconds"] = 20
        reply = await asyncio.wait_for(self.a.call("wait_for_message",self.wait),1)
        self.assertEqual(reply["state"], "expired")
        self.assertEqual((await self.b.call("heartbeat",self.other))["state"], "ready")
