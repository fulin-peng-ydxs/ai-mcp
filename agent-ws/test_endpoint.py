"""只访问测试进程自己的随机回环端口，不使用正式地址、密钥或队列。"""
import asyncio
import hashlib
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_peer import accept_agent, isolated_store
from websockets.asyncio.server import serve

sys.path.insert(0, ".codex-mcp/websocket")
from bridge import Bridge, config, encode
from endpoint import handshake_headers, validate_connection


class EndpointTest(unittest.TestCase):
    def test_urls(self):
        for url in ("wss://localhost/ws", "wss://10.1.2.3:1897/ws", "wss://example.com/ws?q=1",
                    "wss://[2001:db8::1]/", "wss://192.168.1.3:8443", "ws://127.0.0.1"):
            with self.subTest(url=url):
                c = dict(url=url)
                validate_connection(c)
                self.assertIs(c["loopback_only"], False)
        for url in ("ws://127.0.0.1", "wss://[::1]/ws", "ws://127.0.0.2:80"):
            validate_connection(dict(url=url,loopback_only=True))
        for url in ("ws://localhost/ws", "ws://10.1.2.3/ws", "wss://example.com/ws", "ws://[::2]/"):
            with self.assertRaises(ValueError):
                validate_connection(dict(url=url, loopback_only=True))
        for url in ("ws://10.1.2.3/ws", "ws://localhost/ws", "https://example.com", "ws:///ws", "ws://hi:123456", "ws://host:0/ws",
                    "ws://u:p@host/", "ws://host/#x", "ws://host\r\n", "ws://bad host/"):
            with self.assertRaises(ValueError):
                validate_connection(dict(url=url))
        with self.assertRaises(ValueError):
            validate_connection(dict(url="ws://localhost/",loopback_only="false"))

    def test_headers(self):
        c = dict(url="wss://example.com",token_env="TEST_WS_TOKEN",headers={"Tenant-Id":"unit"})
        validate_connection(c)
        with patch.dict(os.environ, TEST_WS_TOKEN="test"):
            self.assertEqual(handshake_headers(c)["Authorization"], "Bearer test")
        for headers in ({"Authorization":"a"}, {"Host":"x"}, {"UPGRADE":"x"}, {"SEC-WebSocket-Key":"x"},
                        {"abc":"x","ABC":"y"}, {"X-Tag":"a\r\nb"}, {"Bad Header":"x"}):
            with self.assertRaises(ValueError):
                validate_connection({**c, "headers":headers})


class ConnectionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        isolated_store(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = {key:value for key,value in os.environ.items() if not key.startswith("WS_")}
        self.env = patch.dict(os.environ, env, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def write_config(self,url):
        os.environ["WS_REPORT_ENABLED"] = "false"
        os.environ["WS_URL"] = url
        os.environ["WS_HEADERS"] = encode({"Tenant-Id":"unit","Authorization":"Bearer test"})

    async def test_url_isolation(self):
        original = "ws://127.0.0.1:1/ws"
        self.write_config(original)
        (self.root/"legacy-url.sha256").write_text(hashlib.sha256(original.encode()).hexdigest())
        b = Bridge(self.root)
        self.addCleanup(lambda: b.db.close())
        self.addAsyncCleanup(b.close)
        with patch.object(b, "network", asyncio.Event().wait):
            b.acquire("a")
            b.online = True
            self.assertNotEqual(b.db_path.name,"queue.sqlite")
            for i in ("1","2"):
                b.receive(encode(dict(type="task", id=i, prompt="test")))
            await b.next("a")
            b.finish("1","id","original")
            await b.close()
            self.write_config("wss://example.com/jobs")
            b.acquire("b")
            self.assertEqual(b.status()["counts"],{})
            self.assertEqual(b.receive(encode(dict(type="task",id="1",prompt="test")))["type"],"accepted")
            await b.close()
            self.write_config(original)
            b.acquire("c")
            b.online = True
            self.assertEqual(b.status()["counts"],{"outbox":1,"queued":1})
            self.assertEqual((await b.next("c"))["job"]["id"],"2")

    async def test_wss(self):
        cert, key = self.root/"cert.pem",self.root/"key.pem"
        await asyncio.to_thread(subprocess.run, [
            "openssl","req","-x509","-nodes","-newkey","rsa:2048","-days","1",
            "-subj","/CN=peer.test","-addext","subjectAltName=DNS:peer.test",
            "-keyout",str(key),"-out",str(cert)],check=True,capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert,key)
        os.environ["SSL_CERT_FILE"] = str(cert)
        opened = asyncio.Queue()

        async def handle(ws):
            await accept_agent(ws, self.root, b.c["url"])
            await opened.put(ws)
            await ws.wait_closed()

        # 将测试域名仅在此进程中解析到自身。保留 TLS 主机名和证书校验。
        loop = asyncio.get_running_loop()
        async def resolve(host, port, **kwargs):
            self.assertEqual(host,"peer.test")
            return [(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP,"",("127.0.0.1",port))]

        async with serve(handle,"127.0.0.1",0,ssl=ctx) as server:
            port = server.sockets[0].getsockname()[1]
            self.write_config(f"wss://peer.test:{port}/ws?source=test")
            b = Bridge(self.root)
            try:
                with patch.object(loop,"getaddrinfo",resolve):
                    b.acquire("secure")
                    ws = await asyncio.wait_for(opened.get(),5)
                    self.assertEqual(ws.request.path,"/ws?source=test")
                    self.assertEqual(ws.request.headers["Tenant-Id"],"unit")
                    self.assertEqual(ws.request.headers["Authorization"],"Bearer test")
                    await ws.send(encode(dict(type="task",id="1",prompt="ping")))
                    self.assertEqual((await b.next("secure",3))["job"]["prompt"],"ping")
                    self.assertIn("accepted",await asyncio.wait_for(ws.recv(),3))
                    b.finish("1","test","pong")
                    self.assertIn("pong",await asyncio.wait_for(ws.recv(),3))
                    await ws.close()
                    retry = await asyncio.wait_for(opened.get(),5)
                    self.assertIn("pong",await asyncio.wait_for(retry.recv(),3))
                    await retry.send(encode(dict(type="ack",id="1")))
                    for _ in range(40):
                        if b.status()["counts"] == {"acked":1}:
                            break
                        await asyncio.sleep(.02)
                    self.assertEqual(b.status()["counts"], {"acked":1})
            finally:
                await b.close()
                b.db.close()


if __name__ == "__main__":
    unittest.main()
