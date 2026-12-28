import asyncio
import fcntl
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from uuid import UUID, uuid4

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from endpoint import binding_id, config, handshake_headers, queue_file, route_id
from inventory import EFFORTS, MODEL_ID, Inventory, installation_id, valid_path
import takeover
import pairing
from rollout import inspect_dispatch


class DirectConnection(connect):
    # 避免重定向将握手凭据或待发送的结果转发给其他服务器。
    def process_redirect(self, exc):
        return exc


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def workspace_group(workspace):
    if not workspace:
        return "projectless"
    if workspace == "*":
        return "*"
    try:
        info = os.stat(workspace)
        return (info.st_dev, info.st_ino)
    except OSError:
        return os.path.realpath(workspace)


class UnsupportedApproval(ValueError):
    pass


def request(data):
    if not isinstance(data, dict) or data.get("type") != "task":
        raise ValueError("type")
    if not isinstance(data.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", data["id"]):
        raise ValueError("id")
    # 当前桌面接口只能沿用原生权限，不允许静默降级执行。
    if (data.get("approvalMode", "inherit") != "inherit"
            or any(key in data for key in ("approval", "approvalPolicy", "approvalsReviewer",
                                           "autoApprove", "sandbox", "permissionMode"))):
        raise UnsupportedApproval(data["id"])
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 65536:
        raise ValueError("prompt")
    job = dict(id=data["id"], prompt=prompt)
    if "workspace" in data:
        path = data["workspace"]
        if not valid_path(path):
            raise ValueError("workspace")
        job["workspace"] = str(Path(path))
    tid = data.get("threadId") or data.get("sessionId")
    if tid:
        job["threadId"] = str(UUID(str(tid)))
    if "model" in data:
        if not isinstance(data["model"], str) or not MODEL_ID.fullmatch(data["model"]):
            raise ValueError("model")
        job["model"] = data["model"]
    effort = data.get("thinking", data.get("reasoningEffort"))
    if effort is not None:
        if effort not in EFFORTS:
            raise ValueError("thinking")
        job["thinking"] = effort
    return job


class Bridge:
    def __init__(self, folder=Path("state"), load_config=config, *, defer_queue=False):
        self.load_config = load_config
        self.folder = folder
        folder.mkdir(mode=0o700, exist_ok=True)
        self.stop_file = folder / "STOP"
        self.c, self.s = self.load_config()
        self.queue_name = queue_file(self.folder, self.c["url"], self.c["headers"], pending=True).name
        self.lock = None
        self.net = None
        self.owner = None
        self.identity_lock = None
        self.lease = None
        self.process_start = takeover.identify()[0]
        self.started_at = self.started_mono = None
        self.holds = {}
        self.recoveries = {}
        self.check_at = 0
        self.beat_mono = None
        self.recovery = None
        self.last_beat = None
        self.deadline = None
        self.watchdog = None
        self.idle_until = None
        self.closing = False
        self.closed = asyncio.Event()
        self.online = False
        self.auth = "offline"
        self.last_prune = 0
        self.wake = asyncio.Event()
        self.flush = asyncio.Event()
        self.inventory = None
        self.agent_id = None
        # 工作空间由桌面端解析。未获执行权的任务在 SQLite 中始终保持 queued。
        self.active = {}
        self.deferred = {}
        self.db = None
        self.db_path = None
        # 接管者在取得主锁前不访问队列。被暂停的旧进程可能正持有 SQLite 写锁。
        if not defer_queue:
            self.select_queue(self.folder / self.queue_name)

    def select_queue(self, path):
        if self.db_path == path:
            return
        db = sqlite3.connect(path, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                seq INTEGER PRIMARY KEY, id TEXT UNIQUE, body TEXT, status TEXT,
                result TEXT, updated INTEGER, thread TEXT)""")
        except sqlite3.Error:
            db.close()
            raise
        if self.db is not None:
            self.db.close()
        self.db = db
        self.db_path = path
        self.last_prune = 0

    def record(self, state):
        # 不写入消息正文、密钥或完整 URL。
        temp = self.folder / "status.tmp"
        temp.write_text(encode(dict(pid=os.getpid(), state=state, at=int(time.time()), queue=self.queue_name,
                                    agentId=self.agent_id, authentication=self.auth, reportEnabled=self.s["report_enabled"],
                                    startedAt=self.started_at, startedMono=self.started_mono,
                                    heartbeatAt=self.last_beat, heartbeatTimeout=self.s["heartbeat_timeout_seconds"],
                                    heartbeatMono=self.beat_mono, lease=self.lease,
                                    processStart=self.process_start, recovery=self.recovery)))
        temp.replace(self.folder / "status.json")

    def status(self):
        active = bool(self.owner)
        state = "idle"
        info = {}
        if not active:
            with (self.folder / "listener.lock").open("a+") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    active = True
        if active:
            try:
                info = json.loads((self.folder / "status.json").read_text())
                state = info["state"]
            except (OSError, ValueError, KeyError):
                state = "unknown"
        if not self.owner:
            current, _ = self.load_config()
            self.select_queue(queue_file(self.folder, current["url"], current["headers"]))
        held = 0
        if self.has_workspace():
            held = self.db.execute("SELECT count(*) FROM jobs WHERE workspace IS NOT NULL AND status IN ('outbox','acked','recovering')").fetchone()[0]
        return dict(queue=self.db_path.name, active_queue=info.get("queue"), workspaceHolds=held,
                    agentId=info.get("agentId"), authentication=info.get("authentication"), reportEnabled=info.get("reportEnabled"),
                    recovery=info.get("recovery"), takeoverIdentityRecorded=bool(info.get("processStart") and info.get("lease")),
                    heartbeatAt=info.get("heartbeatAt"), heartbeatTimeout=info.get("heartbeatTimeout"),
                    maxConcurrency=self.s["max_concurrency"],
                    online=active and state == "connected", listener=active, state=state,
                    counts=dict(self.db.execute("SELECT status,count(*) FROM jobs GROUP BY status")),
                    stopped=self.stop_file.exists())

    def acquire(self, owner):
        if self.closing:
            return False
        if self.owner:
            return self.owner == owner
        file = (self.folder / "listener.lock").open("a+")
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            file.close()
            return False
        self.started_at = int(time.time())
        self.started_mono = time.monotonic()
        self.lock = file
        self.closed.clear()
        self.owner = owner
        self.last_beat = None
        self.beat_mono = self.recovery = None
        self.idle_until = None
        try:
            # 在持久化 ID、初始化队列之前发布本代进程租约，启动卡住时仍能核验并接管。
            self.agent_id = None
            self.online = False
            self.auth = "offline"
            self.identity_lock, self.lease = takeover.register(self.folder)
            self.record("connecting")
            self.c, self.s = self.load_config()
            self.agent_id = installation_id(self.folder)
            self.record("connecting")
            self.headers = handshake_headers(self.c)
            self.queue_name = queue_file(self.folder, self.c["url"], self.c["headers"], pending=True).name
            self.select_queue(self.folder / self.queue_name)
            self.route = route_id(self.c["url"], self.c["headers"])
            self.scope = None
            self.active.clear()
            self.deferred.clear()
            self.restore_workspaces()
            if self.s["report_enabled"]:
                self.inventory = Inventory(dict(self.s, agent_id=self.agent_id), self.flush)
            self.net = asyncio.create_task(self.network())
        except BaseException:
            if self.identity_lock:
                self.identity_lock.close()
                self.identity_lock = None
            file.close()
            self.lock = self.owner = None
            raise
        return True

    def has_workspace(self):
        return any(row["name"] == "workspace" for row in self.db.execute("PRAGMA table_info(jobs)"))

    def restore_workspaces(self):
        # 仅持锁者升级队列。缺少派发记录的旧任务仍按原协议返回中断并保留占用。
        if not self.has_workspace():
            self.db.execute("ALTER TABLE jobs ADD COLUMN workspace TEXT")
        if not any(row["name"] == "dispatch" for row in self.db.execute("PRAGMA table_info(jobs)")):
            self.db.execute("ALTER TABLE jobs ADD COLUMN dispatch TEXT")
        self.holds.clear()
        self.recoveries.clear()
        self.check_at = 0
        for row in self.db.execute("SELECT * FROM jobs WHERE status='running'").fetchall():
            if row["dispatch"]:
                if json.loads(row["dispatch"])["phase"] == "prepared":
                    # 领取后尚未获准向桌面派发，只有这一阶段可安全重排。
                    self.db.execute("""UPDATE jobs SET status='queued',workspace=NULL,dispatch=NULL
                                       WHERE id=? AND status='running'""", (row["id"],))
                else:
                    self.start_recovery(row["id"])
                continue
            workspace = row["workspace"]
            if workspace is None:
                # 旧版本按 threadId 路由时有效目录可能不在请求中。不能猜测为空目录。
                body = json.loads(row["body"])
                workspace = body.get("workspace", "*" if body.get("threadId") or row["thread"] else "")
            self.finish(row["id"], row["thread"], None, "interrupted_check_before_retry", hold=workspace)
        for row in self.db.execute("""SELECT id,workspace,thread FROM jobs
                                     WHERE workspace IS NOT NULL AND status IN ('outbox','acked')"""):
            self.holds[row["id"]] = (workspace_group(row["workspace"]), row["thread"])
        for row in self.db.execute("SELECT * FROM jobs WHERE status='recovering'"):
            self.track(row)

    def begin_dispatch(self, key, thread=None, previous=None, source=None):
        row = self.db.execute("SELECT dispatch FROM jobs WHERE id=? AND status='running'", (key,)).fetchone()
        if not row or not row["dispatch"] or self.stop_file.exists():
            raise ValueError("not prepared")
        plan = json.loads(row["dispatch"])
        if plan["phase"] != "prepared" or (previous and not thread):
            raise ValueError("already dispatched")
        if not self.online:
            # 领取后到桌面派发前失联，尚无外部副作用，允许原任务安全重排。
            self.db.execute("UPDATE jobs SET status='queued',workspace=NULL,dispatch=NULL WHERE id=?", (key,))
            self.active.pop(key, None)
            self.wake.set()
            return dict(state="deferred")
        plan.update(phase="sending", resume=bool(thread), previous=previous, source=source, started=int(time.time()))
        if not self.db.execute("""UPDATE jobs SET dispatch=?,thread=? WHERE id=? AND status='running'
                                AND dispatch=?""", (encode(plan), thread, key, row["dispatch"])).rowcount:
            raise ValueError("dispatch changed")
        return dict(state="sending", title=plan["title"])

    def mark_thread(self, key, thread, turn=None):
        row = self.db.execute("SELECT thread,dispatch FROM jobs WHERE id=? AND status='running'", (key,)).fetchone()
        if not row or not thread or row["thread"] not in (None,thread):
            raise ValueError("invalid thread")
        data = row["dispatch"]
        if data:
            plan = json.loads(data)
            if plan["phase"] == "prepared" or turn and plan.get("turn") not in (None,turn):
                raise ValueError("invalid turn")
            plan["phase"] = "linked"
            if turn:
                plan["turn"] = turn
            data = encode(plan)
        self.db.execute("UPDATE jobs SET thread=?,dispatch=? WHERE id=? AND status='running'", (thread,data,key))
        return dict(state="linked")

    def track(self, row):
        plan = json.loads(row["dispatch"])
        key = row["id"]
        self.holds[key] = (workspace_group(row["workspace"]), row["thread"])
        self.recoveries[key] = dict(id=key, threadId=row["thread"], title=plan["title"],
                                    workspace=row["workspace"], started=plan["started"])

    def start_recovery(self, key):
        row = self.db.execute("SELECT * FROM jobs WHERE id=? AND status='running'", (key,)).fetchone()
        if not row or not row["dispatch"] or json.loads(row["dispatch"])["phase"] == "prepared":
            raise ValueError("not dispatched")
        self.db.execute("UPDATE jobs SET status='recovering', updated=unixepoch() WHERE id=?", (key,))
        self.active.pop(key, None)
        self.track(row)
        self.check_at = 0
        self.wake.set()
        return dict(state="recovering")

    async def recover_task(self, owner, args):
        key = args["id"]
        row = self.db.execute("SELECT * FROM jobs WHERE id=? AND status='recovering'", (key,)).fetchone()
        if not row or key not in self.recoveries:
            raise ValueError("not recovering")
        plan = json.loads(row["dispatch"])
        thread = args.get("threadId")
        if not thread:
            if (args.get("missing") is True and not row["thread"] and self.s["auto_release_unknown"]
                    and time.time() - row["updated"] >= self.s["recovery_timeout_seconds"]):
                return self.finish(key,None,None,"dispatch_unknown_check_before_retry",recovering=True)
            return dict(state="pending")
        if row["thread"] and row["thread"] != thread:
            raise ValueError("wrong thread")
        if not row["thread"] and args.get("title") != plan["title"]:
            raise ValueError("wrong title")
        if plan.get("verified") and plan.get("turn") == args.get("latestTurn") and args.get("turnStatus") == "inProgress":
            return dict(state="pending")
        inspected = await inspect_dispatch(thread, plan, json.loads(row["body"])["prompt"])
        if not self.live(owner) or key not in self.recoveries:
            raise ValueError("listener changed")
        if not inspected:
            return dict(state="pending")
        turn, state, answer = inspected
        if not plan.get("verified"):
            plan.update(phase="linked", turn=turn, verified=True)
            if not self.db.execute("""UPDATE jobs SET thread=?,dispatch=? WHERE id=? AND status='recovering'
                                   AND dispatch=?""", (thread,encode(plan),key,row["dispatch"])).rowcount:
                raise ValueError("recovery changed")
            self.recoveries[key]["threadId"] = thread
            self.holds[key] = (self.holds[key][0],thread)
        if answer is not None:
            return self.finish(key,thread,answer,recovering=True)
        if state == "interrupted":
            return self.finish(key,thread,None,"turn_interrupted",recovering=True)
        if args.get("latestTurn") == turn and args.get("turnStatus") in ("failed","interrupted","cancelled"):
            return self.finish(key,thread,None,"turn_"+args["turnStatus"],recovering=True)
        return dict(state="pending")

    def confirm_idle(self, key, thread):
        held = self.holds.get(key)
        if not thread or not held or held[1] != thread:
            raise ValueError("unknown interrupted thread")
        if not self.db.execute("""UPDATE jobs SET workspace=NULL WHERE id=? AND thread=?
                                AND status IN ('outbox','acked') AND workspace IS NOT NULL""",
                               (key, thread)).rowcount:
            raise ValueError("unknown workspace hold")
        del self.holds[key]
        self.wake.set()
        return dict(state="released")

    def live(self, owner):
        return (not self.closing and self.owner == owner and self.lock is not None
                and (self.deadline is None or time.monotonic() < self.deadline))

    def heartbeat(self, owner):
        if not self.live(owner):
            return False
        timeout = self.s["heartbeat_timeout_seconds"]
        self.beat_mono = time.monotonic()
        self.deadline = self.beat_mono + timeout
        if self.watchdog:
            self.watchdog.cancel()
        # 只认调度端的调用。网络收发和服务端 ping 均不能替调度器续期。
        self.watchdog = asyncio.get_running_loop().call_later(
            timeout, self.expire, self.lock, self.deadline)
        now = int(time.time())
        if now != self.last_beat:
            self.last_beat = now
            state = "connected" if self.online else "reconnecting"
            self.record(state)
        return True

    def expire(self, lock, deadline):
        if self.lock is lock and self.deadline == deadline:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                self.watchdog = asyncio.get_running_loop().call_later(remaining, self.expire, lock, deadline)
            else:
                asyncio.create_task(self.close("heartbeat_expired", lock))

    async def close(self, reason="stopped", expected_lock=None):
        if not self.lock or (expected_lock is not None and expected_lock is not self.lock):
            return
        if self.closing:
            await self.closed.wait()
            return
        self.closing = True
        if self.watchdog:
            self.watchdog.cancel()
        self.watchdog = self.deadline = self.idle_until = None
        try:
            if self.net:
                self.net.cancel()
                await asyncio.gather(self.net, return_exceptions=True)
            if self.inventory:
                await self.inventory.close()
                self.inventory = None
            self.auth = "offline"
            self.record(reason)
        finally:
            if self.identity_lock:
                self.identity_lock.close()
                self.identity_lock = None
            self.lock.close()
            self.lock = self.net = self.owner = None
            self.closing = False
            self.closed.set()
            self.wake.set()

    def receive(self, raw):
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("type") == "ack" and isinstance(data.get("id"), str):
                self.db.execute("UPDATE jobs SET status='acked', updated=unixepoch() WHERE id=? AND status='outbox'", (data["id"],))
                return
            job = request(data)
        except UnsupportedApproval as exc:
            return dict(type="error", id=str(exc), error="unsupported_approval_mode")
        except (ValueError, TypeError, RecursionError):
            return dict(type="error", error="invalid_request")
        key = job["id"]
        body = encode(job)
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
        if row:
            if row["body"] != body:
                return dict(type="error", id=key, error="id_conflict")
            if row["result"]:
                return json.loads(row["result"])
        else:
            if self.db.execute("SELECT count(*) FROM jobs WHERE status!='acked'").fetchone()[0] >= self.s["max_pending"]:
                return dict(type="error", id=key, error="queue_full")
            self.db.execute("INSERT INTO jobs(id,body,status,updated) VALUES(?,?,'queued',unixepoch())", (key, body))
            self.wake.set()
        return dict(type="accepted", id=key)

    async def send_results(self, ws, sent=None):
        retry = self.c["result_retry_seconds"]
        due = {}
        while True:
            self.flush.clear()
            if self.inventory and sent != self.inventory.packet:
                sent = self.inventory.packet
                await ws.send(encode(sent))
            rows = self.db.execute("SELECT id,result FROM jobs WHERE status='outbox' ORDER BY seq").fetchall()
            now = time.monotonic()
            due = {row["id"]: due.get(row["id"], now) for row in rows}
            for row in rows:
                key = row["id"]
                if due[key] <= now:
                    await ws.send(row["result"])
                    due[key] = time.monotonic() + retry
            try:
                if due:
                    await asyncio.wait_for(self.flush.wait(), max(.01, min(due.values()) - time.monotonic()))
                else:
                    await self.flush.wait()
            except TimeoutError:
                pass

    def auth_status(self, state):
        self.auth = state
        self.record("reconnecting")

    def attach_queue(self, binding):
        path = queue_file(self.folder, self.c["url"], self.c["headers"], binding=binding)
        if self.scope:
            if self.db_path != path:
                raise pairing.AuthError("scope_changed")
            return
        self.select_queue(path)
        pairing.write_json(self.folder / f"last-{self.route}.json", binding_id(binding))
        self.restore_workspaces()
        self.queue_name = path.name
        self.scope = binding["scopeId"]

    async def receive_messages(self, ws):
        async for raw in ws:
            response = self.receive(raw)
            if response:
                await ws.send(encode(response))

    async def session(self, ws):
        binding = await pairing.authenticate(ws, self.folder, self.c["url"], self.public_identity,
                                             self.auth_status, self.route, self.scope)
        self.attach_queue(binding)
        if self.inventory and not self.inventory.ready.is_set():
            # 采集和鉴权并行，不能让尚未完成的采集阻塞断线重连。
            ready = asyncio.create_task(self.inventory.ready.wait())
            closed = asyncio.create_task(ws.wait_closed())
            try:
                done, _ = await asyncio.wait([ready, closed],timeout=60,return_when=asyncio.FIRST_COMPLETED)
                if closed in done:
                    self.auth = "offline"
                    return
                if ready not in done:
                    self.inventory.expire()
            finally:
                ready.cancel()
                closed.cancel()
                await asyncio.gather(ready, closed, return_exceptions=True)
        sent = self.inventory.packet if self.inventory else None
        if sent:
            await ws.send(encode(sent))
        self.online = True
        self.auth = "authenticated"
        self.record("connected")
        self.wake.set()
        workers = (asyncio.create_task(self.send_results(ws, sent)),
                   asyncio.create_task(self.receive_messages(ws)))
        try:
            # 任一方向结束都使整个连接失效，避免发送协程退出后仍显示在线并继续接单。
            done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
            for worker in done:
                worker.result()
        finally:
            self.online = False
            self.auth = "offline"
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            self.record("reconnecting")

    async def network(self):
        delay = 1
        c = self.c
        self.public_identity = None
        try:
            while True:
                try:
                    if self.public_identity is None:
                        self.auth_status("initializing_key")
                        self.public_identity = await pairing.run_worker(self.folder, dict(agentId=self.agent_id))
                    async with DirectConnection(c["url"], additional_headers=self.headers, proxy=None,
                                       open_timeout=c["open_seconds"], close_timeout=2,
                                       ping_interval=c["ping_seconds"], max_size=262144) as ws:
                        await self.session(ws)
                        delay = 1
                except pairing.AuthError as exc:
                    self.auth = str(exc)
                except sqlite3.Error:
                    self.auth = "queue_error"
                except (OSError, WebSocketException, TimeoutError):
                    if self.auth not in pairing.REFUSALS:
                        self.auth = "offline"
                except Exception:
                    # 网络循环是故障恢复边界。异常文本可能含任务或请求头，不进入状态文件。
                    self.auth = "session_error"
                finally:
                    self.online = False
                self.record("reconnecting")
                await asyncio.sleep(delay)
                delay = min(2 * delay, c["retry_max_seconds"])
        finally:
            self.public_identity = None

    def occupied(self):
        return set(self.active.values()) | {group for group, _ in self.holds.values()}

    def full(self):
        return len(self.active) + len(self.holds) >= self.s["max_concurrency"]

    def candidate(self):
        if not self.online:
            return None
        occupied = self.occupied()
        if self.full() or "*" in occupied:
            # 仅剩遗留会话时没有本地 Promise 可等，留在 MCP 阻塞，避免空转。
            return dict(state="busy") if self.active and not self.holds else None
        for row in self.db.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY seq"):
            if self.deferred.get(row["id"]) not in occupied:
                body = self.db.execute("SELECT body FROM jobs WHERE id=?", (row["id"],)).fetchone()[0]
                return dict(state="candidate", job=json.loads(body))

    def claim(self, key, workspace, recoverable=False):
        if self.stop_file.exists():
            return dict(state="stopping")
        if not self.online:
            return dict(state="deferred")
        if not isinstance(workspace, str) or (workspace and not os.path.isabs(workspace)):
            raise ValueError("workspace")
        # 同一目录的软链接、大小写别名共享执行权。无项目新聊天沿用串行行为。
        group = workspace_group(workspace)
        row = self.db.execute("SELECT seq FROM jobs WHERE id=? AND status='queued'", (key,)).fetchone()
        if not row:
            raise ValueError("unknown candidate")
        # 解析后前一个任务可能已完成。不能越过先前被同一工作空间阻塞的任务。
        earlier = self.db.execute("SELECT id FROM jobs WHERE status='queued' AND seq<?", (row["seq"],))
        occupied = self.occupied()
        if (self.full() or "*" in occupied or group in occupied
                or any(self.deferred.get(r["id"]) == group for r in earlier)):
            self.deferred[key] = group
            return dict(state="deferred")
        data = encode(dict(phase="prepared",title="WS-" + uuid4().hex)) if recoverable else None
        if not self.db.execute("UPDATE jobs SET status='running',workspace=?,dispatch=? WHERE id=? AND status='queued'",
                               (workspace,data,key)).rowcount:
            raise ValueError("claim failed")
        self.deferred.pop(key, None)
        self.active[key] = group
        return dict(state="claimed")

    async def next(self, owner, seconds=None, parallel=False, managed=False):
        if managed and not self.heartbeat(owner):
            return dict(state="expired")
        if not self.acquire(owner):
            return dict(state="duplicate")
        lock = self.lock
        if not parallel and self.active:
            return dict(state="inflight", id=next(iter(self.active)))
        duration = seconds if seconds is not None else self.s["wait_seconds"]
        if type(duration) is not int or not 1 <= duration <= 86400:
            raise ValueError("wait_seconds")
        # 有工作执行时限制单次等候，兼容同一 MCP 工具调用被宿主串行化的情况。
        working = bool(self.active or self.recoveries)
        now = time.monotonic()
        if managed and not working:
            if self.idle_until is None:
                self.idle_until = now + duration
            deadline = min(self.idle_until, now + self.s["heartbeat_seconds"])
        else:
            self.idle_until = None
            deadline = now + (min(duration, 5, self.s["heartbeat_seconds"]) if working else duration)
        while True:
            if managed and (lock is not self.lock or not self.live(owner)):
                await self.close("heartbeat_expired", lock)
                return dict(state="expired")
            if self.stop_file.exists():
                if self.active:
                    return dict(state="stopping")
                await self.close()
                return dict(state="stopped")
            if self.net.done():
                raise RuntimeError("network stopped")
            if time.time() - self.last_prune >= 3600:
                self.db.execute("DELETE FROM jobs WHERE status='acked' AND workspace IS NULL AND updated < unixepoch()-?",
                                (86400 * self.s["retention_days"],))
                self.last_prune = time.time()
            # 从桌面查询返回后开始计时，慢查询不能导致循环复查、饿死其它目录。
            if self.holds and self.check_at is None:
                self.check_at = time.monotonic() + min(5 if self.recoveries else 30, self.s["heartbeat_seconds"])
            if self.holds and time.monotonic() >= self.check_at:
                checks = [dict(id=key, threadId=tid) for key, (_, tid) in self.holds.items()
                          if tid and key not in self.recoveries]
                if checks or self.recoveries:
                    self.check_at = None
                    reply = dict(state="recheck", holds=checks)
                    if self.recoveries:
                        reply["recoveries"] = list(self.recoveries.values())
                    return reply
                self.check_at = float("inf")
            if parallel:
                candidate = self.candidate()
                if candidate:
                    self.idle_until = None
                    return candidate
            elif self.online and not self.holds:
                row = self.db.execute("SELECT * FROM jobs WHERE status IN ('running','queued') ORDER BY seq LIMIT 1").fetchone()
                if row:
                    if row["status"] == "running":
                        return dict(state="inflight", id=row["id"])
                    self.idle_until = None
                    self.db.execute("UPDATE jobs SET status='running' WHERE id=?", (row["id"],))
                    return dict(state="task", job=json.loads(row["body"]))
            left = deadline - time.monotonic()
            if left <= 0:
                if self.idle_until is not None and self.idle_until > deadline:
                    return dict(state="heartbeat")
                self.idle_until = None
                action = "renew" if working else self.s["on_timeout"]
                if action == "exit":
                    await self.close()
                return dict(state=action)
            self.wake.clear()
            try:
                delay = min(5, left)
                if self.holds:
                    delay = min(delay, max(.01, self.check_at - time.monotonic()))
                await asyncio.wait_for(self.wake.wait(), delay)
            except TimeoutError:
                pass

    def finish(self, key, thread, output, error=None, *, hold=None, recovering=False):
        result = dict(type="result", id=key, threadId=thread, ok=not error)
        if error:
            result["error"] = error
        else:
            result["output"] = output
        changed = self.db.execute("""UPDATE jobs SET status='outbox',result=?,updated=unixepoch(),thread=?,workspace=?,dispatch=NULL
            WHERE id=? AND status=?""", (encode(result), thread, hold, key, "recovering" if recovering else "running")).rowcount
        if not changed:
            raise ValueError("unknown job")
        self.active.pop(key, None)
        if recovering:
            self.holds.pop(key, None)
            self.recoveries.pop(key, None)
        self.wake.set()
        self.flush.set()
        return dict(state="saved")
