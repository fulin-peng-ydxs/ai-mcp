"""读取 Codex 目录元数据。只把可用于任务参数的值交给当前监听者。"""
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import UUID, uuid4

MODEL_ID = re.compile(r"[A-Za-z0-9._-]{1,96}")
# 桌面 create_thread 和 send_message_to_thread 的共同枚举。
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
PROBE_TIMEOUT = 20


class InvalidAgentId(ValueError):
    """持久化身份异常时保留现场，避免自动换号导致任务归属丢失。"""


def installation_id(folder):
    """仅在持有 listener.lock 时调用。先写完临时文件，再原子发布给接管者。"""
    path = folder / "agent-id"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise InvalidAgentId()
    try:
        with path.open("rb") as stream:
            value = stream.read(38)
    except FileNotFoundError:
        identity = str(uuid4())
        fd, name = tempfile.mkstemp(dir=folder, prefix=".agent-id-")
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write((identity + "\n").encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        return identity
    try:
        identity = value.decode("ascii").removesuffix("\n")
        parsed = UUID(identity)
        if parsed.version != 4 or str(parsed) != identity:
            raise ValueError()
    except ValueError as exc:
        raise InvalidAgentId() from exc
    return identity


def valid_path(path):
    return (isinstance(path, str) and path.startswith("/") and "\x00" not in path
            and len(path.encode()) <= 4096 and ".." not in Path(path).parts)


def local_projects(paths, allowed):
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise ValueError("projects")
    rows = []
    for path, count in sorted(Counter(paths).items()):
        if allowed is not None and path not in allowed:
            continue
        # 任务会规范化 workspace，再按原路径唯一匹配桌面项目。
        if (count != 1 or not valid_path(path) or str(Path(path)) != path
                or not os.path.isdir(path) or not os.access(path, os.R_OK | os.X_OK)):
            continue
        row = dict(path=path)
        if allowed and allowed[path]:
            row["projectKey"] = allowed[path]
        rows.append(row)
    return rows


def executable(override):
    if override:
        return override
    # 同机的 PATH 可能指向另一版 CLI，优先使用桌面端随附的二进制。
    for root in (Path("/Applications"), Path.home() / "Applications"):
        for app in ("Codex.app", "ChatGPT.app"):
            resources = root / app / "Contents/Resources"
            for relative in ("codex-cli/CodexCLI.app/Contents/MacOS/codex", "codex"):
                candidate = resources / relative
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
    return shutil.which("codex") or "codex"


async def read_models(proc):
    async def rpc(method, params, seq=None):
        msg = dict(method=method, params=params)
        if seq is not None:
            msg["id"] = seq
        proc.stdin.write(json.dumps(msg).encode() + b"\n")
        await proc.stdin.drain()
        if seq is None:
            return
        while line := await proc.stdout.readline():
            reply = json.loads(line)
            if not isinstance(reply, dict) or "method" in reply or reply.get("id") != seq:
                continue
            if "error" in reply or "result" not in reply:
                raise ValueError("app-server response")
            return reply["result"]
        raise EOFError("app-server closed")

    await rpc("initialize", dict(clientInfo=dict(name="agent_ws", version="1.6.0"), capabilities={}), 1)
    await rpc("initialized", {})
    models = {}
    cursor = None
    seen = set()
    # 任一页失败时丢弃整份目录，避免把部分结果当成完整清单。
    for seq in range(2, 102):
        page = await rpc("model/list", dict(includeHidden=False, cursor=cursor, limit=100), seq)
        if not isinstance(page["data"], list):
            raise ValueError("model data")
        for entry in page["data"]:
            model = entry["model"]
            if entry.get("hidden") or not MODEL_ID.fullmatch(model):
                continue
            efforts = {item["reasoningEffort"] for item in entry["supportedReasoningEfforts"]}
            models.setdefault(model, set()).update(efforts.intersection(EFFORTS))
        cursor = page.get("nextCursor")
        if cursor is None:
            return [dict(model=model, levels=[e for e in EFFORTS if e in supported])
                    for model, supported in sorted(models.items()) if supported]
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("model cursor")
        seen.add(cursor)
    raise ValueError("too many model pages")


async def discover(override):
    # 无需启动聊天，也不把 WebSocket 请求头或令牌交给子进程。
    env = {k:v for k,v in os.environ.items()
           if not k.startswith("WS_") and k != os.environ.get("WS_TOKEN_ENV")}
    proc = await asyncio.create_subprocess_exec(
        executable(override), "app-server", "--listen", "stdio://", env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024)
    try:
        async with asyncio.timeout(PROBE_TIMEOUT):
            return await read_models(proc)
    finally:
        proc.stdin.close()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except TimeoutError:
                pass
            finally:
                # 包括关闭监听时恰好取消了上面的等待。
                if proc.returncode is None:
                    proc.kill()
                    await proc.communicate()


class Inventory:
    """每代监听者独立保存最新快照。采集不续调度租约，不触碰任务队列。"""
    def __init__(self, settings, flush):
        self.settings = settings
        self.flush = flush
        self.ready = asyncio.Event()
        self.expiry = None
        self.closed = False
        self.refresh_task = None
        self.packet = None

    def publish(self, projects, models, errors):
        packet = dict(type="register", agentId=self.settings["agent_id"], agentType="CODEX",
                      maxConcurrency=self.settings["max_concurrency"],
                      workspaces=projects, capabilities=models)
        if errors:
            packet["errors"] = errors
        if packet != self.packet:
            self.packet = packet
            self.flush.set()
        self.ready.set()

    def expire(self):
        self.publish([], [], ["inventory_stale"])

    async def close(self):
        self.closed = True
        if self.refresh_task:
            self.refresh_task.cancel()
            await asyncio.gather(self.refresh_task, return_exceptions=True)
        if self.expiry:
            self.expiry.cancel()

    async def refresh(self, paths):
        if self.closed or self.refresh_task:
            raise ValueError("refresh unavailable")
        # 停止监听时只取消采集本身，保留外层 MCP 调用以便向调度脚本返回结束状态。
        self.refresh_task = asyncio.create_task(self.collect(paths))
        try:
            return await self.refresh_task
        except asyncio.CancelledError:
            if self.closed:
                return dict(state="expired")
            raise
        finally:
            self.refresh_task = None

    async def collect(self, paths):
        errors = []
        try:
            projects = await asyncio.wait_for(asyncio.to_thread(
                local_projects, paths, self.settings["report_projects"]), 10)
        except (OSError, ValueError):
            errors.append("projects_unavailable")
            projects = []
        try:
            models = await discover(self.settings["codex_bin"])
        except (EOFError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            errors.append("models_unavailable")
            models = []
        self.publish(projects, models, errors)
        if self.expiry:
            self.expiry.cancel()
        self.expiry = asyncio.get_running_loop().call_later(
            self.settings["report_seconds"] + 60, self.expire)
        return dict(state="updated", projects=len(projects), models=len(models), errors=errors)
