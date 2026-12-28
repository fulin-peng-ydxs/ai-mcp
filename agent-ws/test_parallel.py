"""隔离的 WS 对端、真实 stdio MCP 和调度脚本，桌面聊天使用可控替身。"""
import asyncio
import json
import os
from pathlib import Path
import tempfile
from contextlib import ExitStack
import unittest
from test_peer import accept_agent, cleanup_test_key
from websockets.asyncio.server import serve


class ParallelTest(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, limit):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
            root = Path(tmp).resolve()
            cleanup.callback(cleanup_test_key, root/"state")
            for name in ("test-workspace", "A", "B", "C"):
                (root / name).mkdir()
            conn = asyncio.Queue()
            async def accept(ws):
                await accept_agent(ws, root/"state")
                await conn.put(ws)
                await ws.wait_closed()
            async with serve(accept, "127.0.0.1", 0) as listener:
                env = {k:v for k,v in os.environ.items() if not k.startswith("WS_")}
                env.update(CODEX_HOME=str(root), WS_MAX_CONCURRENCY=str(limit), WS_WAIT_SECONDS="1",
                           WS_HEARTBEAT_SECONDS="1", WS_HEARTBEAT_TIMEOUT_SECONDS="3",
                           WS_ON_TIMEOUT="exit", WS_URL=f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/ws")
                if limit == 1:
                    env["WS_REPORT_ENABLED"] = "false"
                else:
                    # 确认默认注册发生在任务受理之前，模型目录异常不阻断原任务协议。
                    env["WS_CODEX_BIN"] = str(root / "missing-cli")
                proc = await asyncio.create_subprocess_exec("node", "test_parallel.js", env=env,
                                                            stdout=asyncio.subprocess.PIPE)
                try:
                    ws = await asyncio.wait_for(conn.get(), 5)
                    if limit == 2:
                        packet = json.loads(await asyncio.wait_for(ws.recv(),4))
                        self.assertEqual(packet["type"], "register")
                        self.assertEqual(packet["agentId"], (root/"state/agent-id").read_text().strip())
                        self.assertEqual(packet["workspaces"], [dict(path=str(root/k)) for k in "ABC"])
                        self.assertEqual(packet["errors"], ["models_unavailable"])
                    existing = "00000000-0000-4000-8000-000000000001"
                    jobs = {"A1":dict(threadId=existing), "A2":dict(threadId=existing),
                            "A3":dict(workspace=str(root/"A")), "B1":dict(workspace=str(root/"B")),
                            "C1":dict(workspace=str(root/"C")), "bad":dict(workspace=str(root/"missing")),
                            "wrong":dict(workspace=str(root/"B"),threadId=existing)}
                    for key, route in jobs.items():
                        await ws.send(json.dumps(dict(type="task",id=key,prompt=key,**route)))
                    replies = {}
                    while len(replies) < len(jobs):
                        msg = json.loads(await asyncio.wait_for(ws.recv(), 8))
                        if msg["type"] == "accepted":
                            continue
                        self.assertEqual(msg["type"],"result")
                        replies[msg["id"]] = msg
                        await ws.send(json.dumps(dict(type="ack", id=msg["id"])))
                    stdout,_ = await asyncio.wait_for(proc.communicate(), 6)
                    self.assertEqual(proc.returncode, 0)
                finally:
                    if proc.returncode is None:
                        proc.kill()
                        await proc.wait()
            self.assertEqual(replies["bad"]["error"],"workspace_unavailable")
            self.assertEqual(replies["wrong"]["error"],"workspace_mismatch")
            for key in ("A1","A2","A3","B1","C1"):
                self.assertEqual(replies[key].get("output"),"reply-"+key, replies[key])
            data = json.loads(stdout)
            self.assertEqual(data["result"], {"state":"exit","count":len(jobs)})
            active = set()
            peak = 0
            starts = []
            for action, key, cwd in data["events"]:
                self.assertEqual(cwd, str(root/key[0]))
                if action == "start":
                    self.assertNotIn(cwd,active)
                    active.add(cwd)
                    starts.append(key)
                    peak = max(peak,len(active))
                else:
                    active.remove(cwd)
            self.assertEqual(peak, limit)
            self.assertEqual([x for x in starts if x.startswith("A")], ["A1","A2","A3"])
            if limit == 2:
                self.assertEqual(starts[:3], ["A1","B1","C1"])
            else:
                self.assertEqual(starts, ["A1","A2","A3","B1","C1"])

    async def test_two_workspaces(self):
        await self.exercise(2)

    async def test_serial_override(self):
        await self.exercise(1)
