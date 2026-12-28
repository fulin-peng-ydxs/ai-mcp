"""以真实 stdio MCP 测试强制接管。只向本测试创建的临时目录内的子进程发送信号。"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import sys
import tempfile
import time
import unittest

from test_peer import accept_agent, cleanup_test_key
from websockets.asyncio.server import serve


class TakeoverTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.addCleanup(cleanup_test_key, self.root/"state")
        self.service = self.root / ".codex-mcp/websocket"
        self.service.mkdir(parents=True)
        for source in Path(".codex-mcp/websocket").iterdir():
            if source.suffix in (".py", ".sh"):
                shutil.copy2(source, self.service / source.name)
        (self.root / ".venv").symlink_to(sys.prefix, target_is_directory=True)
        self.connections = asyncio.Queue()
        async def accept(ws):
            await accept_agent(ws, self.root/"state")
            await self.connections.put(ws)
            await ws.wait_closed()
        peer = await serve(accept, "127.0.0.1", 0, ping_interval=None)
        self.addAsyncCleanup(peer.wait_closed)
        self.addCleanup(peer.close)
        env = {key:value for key,value in os.environ.items() if not key.startswith("WS_")}
        env["CODEX_HOME"] = str(self.root)
        if self._testMethodName == "test_frozen_process":
            env["WS_CODEX_BIN"] = str(self.root / "missing-cli")
        else:
            env["WS_REPORT_ENABLED"] = "false"
        env["WS_URL"] = f"ws://127.0.0.1:{peer.sockets[0].getsockname()[1]}/ws"
        if not os.getenv("TEST_DEFAULT_TIMEOUT") or self._testMethodName != "test_frozen_process":
            env.update(WS_HEARTBEAT_SECONDS="1", WS_HEARTBEAT_TIMEOUT_SECONDS="3")
        self.env = env
        self.seq = 0
        self.status = self.root / "state/status.json"
        async def launch():
            p = await asyncio.create_subprocess_exec(self.service/"run.sh", cwd=self.root,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, env=env)
            self.addAsyncCleanup(self.cleanup_process, p)
            return p
        self.old, self.new, self.other = await launch(), await launch(), await launch()

    async def cleanup_process(self, proc):
        proc.stdin.close()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), 1)
            except TimeoutError:
                proc.kill()
                await proc.wait()

    async def rpc(self, proc, method="heartbeat", **args):
        self.seq += 1
        req = dict(jsonrpc="2.0", id=self.seq, method="tools/call",
                   params=dict(name=method, arguments=dict(owner=f"test-{proc.pid}", **args)))
        proc.stdin.write((json.dumps(req)+"\n").encode())
        line = await asyncio.wait_for(proc.stdout.readline(), 20)
        self.assertTrue(line)
        result = json.loads(line)["result"]
        self.assertFalse(result.get("isError"), result)
        return json.loads(result["content"][0]["text"])

    async def test_graceful_termination(self):
        await self.rpc(self.old, start=True)
        ws = await asyncio.wait_for(self.connections.get(), 4)
        self.old.terminate()
        self.assertEqual(await asyncio.wait_for(self.old.wait(), 5), 0)
        await asyncio.wait_for(ws.wait_closed(), 3)
        self.assertEqual((await self.rpc(self.new, start=True))["state"], "ready")
        replacement = await asyncio.wait_for(self.connections.get(), 4)
        await self.rpc(self.new, "release")
        await asyncio.wait_for(replacement.wait_closed(), 3)

    async def test_before_first_heartbeat(self):
        await self.rpc(self.old, start=True)
        ws = await asyncio.wait_for(self.connections.get(), 4)
        await self.rpc(self.old, "release")
        await asyncio.wait_for(ws.wait_closed(), 3)
        # 启动只打开未绑定的空库，真实任务库要等本次认证成功后才能打开。
        from endpoint import queue_file
        db = sqlite3.connect(queue_file(self.status.parent, self.env["WS_URL"], pending=True))
        self.addCleanup(db.close)
        db.execute("BEGIN EXCLUSIVE")
        # 暂停在 SQLite 初始化中，尚未发出第一次心跳。
        attempt = asyncio.create_task(self.rpc(self.new, start=True))
        try:
            for _ in range(150):
                info = json.loads(self.status.read_text())
                if info["pid"] == self.new.pid and info["state"] == "connecting":
                    break
                await asyncio.sleep(.01)
            else:
                self.fail("startup lease missing")
            self.new.send_signal(signal.SIGSTOP)
            self.assertIsNone(info["heartbeatMono"])
            self.assertIsNone(info["heartbeatAt"])
            self.assertEqual((await self.rpc(self.other, start=True))["state"], "duplicate")
            db.rollback()
            await asyncio.sleep(13.2)
            reply = await self.rpc(self.other, start=True)
            self.assertEqual(reply["state"], "ready", reply)
            self.assertEqual(await asyncio.wait_for(self.new.wait(), 3), -signal.SIGKILL)
            print("startup without heartbeat recovered",reply,flush=True)
            await asyncio.wait_for(self.connections.get(), 4)
            await self.rpc(self.other, "release")
        finally:
            attempt.cancel()
            await asyncio.gather(attempt, return_exceptions=True)

    async def test_frozen_guard(self):
        await self.rpc(self.old, start=True)
        await asyncio.wait_for(self.connections.get(), 4)
        self.old.send_signal(signal.SIGSTOP)
        await asyncio.sleep(13.2)
        guard = self.status.parent / "takeover.json"
        attempt = asyncio.create_task(self.rpc(self.new, start=True))
        try:
            for _ in range(150):
                if guard.exists():
                    break
                await asyncio.sleep(.01)
            info = json.loads(guard.read_text())
            self.assertEqual(info["pid"], self.new.pid)
            self.new.send_signal(signal.SIGSTOP)
            self.assertEqual((await self.rpc(self.other, start=True))["state"], "duplicate")
        finally:
            attempt.cancel()
            await asyncio.gather(attempt, return_exceptions=True)
        await asyncio.sleep(30.2)
        guard.write_text(json.dumps(dict(info, lease="wrong")))
        self.assertEqual((await self.rpc(self.other, start=True))["state"], "takeover_failed")
        self.assertIsNone(self.new.returncode)
        self.assertIsNone(self.old.returncode)
        guard.write_text(json.dumps(info))
        reply = await self.rpc(self.other, start=True)
        self.assertEqual(reply["state"], "ready", reply)
        for process in (self.new, self.old):
            self.assertEqual(await asyncio.wait_for(process.wait(), 3), -signal.SIGKILL)
        ws = await asyncio.wait_for(self.connections.get(), 4)
        await ws.send(json.dumps(dict(type="task",id="live",prompt="live")))
        self.assertEqual(json.loads(await ws.recv())["type"], "accepted")
        print("both frozen processes recovered",reply,flush=True)
        await self.rpc(self.other, "release")

    async def test_dispatch_takeover(self):
        # 新调度用真实 dispatch.js 调用 run.sh，仅模拟桌面聊天接口。
        (self.root/"test-workspace").mkdir()
        (self.root/"A").mkdir()
        await self.rpc(self.old, start=True)
        ws = await asyncio.wait_for(self.connections.get(), 4)
        await ws.send(json.dumps(dict(type="task", id="before", prompt="before", workspace=str(self.root/"A"))))
        self.assertEqual(json.loads(await ws.recv())["type"], "accepted")
        self.old.send_signal(signal.SIGSTOP)
        await asyncio.sleep(13.2)
        env = dict(self.env, TEST_TAKEOVER="1", CODEX_HOME=str(self.root), WS_WAIT_SECONDS="2", WS_ON_TIMEOUT="exit")
        driver = await asyncio.create_subprocess_exec("node", "test_parallel.js", env=env, stdout=-1)
        try:
            active = await asyncio.wait_for(self.connections.get(),12)
            self.assertEqual(await asyncio.wait_for(self.old.wait(),2), -signal.SIGKILL)
            for name in ("before","after"):
                if name == "after":
                    await active.send(json.dumps(dict(type="task", id=name, prompt=name, workspace=str(self.root/"A"))))
                    self.assertEqual(json.loads(await active.recv())["type"],"accepted")
                result = json.loads(await asyncio.wait_for(active.recv(),3))
                self.assertEqual(result["output"],"reply-"+name)
                await active.send(json.dumps(dict(type="ack", id=name)))
            stdout, _ = await asyncio.wait_for(driver.communicate(), 8)
            self.assertEqual(driver.returncode, 0)
            self.assertEqual(json.loads(stdout)["result"], dict(state="exit", count=2))
            print("dispatch.js recovered, handled before + after",flush=True)
        finally:
            if driver.returncode is None:
                driver.kill()
                await driver.wait()

    async def test_workspace_after_takeover(self):
        for name in ("test-workspace", "A", "B"):
            (self.root / name).mkdir()
        await self.rpc(self.old, start=True)
        ws = await asyncio.wait_for(self.connections.get(), 4)
        for key in ("A1", "A2", "B1", "A3"):
            await ws.send(json.dumps(dict(type="task", id=key, prompt=key, workspace=str(self.root/key[0]))))
            self.assertEqual(json.loads(await ws.recv())["type"], "accepted")
        await self.rpc(self.old,"claim_task",id="A1",workspace=str(self.root/"A"))
        await self.rpc(self.old,"mark_thread",id="A1",threadId="00000000-0000-4000-8000-000000000001")
        self.old.send_signal(signal.SIGSTOP)
        await asyncio.sleep(13.2)
        env = dict(self.env, TEST_TAKEOVER="1", TEST_INTERRUPTED="1", CODEX_HOME=str(self.root),
                   WS_MAX_CONCURRENCY="2", WS_WAIT_SECONDS="5", WS_ON_TIMEOUT="exit")
        driver = await asyncio.create_subprocess_exec("node", "test_parallel.js", env=env, stdout=-1)
        try:
            active = await asyncio.wait_for(self.connections.get(), 12)
            self.assertEqual(await asyncio.wait_for(self.old.wait(),3), -signal.SIGKILL)
            async def receive(key):
                msg = json.loads(await asyncio.wait_for(active.recv(),4))
                self.assertEqual(msg["id"],key)
                await active.send(json.dumps(dict(type="ack",id=key)))
                return msg
            self.assertEqual((await receive("A1"))["error"],"interrupted_check_before_retry")
            self.assertEqual((await receive("B1"))["output"],"reply-B1")
            for _ in range(60):
                if (self.root/"checked").exists():
                    break
                await asyncio.sleep(.05)
            self.assertTrue((self.root/"checked").exists())
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(active.recv(),.3)
            self.assertEqual((await self.rpc(self.other,"health_check"))["workspaceHolds"],1)
            (self.root/"finished").touch()
            for key in ("A2","A3"):
                self.assertEqual((await receive(key))["output"],"reply-"+key)
            stdout,_ = await asyncio.wait_for(driver.communicate(),8)
            events = json.loads(stdout)["events"]
            steps = [e[1] if e[0]=="start" else e[0] for e in events if e[0]!="end"]
            self.assertEqual(steps[:2],["lookup-failed","B1"])
            self.assertIn("old-active",steps)
            self.assertEqual(steps[-3:],["old-done","A2","A3"])
            self.assertEqual((await self.rpc(self.other,"health_check"))["workspaceHolds"],0)
            print("workspace recovery",steps,flush=True)
        finally:
            if driver.returncode is None:
                driver.kill()
                await driver.wait()

    async def test_recover_unlinked_active_turn(self):
        for name in ("test-workspace", "A", "B"):
            (self.root / name).mkdir()
        await self.rpc(self.old,start=True)
        ws = await asyncio.wait_for(self.connections.get(),4)
        for key in ("A1","A2","B1"):
            await ws.send(json.dumps(dict(type="task",id=key,prompt=key,workspace=str(self.root/key[0]))))
            self.assertEqual(json.loads(await ws.recv())["type"],"accepted")
        await self.rpc(self.old,"claim_task",id="A1",workspace=str(self.root/"A"),recoverable=True)
        plan = await self.rpc(self.old,"begin_dispatch",id="A1",source="test-scheduler")
        tid = "00000000-0000-4000-8000-000000000001"
        path = self.root / "sessions/2026/01/01" / f"rollout-original-{tid}.jsonl"
        path.parent.mkdir(parents=True)
        def record(kind, **payload):
            with path.open("a") as f:
                print(json.dumps(dict(type=kind,payload=payload)),file=f)
        record("session_meta",id=tid)
        record("event_msg",type="task_started",turn_id="target")
        record("response_item",type="function_call_output",namespace="codex_app",name="create_thread",
               output="<codex_delegation><source_thread_id>test-scheduler</source_thread_id><input>A1</input></codex_delegation>")
        # 桌面已开始任务，旧 MCP 卡死在 mark_thread 前。
        self.old.send_signal(signal.SIGSTOP)
        await asyncio.sleep(13.2)
        env = dict(self.env, TEST_TAKEOVER="1",TEST_FIND_TITLE=plan["title"],WS_WAIT_SECONDS="2",
                   WS_MAX_CONCURRENCY="2",WS_ON_TIMEOUT="exit")
        driver = await asyncio.create_subprocess_exec("node","test_parallel.js",env=env,stdout=-1)
        async def receive(key):
            reply = json.loads(await asyncio.wait_for(active.recv(),6))
            self.assertEqual(reply["id"],key)
            self.assertTrue(reply["ok"],reply.get("error"))
            await active.send(json.dumps(dict(type="ack",id=key)))
            return reply
        try:
            active = await asyncio.wait_for(self.connections.get(),12)
            self.assertEqual(await asyncio.wait_for(self.old.wait(),3),-signal.SIGKILL)
            self.assertEqual((await receive("B1"))["output"],"reply-B1")
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(active.recv(),1.25)
            queue = self.status.parent/json.loads(self.status.read_text())["queue"]
            db = sqlite3.connect(queue)
            try:
                self.assertEqual(db.execute("SELECT status,thread FROM jobs WHERE id='A1'").fetchone(),("recovering",tid))
            finally:
                db.close()
            long_text = "核对完整结果"*6000
            record("response_item",type="message",role="assistant",phase="final_answer",
                   content=[dict(type="output_text",text=long_text)])
            record("event_msg",type="task_complete",turn_id="target",last_agent_message=long_text)
            (self.root/"finished").touch()
            recovered = await receive("A1")
            self.assertEqual(recovered["threadId"],tid)
            self.assertEqual(recovered["output"],long_text)
            self.assertEqual((await receive("A2"))["output"],"reply-A2")
            stdout,_ = await asyncio.wait_for(driver.communicate(),7)
            data = json.loads(stdout)
            self.assertEqual(data["result"]["count"],3)
            self.assertEqual([e[1] for e in data["events"] if e[0]=="start"],["B1","A2"])
            self.assertIn(["monitoring"],data["events"])
            self.assertEqual((await self.rpc(self.other,"health_check"))["counts"],{"acked":3})
            print("restored active turn, chars",len(long_text),"only new launches B1 and A2",flush=True)
        finally:
            if driver.returncode is None:
                driver.kill()
                await driver.wait()

    async def test_recovery_manual_override(self):
        shutil.copy2("control.py",self.root/"control.py")
        await self.rpc(self.old,start=True)
        ws = await asyncio.wait_for(self.connections.get(),4)
        await ws.send(json.dumps(dict(type="task",id="unknown",prompt="unknown")))
        self.assertEqual(json.loads(await ws.recv())["type"],"accepted")
        await self.rpc(self.old,"claim_task",id="unknown",workspace="",recoverable=True)
        plan = await self.rpc(self.old,"begin_dispatch",id="unknown")
        await self.rpc(self.old,"recover_task",id="unknown",defer=True)
        await self.rpc(self.old,"release")
        for args in (["stop"],["resolve","--confirmed-idle","unknown"],["enable"]):
            proc = await asyncio.create_subprocess_exec(sys.executable,"-B","control.py",*args,
                                                       cwd=self.root,env=self.env,stdout=-1)
            data,_ = await asyncio.wait_for(proc.communicate(),4)
            self.assertEqual(proc.returncode,0)
            if args[0]=="stop":
                self.assertIn(plan["title"],data.decode())
        await self.rpc(self.new,start=True)
        ws = await asyncio.wait_for(self.connections.get(),4)
        msg = json.loads(await asyncio.wait_for(ws.recv(),3))
        self.assertEqual(msg["error"],"manually_resolved_check_before_retry")
        self.assertEqual((await self.rpc(self.new,"health_check"))["workspaceHolds"],0)
        await self.rpc(self.new,"release")

    async def test_unlinked_hold_and_manual_confirmation(self):
        shutil.copy2("control.py",self.root/"control.py")
        async def control(*args):
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-B", "control.py", *args, cwd=self.root,
                env=dict(self.env,CODEX_HOME=str(self.root)), stdout=-1,stderr=-1)
            data,_ = await asyncio.wait_for(proc.communicate(),4)
            return proc.returncode,data.decode()

        await self.rpc(self.old,start=True)
        ws = await asyncio.wait_for(self.connections.get(),4)
        for name in ("started","next"):
            await ws.send(json.dumps(dict(type="task",id=name,prompt=name)))
            self.assertEqual(json.loads(await ws.recv())["type"],"accepted")
        await self.rpc(self.old,"claim_task",id="started",workspace="")
        await self.rpc(self.old,"release")
        await self.rpc(self.new,start=True)
        ws = await asyncio.wait_for(self.connections.get(),4)
        self.assertEqual(json.loads(await ws.recv())["error"],"interrupted_check_before_retry")
        await ws.send(json.dumps(dict(type="ack",id="started")))
        for _ in range(30):
            if (await self.rpc(self.new,"health_check"))["counts"].get("acked"):
                break
            await asyncio.sleep(.02)
        else:
            self.fail("missing ACK")
        self.assertNotEqual((await control("resolve","--confirmed-idle","started"))[0],0)
        await self.rpc(self.new,"release")
        await self.rpc(self.other,start=True)
        await asyncio.wait_for(self.connections.get(),4)
        self.assertEqual((await self.rpc(self.other,"claim_task",id="next",workspace=""))["state"],"deferred")
        self.assertIn("started",(await control("status"))[1])
        await self.rpc(self.other,"release")
        self.assertNotEqual((await control("resolve","--confirmed-idle","started"))[0],0)
        self.assertEqual((await control("stop"))[0],0)
        self.assertNotEqual((await control("resolve","--confirmed-idle","next"))[0],0)
        self.assertEqual((await control("resolve","--confirmed-idle","started"))[0],0)
        self.assertEqual((await control("enable"))[0],0)
        await self.rpc(self.old,start=True)
        await asyncio.wait_for(self.connections.get(),4)
        self.assertEqual((await self.rpc(self.old,"claim_task",id="next",workspace=""))["state"],"claimed")
        await self.rpc(self.old,"release")

    async def test_frozen_process(self):
        self.assertEqual((await self.rpc(self.old, start=True))["state"], "ready")
        await self.rpc(self.old,"refresh_inventory",paths=[str(self.root)])
        ws = await asyncio.wait_for(self.connections.get(), 4)
        registration = json.loads(await asyncio.wait_for(ws.recv(),3))
        self.assertEqual(registration["type"], "register")
        self.assertEqual(registration["agentId"], (self.root/"state/agent-id").read_text().strip())
        for key in ("inflight", "pending"):
            await ws.send(json.dumps(dict(type="task",id=key,prompt="isolated")))
            self.assertEqual(json.loads(await ws.recv())["type"],"accepted")
        self.assertEqual((await self.rpc(self.old,"claim_task", id="inflight", workspace=""))["state"],"claimed")
        await self.rpc(self.old,"mark_thread",id="inflight",threadId="old-worker")
        self.assertEqual((await self.rpc(self.new, start=True))["state"], "duplicate")
        info = json.loads(self.status.read_text())
        self.assertEqual(info["pid"],self.old.pid)
        self.assertTrue(info["processStart"])
        self.old.send_signal(signal.SIGSTOP)
        print("frozen",self.old.pid,"replacement",self.new.pid,"timeout",info["heartbeatTimeout"],flush=True)
        self.assertEqual((await self.rpc(self.new, start=True))["state"],"duplicate")
        threshold = info["heartbeatTimeout"] + 10
        await asyncio.sleep(max(0, info["heartbeatMono"] + threshold + .2 - time.monotonic()))
        self.assertIsNone(self.old.returncode)
        marker = self.root/"state/STOP"
        marker.touch()
        self.assertEqual((await self.rpc(self.new,start=True))["state"],"stopped")
        marker.unlink()
        # 错误的进程出生时间、PID、锁代次均不得触发终止。
        for update in (dict(processStart="wrong"),dict(pid=self.other.pid),dict(lease="wrong")):
            self.status.write_text(json.dumps(dict(info,**update)))
            reply = await self.rpc(self.new,start=True)
            self.assertEqual(reply["state"],"takeover_failed",reply)
            self.assertIsNone(self.old.returncode)
            self.assertIsNone(self.other.returncode)
        self.status.write_text(json.dumps(info))
        attempt = asyncio.create_task(self.rpc(self.new, start=True))
        await asyncio.sleep(.4)
        self.assertEqual((await self.rpc(self.other,start=True))["state"],"duplicate")
        reply = await attempt
        print("startup",reply,"elapsed",round(time.monotonic()-info["heartbeatMono"],2),flush=True)
        self.assertEqual(reply["state"], "ready",reply)
        self.assertEqual(reply["recovery"]["signal"],"SIGKILL")
        self.assertEqual(await asyncio.wait_for(self.old.wait(),3),-signal.SIGKILL)
        self.assertEqual(json.loads(self.status.read_text())["pid"],self.new.pid)
        await self.rpc(self.new,"refresh_inventory",paths=[str(self.root)])
        replacement = await asyncio.wait_for(self.connections.get(),3)
        self.assertEqual(json.loads(await asyncio.wait_for(replacement.recv(),3)), registration)
        self.assertEqual((await self.rpc(self.other,start=True))["state"],"duplicate")
        interrupted = json.loads(await asyncio.wait_for(replacement.recv(),3))
        self.assertEqual(interrupted["id"],"inflight")
        self.assertEqual(interrupted["error"],"interrupted_check_before_retry")
        await replacement.send(json.dumps(dict(type="ack",id="inflight")))
        checks = await self.rpc(self.new,"wait_for_message",parallel=True)
        self.assertEqual(checks, dict(state="recheck",holds=[dict(id="inflight",threadId="old-worker")]))
        self.assertEqual((await self.rpc(self.new,"claim_task",id="pending",workspace=""))["state"],"deferred")
        await self.rpc(self.new,"confirm_idle",id="inflight",threadId="old-worker")
        for key in ("pending", "new"):
            if key == "new":
                await replacement.send(json.dumps(dict(type="task",id=key,prompt="new")))
                self.assertEqual(json.loads(await replacement.recv())["type"],"accepted")
            job = await self.rpc(self.new,"wait_for_message",parallel=True)
            self.assertEqual(job["job"]["id"],key)
            self.assertEqual((await self.rpc(self.new,"claim_task",id=key,workspace=""))["state"],"claimed")
            await self.rpc(self.new,"finish",id=key,output="PONG-"+key)
            result = json.loads(await asyncio.wait_for(replacement.recv(),3))
            self.assertEqual(result["output"],"PONG-"+key)
            await replacement.send(json.dumps(dict(type="ack",id=key)))
        for _ in range(20):
            health = await self.rpc(self.new,"health_check")
            if health["counts"] == {"acked":3}:
                break
            await asyncio.sleep(.05)
        self.assertEqual(health["counts"], {"acked":3})
        print("recovered", health["state"],health["counts"],flush=True)
        await self.rpc(self.new,"release")
