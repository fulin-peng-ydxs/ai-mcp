"""使用真实 WebSocket 和模拟器，仅替换单元测试的系统密钥库。"""
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from test_peer import isolated_store
import pairing
from bridge import Bridge, config, encode

path = Path(__file__).resolve().parent / "examples/mock-server"
sys.path.append(str(path))
spec = importlib.util.spec_from_file_location("mock_console", path/"server.py")
mock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mock)


class PairingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.values = isolated_store(self)
        self.peer = await serve(self.handle, "127.0.0.1", 0, process_request=lambda c,r:self.console.route(c,r))
        self.addAsyncCleanup(self.peer.wait_closed)
        self.addCleanup(self.peer.close)
        self.port = self.peer.sockets[0].getsockname()[1]
        self.console = mock.Console(self.port, self.root)
        self.url = self.console.trust.url

    async def handle(self, ws):
        await self.console.handle(ws)

    async def wait(self, condition):
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(.02)

    def client(self, url=None):
        settings = config(dict(WS_URL=url or self.url, WS_RETRY_SECONDS="1"))
        b = Bridge(self.root, lambda:settings)
        self.addCleanup(b.db.close)
        self.addAsyncCleanup(b.close)
        self.assertTrue(b.acquire("test"))
        b.inventory.publish([dict(path="/private/project")],[],[])
        return b

    def decision(self, op):
        return dict(self.console.trust.view(), action=op)

    async def test_gate_reconnect_revoke(self):
        b = self.client()
        trust = self.console.trust
        await self.wait(lambda:b.auth == "pending")
        self.assertEqual(trust.status,"pending")
        self.assertIsNone(self.console.registration)
        self.assertFalse(self.console.online())
        self.assertEqual(trust.view()["fingerprint"],pairing.public_info(self.root)["fingerprint"])
        self.assertEqual(b.status()["authentication"], "pending")
        # 模拟重启前的一条待回传和一条排队任务。
        for i in ("old","queued"):
            b.receive(encode(dict(type="task",id=i,prompt="local")))
        b.db.execute("UPDATE jobs SET status='outbox', result=? WHERE id='old'",
                     (encode(dict(type="result",id="old",output="private")),))
        self.assertIsNone(b.candidate())
        self.assertEqual(b.claim("queued","")["state"], "deferred")
        async with connect(self.url.replace("/ws","/panel"),origin=self.console.origin) as panel:
            self.assertFalse(json.loads(await panel.recv())["online"])
            await panel.send(encode(dict(type="task",id="early",prompt="denied")))
            self.assertEqual(json.loads(await panel.recv())["type"],"notice")
            self.assertNotIn("early",self.console.jobs)
        old = self.decision("approve")
        self.assertFalse(await trust.decide(dict(old, fingerprint="wrong")))
        self.assertTrue(await trust.decide(old))
        self.assertFalse(await trust.decide(old))
        await self.wait(lambda:self.console.registration)
        self.assertEqual(b.candidate()["job"]["id"],"queued")
        self.assertEqual(self.console.registration["agentId"],b.agent_id)
        public = pairing.public_info(self.root)
        await b.close()
        await self.wait(lambda:not trust.socket)
        self.console = mock.Console(self.port, self.root)
        b = self.client()
        await self.wait(lambda:self.console.registration)
        self.assertTrue(self.console.online())
        self.assertEqual(pairing.public_info(self.root), public)
        self.assertFalse(await self.console.trust.decide(old))
        self.assertTrue(await self.console.trust.decide(self.decision("revoke")))
        await self.wait(lambda:b.auth=="revoked")
        self.assertEqual(mock.Console(self.port,self.root).trust.status,"revoked")
        self.assertFalse(self.console.online())
        self.assertIsNone(b.candidate())
        self.assertIsNone(self.console.registration)
        self.assertTrue(await self.console.trust.decide(self.decision("review")))
        await self.wait(lambda:b.auth=="pending")
        self.assertTrue(await self.console.trust.decide(self.decision("reject")))
        await self.wait(lambda:b.auth=="rejected")
        self.assertFalse(b.online)

    async def test_wrong_key_and_replay(self):
        key = Ed25519PrivateKey.generate()
        hello = dict(type="hello",protocol="agent-ws/1",agentType="CODEX",agentId=str(uuid4()),
                     publicKey=pairing.b64(key.public_key().public_bytes_raw()),clientNonce=secrets.token_hex(32))
        async with connect(self.url) as ws:
            await ws.send(encode(hello))
            self.assertEqual(await pairing.frame(ws),{"type":"pending"})
            await self.wait(lambda:self.console.trust.status=="pending")
            self.assertTrue(await self.console.trust.decide(self.decision("approve")))
            msg = await pairing.frame(ws)
            self.assertEqual(msg["purpose"],"pair")
            fields = ["agent-ws/1","pair",hashlib.sha256(self.url.encode()).hexdigest(),"CODEX",
                      hello["agentId"],hello["publicKey"],hello["clientNonce"],msg["nonce"]]
            proof = dict(type="proof",nonce=msg["nonce"],signature=pairing.b64(key.sign(encode(fields).encode())))
            await ws.send(encode(proof))
            self.assertEqual((await pairing.frame(ws))["type"],"authenticated")
            async with connect(self.url) as other:
                await other.send(encode(dict(hello,publicKey=pairing.b64(secrets.token_bytes(32)))))
                self.assertEqual((await pairing.frame(other))["reason"],"identity_conflict")
                self.assertTrue(self.console.online())
            await ws.send(encode(dict(type="register",agentType="CODEX",agentId=str(uuid4()))))
            await ws.wait_closed()
            self.assertIsNone(self.console.registration)
        await self.wait(lambda:not self.console.trust.socket)
        async with connect(self.url) as ws:
            await ws.send(encode(hello))
            retry = await pairing.frame(ws)
            self.assertEqual(retry["purpose"], "auth")
            self.assertNotEqual(retry["nonce"],msg["nonce"])
            await ws.send(encode(dict(proof,nonce=retry["nonce"])))
            self.assertEqual((await pairing.frame(ws))["reason"],"invalid_proof")
            self.assertFalse(self.console.online())

    async def test_no_fallback_or_premature_business(self):
        received = []
        async def legacy(ws):
            received.append(await pairing.frame(ws))
            await ws.send(encode(dict(type="task", id="forbidden", prompt="early")))
            await ws.wait_closed()
        async with serve(legacy,"127.0.0.1",0) as listener:
            b = self.client(f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/ws")
            await self.wait(lambda:b.auth=="invalid_challenge")
            self.assertEqual(b.status()["counts"],{})
            self.assertEqual(set(received[0]),{"type","protocol","agentType","agentId","publicKey","clientNonce"})
            await b.close()

    async def test_refuse_save_failure_and_key_loss(self):
        b = self.client()
        await self.wait(lambda:b.auth=="pending")
        original = pairing.write_json
        def save(path, data):
            if path.name.startswith("pair-"):
                raise PermissionError()
            original(path,data)
        with patch.object(pairing,"write_json",save):
            await self.console.trust.decide(self.decision("approve"))
            await self.wait(lambda:not self.console.trust.socket)
        self.assertFalse(self.console.online())
        self.assertFalse(self.console.trust.record)
        await b.close()
        self.values.clear()
        b = self.client()
        await self.wait(lambda:b.auth=="key_missing")
        self.assertFalse(b.online)
        self.assertFalse(self.values)


    async def test_reconnect_reads_store_and_disconnect_requeues_claim(self):
        b = self.client()
        await self.wait(lambda:b.auth=="pending")
        await self.console.trust.decide(self.decision("approve"))
        await self.wait(lambda:b.online)
        b.receive(encode(dict(type="task",id="prepared",prompt="local")))
        self.assertEqual(b.claim("prepared","",True)["state"], "claimed")
        original = self.values.copy()
        self.values.clear()
        await self.console.worker.close()
        await self.wait(lambda:not b.online)
        self.assertEqual(b.begin_dispatch("prepared")["state"],"deferred")
        self.assertIsNone(b.candidate())
        self.assertEqual(b.status()["counts"],{"queued":1})
        await self.wait(lambda:b.auth=="key_missing")
        self.assertFalse(self.console.online())
        self.values.update(original)
        await self.wait(lambda:b.online)
        self.assertEqual(b.candidate()["job"]["id"],"prepared")

    async def test_no_inventory_or_result_until_verified(self):
        first = asyncio.Event()
        packets = []
        async def impostor(ws):
            hello = await pairing.frame(ws)
            packets.append(hello["type"])
            await ws.send('{"type":"pending"}')
            first.set()
            # 本机其它服务即使占用了端口并照抄协议，也无法伪造共享目录的确认。
            binding = pairing.check_hello(hello, url)
            msg = pairing.challenge_for(binding,"pair")
            await asyncio.sleep(.08)
            await ws.send(encode(msg))
            async for raw in ws:
                packets.append(json.loads(raw)["type"])
        async with serve(impostor,"127.0.0.1",0) as listener:
            url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/ws"
            b = self.client(url)
            await asyncio.wait_for(first.wait(),3)
            b.db.execute("INSERT INTO jobs(id,status,result) VALUES('old','outbox',?)",
                         (encode(dict(type="result",id="old",output="private")),))
            b.flush.set()
            await self.wait(lambda:b.auth=="local_peer_unverified")
            await b.close()
            self.assertEqual(packets,["hello"])
            self.assertEqual(b.status()["counts"],{"outbox":1})

    async def test_cancel_and_retry(self):
        key = Ed25519PrivateKey.generate()
        hello = dict(type="hello",protocol="agent-ws/1",agentType="CODEX",agentId=str(uuid4()),
                     publicKey=pairing.b64(key.public_key().public_bytes_raw()),clientNonce=secrets.token_hex(32))
        async with connect(self.url) as ws:
            await ws.send(encode(hello))
            self.assertEqual(await pairing.frame(ws),{"type":"pending"})
            await self.wait(lambda:self.console.trust.status=="pending")
            old = self.decision("approve")
            self.assertTrue(await self.console.trust.decide(old))
            self.assertEqual((await pairing.frame(ws))["purpose"],"pair")
            self.assertTrue(await self.console.trust.decide(self.decision("cancel")))
            await ws.wait_closed()
        await self.wait(lambda:not self.console.trust.socket)
        self.assertFalse(self.console.trust.record)
        async with connect(self.url) as ws:
            await ws.send(encode(dict(hello,clientNonce=secrets.token_hex(32))))
            self.assertEqual(await pairing.frame(ws),{"type":"pending"})
            self.assertFalse(await self.console.trust.decide(old))
            await ws.send(encode(dict(type="register",agentId=hello["agentId"],agentType="CODEX")))
            self.assertEqual((await pairing.frame(ws))["type"],"denied")
        self.assertFalse(self.console.online())
        self.assertIsNone(self.console.registration)
