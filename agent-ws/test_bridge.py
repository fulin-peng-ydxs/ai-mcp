import asyncio
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from test_peer import accept_agent, isolated_store
from websockets.asyncio.server import serve

sys.path.insert(0, ".codex-mcp/websocket")
from bridge import Bridge, encode, config



class Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        isolated_store(self)
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.instances = []

    def new(self):
        c, settings = config({"WS_REPORT_ENABLED":"false","WS_URL":"ws://127.0.0.1:1/ws","WS_HEADERS":'{"X-Client-Id":"test-01"}'})
        b = Bridge(self.folder, load_config=lambda: (c, settings))
        self.instances.append(b)
        return b

    async def asyncTearDown(self):
        for b in self.instances:
            await b.close()
            b.db.close()
        self.temp.cleanup()

    async def test_singleton_timeout_stop_and_recovery(self):
        a, b = self.new(), self.new()
        a.c["url"] = b.c["url"] = "ws://127.0.0.1:1/ws"
        self.assertTrue(a.acquire("first"))
        self.assertEqual((await b.next("second"))["state"], "duplicate")
        self.assertEqual((await a.next("first",1))["state"], "renew")
        a.online = True  # 下文直接注入已认证的队列消息。
        self.assertEqual(a.receive("null")["type"],"error")
        self.assertEqual(a.receive('{"type":"task","id":"a","prompt":"x"}')["type"],"accepted")
        self.assertEqual(a.receive('{"type":"task","id":"a","prompt":"y"}')["error"],"id_conflict")
        self.assertEqual((await a.next("first"))["job"]["prompt"],"x")
        await a.close()
        b.s["on_timeout"] = "exit"
        self.assertEqual((await b.next("second",1))["state"],"exit")
        self.assertEqual(b.receive('{"type":"task","id":"a","prompt":"x"}')["error"],"interrupted_check_before_retry")
        b.stop_file.touch()
        self.assertEqual((await b.next("third"))["state"],"stopped")

    async def test_headers_and_permissions(self):
        b = self.new()
        self.assertEqual(b.receive(encode(dict(type="task",id="x",prompt="ping",approvalMode="full")))["error"],
                         "unsupported_approval_mode")
        self.assertEqual(b.status()["counts"], {})
        self.assertEqual(config({"WS_HEADERS":'{"X-Client-Id":"unit"}'})[0]["headers"], {"X-Client-Id":"unit"})
        for value in ({"Host":"untrusted"}, {"X-Client-Id":"abc\r\nX-Unknown: value"}, {"X-Client-Id":9}):
            with self.assertRaises(ValueError):
                config({"WS_HEADERS":encode(value)})

    async def test_workspace_ownership_and_restart(self):
        b = self.new()
        with patch.object(b, "network", asyncio.Event().wait):
            self.assertTrue(b.acquire("owner"))
            b.online = True
            b.s["max_concurrency"] = 2
            alias = self.folder/"alias"
            alias.symlink_to(self.folder, target_is_directory=True)
            for path in ("relative", "/a/../b", "", None):
                self.assertEqual(b.receive(encode(dict(type="task", id="bad", prompt="x",
                                                     workspace=path)))["error"], "invalid_request")
            for key in ["a1","a2","b","c"]:
                b.receive(encode(dict(type="task", id=key, prompt=key)))
            self.assertEqual(b.claim("a1",str(self.folder))["state"],"claimed")
            self.assertEqual(b.claim("a2",str(alias))["state"],"deferred")
            self.assertEqual(b.candidate()["job"]["id"],"b")
            self.assertEqual(b.claim("b","")["state"],"claimed")
            self.assertEqual(b.candidate()["state"],"busy")
            self.assertEqual(b.claim("c","/C")["state"],"deferred")
            b.stop_file.touch()
            self.assertEqual((await b.next("owner",parallel=True))["state"],"stopping")
            self.assertEqual(b.claim("c","/C")["state"],"stopping")
            self.assertEqual(b.status()["counts"],{"running":2,"queued":2})
            b.db.execute("UPDATE jobs SET thread=id WHERE status='running'")
            await b.close()
            b.stop_file.unlink()
            self.assertTrue(b.acquire("restart"))
            b.online = True
            self.assertEqual(b.status()["counts"],{"outbox":2,"queued":2})
            self.assertIsNone(b.candidate())
            self.assertEqual(b.status()["workspaceHolds"],2)
            with self.assertRaises(ValueError):
                b.confirm_idle("a1","other")
            b.confirm_idle("b","b")
            self.assertEqual(b.claim("a2",str(alias))["state"],"deferred")
            b.confirm_idle("a1","a1")
            self.assertEqual(b.candidate()["job"]["id"],"a2")
            self.assertEqual(b.claim("a2","")["state"],"claimed")
            self.assertEqual(b.claim("c","")["state"],"deferred")
            pending = asyncio.create_task(b.next("restart",parallel=True))
            await asyncio.sleep(.02)
            self.assertFalse(pending.done())
            b.finish("a2",None,"ok")
            self.assertEqual((await asyncio.wait_for(pending,1))["job"]["id"],"c")

    async def test_legacy_queue_hold(self):
        b = self.new()
        self.assertFalse(b.has_workspace())
        b.receive(encode(dict(type="task",id="old",prompt="old")))
        b.db.execute("UPDATE jobs SET status='running',thread='linked' WHERE id='old'")
        with patch.object(b,"network",asyncio.Event().wait):
            b.acquire("upgrade")
            b.online = True
            self.assertTrue(b.has_workspace())
            b.receive(encode(dict(type="task",id="later",prompt="later")))
            self.assertIsNone(b.candidate())
            self.assertEqual(b.claim("later",str(self.folder))["state"],"deferred")
            b.receive(encode(dict(type="ack",id="old")))
            b.db.execute("UPDATE jobs SET updated=0 WHERE id='old'")
            self.assertEqual((await b.next("upgrade",parallel=True))["state"],"recheck")
            self.assertEqual(b.status()["workspaceHolds"],1)
            b.confirm_idle("old","linked")
            self.assertEqual(b.claim("later",str(self.folder))["state"],"claimed")

    async def test_real_socket(self):
        b = self.new()
        conn = asyncio.Queue()
        async def on_connect(ws):
            await accept_agent(ws, self.folder)
            await conn.put(ws)
            await ws.wait_closed()
        async with serve(on_connect, "127.0.0.1", 0) as server:
            b.c["url"] = "ws://127.0.0.1:%s/ws" % server.sockets[0].getsockname()[1]
            self.assertTrue(b.acquire("a"))
            ws = await asyncio.wait_for(conn.get(),5)
            self.assertEqual(ws.request.headers["X-Client-Id"],"test-01")
            monitor = self.new()
            for i in ["1","2","2","3"]:
                await ws.send(encode(dict(type="task",id=i,prompt="原文"+i)))
                self.assertEqual(json.loads(await ws.recv())["type"],"accepted")
            self.assertTrue(monitor.status()["online"])
            self.assertEqual((await b.next("a"))["job"]["id"],"1")
            self.assertEqual((await b.next("a"))["state"],"inflight")
            b.finish("1","abc","结果")
            result = json.loads(await ws.recv())
            self.assertEqual(result["output"],"结果")
            await ws.close()
            ws = await asyncio.wait_for(conn.get(),5)
            self.assertEqual(ws.request.headers["X-Client-Id"],"test-01")
            self.assertEqual(json.loads(await ws.recv()),result)
            await ws.send('{"type":"ack","id":"1"}')
            for i in ("2","3"):
                self.assertEqual((await b.next("a"))["job"]["id"],i)
                b.finish(i,"abc","ok")
                self.assertEqual(json.loads(await ws.recv())["id"],i)
                await ws.send(encode(dict(type="ack",id=i)))
            await asyncio.sleep(.1)
            self.assertEqual(b.status()["counts"],{"acked":3})
            await b.close()


if __name__ == "__main__":
    unittest.main()
