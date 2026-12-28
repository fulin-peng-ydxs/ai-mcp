"""使用真实 WebSocket 和模拟器，仅替换单元测试的系统密钥库。"""
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import sqlite3
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from test_peer import isolated_store
import pairing
from bridge import Bridge, config, encode
from endpoint import queue_file

real_worker = pairing.run_worker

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

    def client(self, url=None, headers=None):
        settings = config(dict(WS_URL=url or self.url, WS_RETRY_SECONDS="1", WS_HEADERS=encode(headers or {})))
        b = Bridge(self.root, lambda:settings)
        self.addCleanup(lambda:b.db.close())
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
        # 预置已知身份的历史队列，未收到回执不能打开该库。
        binding = self.console.trust.binding
        history = queue_file(self.root, self.url, binding=binding)
        b.select_queue(history)
        for i in ("old","queued"):
            b.receive(encode(dict(type="task",id=i,prompt="local")))
        b.db.execute("UPDATE jobs SET status='outbox', result=? WHERE id='old'",
                     (encode(dict(type="result",id="old",output="private")),))
        b.select_queue(self.root / b.queue_name)
        self.assertNotEqual(b.db_path, history)
        self.assertIsNone(b.candidate())
        self.assertEqual(b.claim("queued","")["state"], "deferred")
        async with connect(self.url.replace("/ws","/panel"),origin=self.console.origin) as panel:
            await panel.send(encode(dict(type="login",token=self.console.panel_token)))
            self.assertFalse(json.loads(await panel.recv())["online"])
            await panel.send(encode(dict(type="task",id="early",prompt="denied")))
            self.assertEqual(json.loads(await panel.recv())["type"],"notice")
            self.assertEqual(self.console.journal.snapshot(), [])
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
        hello = dict(type="hello",protocol="agent-ws/2",agentType="CODEX",agentId=str(uuid4()),
                     publicKey=pairing.b64(key.public_key().public_bytes_raw()),clientNonce=secrets.token_hex(32))
        async with connect(self.url) as ws:
            await ws.send(encode(hello))
            self.assertEqual(await pairing.frame(ws),{"type":"pending"})
            await self.wait(lambda:self.console.trust.status=="pending")
            self.assertTrue(await self.console.trust.decide(self.decision("approve")))
            msg = await pairing.frame(ws)
            self.assertEqual(msg["purpose"],"pair")
            fields = ["agent-ws/2","pair",hashlib.sha256(self.url.encode()).hexdigest(),msg["scopeId"],"CODEX",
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
            binding = pairing.check_hello(hello, url, pairing.endpoint_id("test"))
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
        hello = dict(type="hello",protocol="agent-ws/2",agentType="CODEX",agentId=str(uuid4()),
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

    async def approve(self, b):
        await self.wait(lambda:b.auth == "pending")
        self.assertTrue(await self.console.trust.decide(self.decision("approve")))
        await self.wait(lambda:b.online and self.console.registration)

    async def panel(self):
        ws = await connect(self.url.replace("/ws","/panel"), origin=self.console.origin)
        self.addAsyncCleanup(ws.close)
        await ws.send(encode(dict(type="login",token=self.console.panel_token)))
        self.assertEqual((await pairing.frame(ws))["type"], "snapshot")
        return ws

    async def submit(self, b, key):
        ws = await self.panel()
        await ws.send(encode(dict(type="task",id=key,prompt="local")))
        await self.wait(lambda:b.candidate() is not None)
        self.assertEqual(b.claim(key, "", True)["state"], "claimed")
        self.assertEqual(b.begin_dispatch(key)["state"], "sending")
        await ws.close()

    async def test_panel_requires_current_secret(self):
        token = self.console.panel_token
        self.console = mock.Console(self.port,self.root)
        for packet in (dict(type="task",id="bad",prompt="bad"), dict(type="login",token=token),
                       dict(type="login",token="无效")):
            async with connect(self.url.replace("/ws","/panel"),origin=self.console.origin) as panel:
                await panel.send(encode(packet))
                with self.assertRaises(ConnectionClosed):
                    await panel.recv()
                self.assertEqual(panel.close_code,4401)
                self.assertFalse(self.console.pages)
        await self.panel()
        self.assertEqual(len(self.console.pages),1)
        self.assertFalse(self.console.journal.snapshot())

    async def test_cancel_after_commit_and_revoke_during_receipt(self):
        b = self.client()
        trust = self.console.trust
        await self.wait(lambda:b.auth == "pending")
        ws = trust.socket
        send = ws.send
        held = asyncio.Event()
        release = asyncio.Event()
        cancel = {}
        async def delay(raw):
            if json.loads(raw)["type"] == "challenge":
                cancel.update(self.decision("cancel"))
            if json.loads(raw)["type"] == "authenticated":
                held.set()
                await release.wait()
            await send(raw)
        with patch.object(ws, "send", delay):
            try:
                await trust.decide(self.decision("approve"))
                await asyncio.wait_for(held.wait(), 3)
                self.assertEqual(trust.status, "trusted")
                self.assertFalse(await trust.decide(cancel))
                self.assertTrue(await trust.decide(self.decision("revoke")))
            finally:
                release.set()
        await self.wait(lambda:trust.socket is None)
        self.assertFalse(b.online)
        self.assertEqual(mock.Console(self.port,self.root).trust.status, "revoked")

    async def test_scope_isolation_and_credential_rotation(self):
        headers = {"Tenant-Id":"A","Authorization":"Bearer first"}
        self.console = mock.Console(self.port,self.root,"A")
        b = self.client(headers=headers)
        await self.approve(b)
        await self.submit(b,"same")
        original = b.db_path
        b.receive(encode(dict(type="task",id="queued",prompt="local")))
        await self.console.worker.close()
        await self.wait(lambda:not b.online)
        b.finish("same",None,"A")
        await b.close()
        self.console = mock.Console(self.port,self.root,"B")
        other = self.client(headers={"Tenant-Id":"B"})
        await self.approve(other)
        self.assertNotEqual(original,other.db_path)
        self.assertEqual(other.status()["counts"],{})
        self.assertIsNone(other.candidate())
        await self.submit(other,"same")
        other.finish("same",None,"B")
        await self.wait(lambda:other.status()["counts"] == {"acked":1})
        self.assertEqual([e["data"]["output"] for e in self.console.journal.snapshot()
                          if e["data"]["type"]=="result"], ["B"])
        await other.close()
        self.console = mock.Console(self.port,self.root,"A")
        rotated = self.client(headers={"tenant-id":"A","Authorization":"Bearer rotated"})
        await self.wait(lambda:rotated.online and rotated.status()["counts"]=={"acked":1,"queued":1})
        self.assertEqual(rotated.db_path,original)
        self.assertEqual(rotated.candidate()["job"]["id"],"queued")
        self.assertEqual([e["data"]["output"] for e in self.console.journal.snapshot()
                          if e["data"]["type"]=="result"], ["A"])

    async def test_same_headers_changed_server_scope_fails_closed(self):
        b = self.client()
        await self.approve(b)
        original = b.db_path
        await self.console.worker.close()
        await self.wait(lambda:self.console.trust.socket is None)
        self.console.trust.scope = secrets.token_hex(32)
        self.console.trust.binding = None
        self.console.trust.status = "idle"
        await self.wait(lambda:b.auth=="pending")
        self.assertTrue(await self.console.trust.decide(self.decision("approve")))
        await self.wait(lambda:b.auth=="scope_changed")
        self.assertFalse(b.online)
        self.assertEqual(b.db_path,original)
        self.assertIsNone(self.console.registration)

    async def test_sender_failure_reauthenticates_and_drains(self):
        b = self.client()
        await self.approve(b)
        await self.submit(b,"retry")
        old = self.console.worker
        b.db.execute("PRAGMA busy_timeout=10")
        b.finish("retry", None, "delivered")
        blocker = sqlite3.connect(b.db_path)
        try:
            blocker.execute("BEGIN EXCLUSIVE")
            b.flush.set()
            await self.wait(lambda:b.auth=="queue_error")
            self.assertFalse(b.online)
            self.assertIsNone(b.candidate())
        finally:
            blocker.close()
        await self.wait(lambda:b.online and b.status()["counts"] == {"acked":1})
        self.assertIsNot(self.console.worker,old)
        self.assertEqual(self.console.registration["agentId"], b.agent_id)

    async def test_restart_before_result_and_lost_ack(self):
        b = self.client()
        b.s["max_pending"] = 1
        await self.approve(b)
        await self.submit(b,"restart")
        await self.console.worker.close()
        await self.wait(lambda:not b.online)
        b.finish("restart",None,"survived")
        self.console = mock.Console(self.port,self.root)
        await self.wait(lambda:b.status()["counts"] == {"acked":1})
        await self.console.worker.close()
        await self.wait(lambda:not b.online)
        # 模拟最后的 ACK 没有到达客户端，服务端重启后应再次确认。
        b.db.execute("UPDATE jobs SET status='outbox' WHERE id='restart'")
        self.console = mock.Console(self.port,self.root)
        await self.wait(lambda:b.status()["counts"] == {"acked":1})
        self.assertEqual([e["data"]["type"] for e in self.console.journal.snapshot()],
                         ["task","accepted","result","ack"])
        await self.submit(b,"next")

    async def test_evicted_result_still_checks_owner_and_content(self):
        journal = self.console.journal
        owner = dict(agentId="test")
        for i in range(101):
            journal.reserve(dict(type="task",id=str(i)),owner)
            journal.record(dict(type="result",id=str(i)),owner)
            journal.record(dict(type="ack",id=str(i)),owner)
        self.assertEqual(len(journal.snapshot()),300)
        packet = dict(type="result",id="0")
        self.assertIsNone(journal.record(packet,owner))
        with self.assertRaisesRegex(ValueError,"wrong_owner"):
            journal.record(packet,dict(agentId="other"))
        with self.assertRaisesRegex(ValueError,"result_conflict"):
            journal.record(dict(packet,output="changed"),owner)
        with self.assertRaises(ValueError):
            journal.reserve(dict(type="task",id="0"),owner)

    async def test_key_worker_timeout_reaped_then_retry(self):
        fallback = pairing.run_worker
        marker = self.root / "pid"
        async def delayed(folder, request):
            if not marker.exists():
                return await real_worker(folder,request)
            return await fallback(folder,request)
        command = (sys.executable,"-c","import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(30)", str(marker))
        with patch.object(pairing,"worker_command",return_value=command), patch.object(pairing,"KEY_SECONDS",.5), \
                patch.object(pairing,"run_worker",delayed):
            b = self.client()
            await self.wait(lambda:b.auth=="key_store_timeout")
            with self.assertRaises(ProcessLookupError):
                os.kill(int(marker.read_text()),0)
            self.assertFalse(b.online)
            await self.approve(b)

    async def test_disconnect_cancels_signer(self):
        marker = self.root / "pid"
        command = (sys.executable,"-c","import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(30)", str(marker))
        b = self.client()
        await self.wait(lambda:b.auth=="pending")
        with patch.object(pairing,"worker_command",return_value=command), patch.object(pairing,"run_worker",real_worker):
            await self.console.trust.decide(self.decision("approve"))
            await self.wait(marker.exists)
            await self.console.trust.socket.close()
            await self.wait(lambda:b.auth=="offline")
            with self.assertRaises(ProcessLookupError):
                os.kill(int(marker.read_text()),0)
        await self.approve(b)

    async def test_mismatched_scope_receipt_blocks_business_then_recovers(self):
        legacy = self.root / f"queue-{pairing.endpoint_id(self.url)}.sqlite"
        with sqlite3.connect(legacy) as db:
            db.execute("CREATE TABLE jobs(id TEXT,status TEXT)")
            db.execute("INSERT INTO jobs VALUES('legacy','queued')")
        db.close()
        b = self.client()
        await self.wait(lambda:b.auth=="pending")
        ws = self.console.trust.socket
        send = ws.send
        async def changed(raw):
            msg = json.loads(raw)
            if msg["type"] == "authenticated":
                raw = encode(dict(msg,scopeId=secrets.token_hex(32)))
            await send(raw)
        with patch.object(ws,"send",changed):
            await self.console.trust.decide(self.decision("approve"))
            await self.wait(lambda:b.auth=="invalid_receipt")
            self.assertIsNone(self.console.registration)
            self.assertFalse(b.online)
        await self.wait(lambda:b.online and self.console.registration)
        self.assertEqual(b.status()["counts"],{})
        self.assertNotEqual(b.db_path,legacy)
        with sqlite3.connect(legacy) as db:
            self.assertEqual(db.execute("SELECT * FROM jobs").fetchall(),[("legacy","queued")])
        db.close()

    async def test_result_write_failure_retries_without_early_ack(self):
        b = self.client()
        await self.approve(b)
        await self.submit(b, "storage")
        journal = self.console.journal
        original = journal.record
        def fail(packet, binding):
            if packet["type"] == "result":
                raise sqlite3.OperationalError("simulated storage error")
            return original(packet, binding)
        with patch.object(journal,"record", fail):
            b.finish("storage",None,"confirmed")
            await self.wait(lambda:not b.online)
            self.assertEqual(b.status()["counts"],{"outbox":1})
            self.assertFalse(any(e["data"]["type"]=="ack" for e in journal.snapshot()))
        await self.wait(lambda:b.online and b.status()["counts"]=={"acked":1})
        self.assertEqual(journal.snapshot()[-1]["data"]["type"],"ack")
