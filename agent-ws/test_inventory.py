"""隔离验证 Codex 返回值、调度上报与重连，测试不启动真实 Codex。"""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import UUID
from unittest.mock import patch

from test_peer import accept_agent, isolated_store
from websockets.asyncio.server import serve

sys.path.insert(0, ".codex-mcp/websocket")
from bridge import Bridge, request
from endpoint import config
from inventory import discover, local_projects, InvalidAgentId, installation_id
from server import Server


class ReportTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        isolated_store(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.binary = self.root / "codex"
        self.binary.write_text(f"#!{sys.executable}\n" + """
import json, os, sys, time
assert sys.argv[1:] == ['app-server', '--listen', 'stdio://']
assert 'WS_HEADERS' not in os.environ and 'PROBE_SECRET' not in os.environ
def entry(name, *levels, hidden=False):
    return dict(model=name, hidden=hidden, supportedReasoningEfforts=[
        dict(reasoningEffort=l) for l in levels])
for line in sys.stdin:
    msg = json.loads(line)
    if msg['method'] == 'initialized':
        continue
    result = {}
    if msg['method'] == 'model/list':
        assert msg['params']['includeHidden'] is False
        if os.getenv('PROBE_MODE') == 'block':
            time.sleep(20)
        if not msg['params']['cursor']:
            result = dict(data=[entry('one', 'high', 'persistent', 'low'),
                entry('private','low',hidden=True),entry('bad name','high')], nextCursor='next')
        else:
            assert msg['params']['cursor'] == 'next'
            result = dict(data=[entry('two','ultra'),entry('one','low'),entry('three','persistent')])
            if os.getenv('PROBE_MODE') == 'loop':
                result['nextCursor'] = 'next'
    print(json.dumps(dict(method='notice')),flush=True)
    print(json.dumps(dict(id=msg['id'], result=result)),flush=True)
""")
        self.binary.chmod(0o700)
        self.models = [dict(model="one", levels=["low", "high"]), dict(model="two", levels=["ultra"])]

    def test_settings_and_paths(self):
        self.assertTrue(config({})[1]["report_enabled"])
        for key, value in (("WS_AGENT_ID","bad id"), ("WS_CODEX_BIN","./cli"), ("WS_REPORT_SECONDS","29"),
                           ("WS_REPORT_PROJECTS",'{"relative":"key"}'), ("WS_REPORT_PROJECTS",'[]'),
                           ("WS_REPORT_PROJECTS",'{"//a":"https://u:p@example.org"}')):
            with self.subTest(key=key), self.assertRaises(ValueError):
                config({key:value})
        a = str(self.root)
        b = str(self.root / "b")
        Path(b).mkdir()
        allowed = config(dict(WS_REPORT_PROJECTS=json.dumps({a:"team/repo"})))[1]
        self.assertEqual(local_projects([a,b],allowed["report_projects"]),[dict(path=a,projectKey="team/repo")])
        self.assertEqual(local_projects([a,a,b,b+"/missing",str(self.binary), "relative"],None),[dict(path=b)])
        self.assertEqual(local_projects([a],{}),[])

    async def test_models(self):
        with patch.dict(os.environ, WS_TOKEN_ENV="PROBE_SECRET", PROBE_SECRET="test", WS_HEADERS="{}"):
            self.assertEqual(await discover(str(self.binary)),self.models)
        with patch.dict(os.environ, PROBE_MODE="loop"), self.assertRaises(ValueError):
            await discover(str(self.binary))
        with patch.dict(os.environ, PROBE_MODE="block"), patch("inventory.PROBE_TIMEOUT",0.15):
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(discover(str(self.binary)), 4)
        with self.assertRaises(ValueError):
            request(dict(type="task", id="test", prompt="test", thinking="persistent"))

    async def test_wire(self):
        connections = asyncio.Queue()
        async def accept(ws):
            await accept_agent(ws, self.root)
            await connections.put(ws)
            await ws.wait_closed()

        async with serve(accept,"127.0.0.1",0) as peer:
            env = dict(WS_CODEX_BIN=str(self.binary),
                       WS_URL=f"ws://127.0.0.1:{peer.sockets[0].getsockname()[1]}/ws")
            b = Bridge(self.root,lambda:config(env))
            self.addCleanup(lambda:b.db.close())
            with patch("server.Bridge",return_value=b):
                server = Server()
            async def report(**args):
                return await server.call("refresh_inventory",dict(owner="owner",**args))
            async def recv():
                return json.loads(await asyncio.wait_for(ws.recv(),4))
            try:
                info = await server.call("heartbeat",dict(owner="owner",start=True))
                self.assertEqual(info["reportSeconds"],300)
                with self.assertRaises(ValueError):
                    await server.call("refresh_inventory",dict(owner="wrong",paths=[]))
                paths = [str(self.root)]
                await report(paths=paths)
                ws = await asyncio.wait_for(connections.get(),4)
                packet = dict(type="register", agentId=(self.root/"agent-id").read_text().strip(), agentType="CODEX", maxConcurrency=3,
                              workspaces=[dict(path=paths[0])],capabilities=self.models)
                self.assertEqual(await recv(),packet)
                await report(paths=paths)
                await ws.send(json.dumps(dict(type="task",id="t",prompt="test")))
                self.assertEqual(await recv(),dict(type="accepted",id="t"))
                await report(paths=[])
                packet["workspaces"] = []
                self.assertEqual(await recv(),packet)
                await ws.close()
                ws = await asyncio.wait_for(connections.get(),4)
                self.assertEqual(await recv(),packet)
                await report()
                self.assertEqual(await recv(),dict(packet,errors=["projects_unavailable"]))
                with patch.dict(os.environ, PROBE_MODE="loop"):
                    await report(paths=paths)
                self.assertEqual(await recv(),dict(packet,errors=["models_unavailable"],capabilities=[],
                                                     workspaces=[dict(path=paths[0])]))
                b.inventory.expire()
                self.assertEqual(await recv(),dict(packet,capabilities=[],errors=["inventory_stale"]))
                await report(paths=[])
                self.assertEqual(await recv(),packet)
                self.assertEqual(b.status()["counts"],{"queued":1})
            finally:
                await b.close()

    async def test_close_during_refresh(self):
        env = dict(WS_CODEX_BIN=str(self.binary))
        b = Bridge(self.root,lambda:config(env))
        self.addCleanup(b.db.close)
        self.addAsyncCleanup(b.close)
        with patch("server.Bridge",return_value=b):
            server = Server()
        await server.call("heartbeat",dict(owner="owner",start=True))
        with patch.dict(os.environ, PROBE_MODE="block"):
            report = asyncio.create_task(server.call("refresh_inventory",dict(owner="owner",paths=[])))
            await asyncio.sleep(.15)
            self.assertFalse(report.done())
            await asyncio.wait_for(b.close(),4)
            self.assertEqual(await report,dict(state="expired"))
            self.assertIsNone(b.inventory)

    async def test_automatic_identity(self):
        env = dict(WS_CODEX_BIN=str(self.binary), WS_URL="ws://127.0.0.1:1/ws")
        identity = self.root/"agent-id"

        def make(folder):
            bridge = Bridge(folder,lambda:config(env))
            self.addCleanup(bridge.db.close)
            self.addAsyncCleanup(bridge.close)
            return bridge

        first, second = make(self.root), make(self.root)
        self.assertFalse(identity.exists())
        def check_starting(folder):
            status = json.loads((folder/"status.json").read_text())
            self.assertEqual(status["state"],"connecting")
            # unittest 进程不满足正式 server.py 入口校验。真实进程身份由接管测试验证。
            self.assertEqual(status["pid"],os.getpid())
            self.assertTrue(status["lease"])
            self.assertEqual(status["lease"],(folder/"listener.owner").read_text())
            self.assertFalse(identity.exists())
            self.assertIsNone(status["agentId"])
            return installation_id(folder)
        with patch("bridge.installation_id",side_effect=check_starting):
            self.assertTrue(first.acquire("first"))
        original = identity.read_text().strip()
        self.assertEqual(UUID(original).version,4)
        self.assertEqual(identity.stat().st_mode & 0o777,0o600)
        self.assertFalse(second.acquire("other"))
        self.assertEqual(second.status()["agentId"],original)
        self.assertTrue(second.status()["reportEnabled"])
        await first.close()
        env["WS_AGENT_ID"] = "manual-1"
        with self.assertRaisesRegex(ValueError,"WS_AGENT_ID"):
            second.acquire("blocked")
        self.assertEqual(identity.read_text().strip(),original)
        del env["WS_AGENT_ID"]
        for enabled in ("true", "false", "true"):
            env["WS_REPORT_ENABLED"] = enabled
            self.assertTrue(second.acquire("again"))
            self.assertEqual(second.status()["agentId"],original)
            self.assertEqual(identity.read_text().strip(),original)
            if enabled == "true":
                await second.inventory.refresh([])
                self.assertEqual(second.inventory.packet["agentId"],original)
            else:
                self.assertIsNone(second.inventory)
            await second.close()
        other = make(self.root/"other")
        self.assertTrue(other.acquire("different"))
        self.assertNotEqual(other.agent_id,original)
        identity.write_text("corrupt")
        with self.assertRaises(InvalidAgentId):
            second.acquire("broken")
        self.assertEqual(identity.read_text(),"corrupt")
        identity.write_text(original)
        self.assertTrue(first.acquire("repaired"))
        self.assertEqual(first.agent_id,original)
