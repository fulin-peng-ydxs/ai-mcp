"""不连接真实对端，在隔离目录测试注册入口、停止标记与 JSON-RPC。"""
from pathlib import Path
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import unittest


class ProtocolTest(unittest.TestCase):
    def test_isolated(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            service = root/".codex-mcp/websocket"
            service.mkdir(parents=True)
            for name in ("bridge.py", "endpoint.py", "inventory.py", "pairing.py", "rollout.py", "takeover.py", "server.py", "run.sh"):
                shutil.copy2(Path(".codex-mcp/websocket")/name,service/name)
            (root/".venv").symlink_to(sys.prefix, target_is_directory=True)
            env = {key:value for key,value in os.environ.items() if not key.startswith("WS_")}
            env["WS_URL"] = "ws://127.0.0.1:1/ws"
            (root/"state").mkdir()
            (root/"state/STOP").touch()
            proc = subprocess.Popen([service/"run.sh"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    env=env, text=True)
            def rpc(i, method, **params):
                msg = dict(jsonrpc="2.0",method=method,params=params)
                if i:
                    msg["id"] = i
                print(json.dumps(msg),file=proc.stdin,flush=True)
                if i:
                    self.assertTrue(select.select([proc.stdout],[],[],4)[0])
                    reply = json.loads(proc.stdout.readline())
                    self.assertEqual(reply["id"],i)
                    return reply["result"]
            try:
                self.assertEqual(rpc(1,"initialize",protocolVersion="2024-11-05")["serverInfo"]["name"],"agent-ws")
                rpc(None,"notifications/initialized")
                names = [t["name"] for t in rpc(2,"tools/list")["tools"]]
                self.assertIn("public_fingerprint", names)
                info = rpc(7,"tools/call",name="public_fingerprint")
                self.assertEqual(json.loads(info["content"][0]["text"]), {"state":"not_initialized"})
                self.assertFalse((root/"state/agent-id").exists())
                self.assertIn("claim_task", names)
                self.assertIn("confirm_idle", names)
                self.assertIn("begin_dispatch", names)
                self.assertIn("recover_task", names)
                self.assertIn("heartbeat", names)
                self.assertIn("refresh_inventory", names)
                health = json.loads(rpc(3,"tools/call",name="health_check")["content"][0]["text"])
                self.assertFalse(health["online"])
                self.assertEqual(health["maxConcurrency"], 3)
                reply = rpc(5,"tools/call",name="heartbeat",arguments={"owner":"test","start":True})
                self.assertEqual(json.loads(reply["content"][0]["text"])["state"],"stopped")
                reply = rpc(4,"tools/call",name="wait_for_message",arguments={"owner":"test"})
                self.assertEqual(json.loads(reply["content"][0]["text"])["state"],"stopped")
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)
                proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
