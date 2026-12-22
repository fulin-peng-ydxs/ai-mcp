"""仅在新调度申请启动时，核验并回收本机失联的 codex-ws 监听者。"""
import asyncio
import fcntl
import json
import math
import os
from pathlib import Path
import secrets
import signal
import struct
import subprocess
import sys
import time


GRACE = 10
RECHECK = 1
TERM_WAIT = 3
GUARD_TIMEOUT = 30
SCRIPT = Path(__file__).resolve().with_name("server.py")


def process(pid):
    """只接受本用户、使用相同入口的监听进程。"""
    parts = subprocess.check_output(
        ["/bin/ps", "-ww", "-o", "uid=,lstart=,command=", "-p", str(pid)],
        text=True, env={"LC_ALL":"C"}, stderr=subprocess.DEVNULL, timeout=2
    ).strip().split(None, 6)
    if (len(parts) != 7 or parts[0] != str(os.getuid())
            or not parts[6].endswith(" -u " + str(SCRIPT))):
        raise ValueError("unexpected process")
    return " ".join(parts[1:6]), parts[6]


def identify():
    if Path(sys.argv[0]).resolve() == SCRIPT:
        try:
            return process(os.getpid())
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return None, None


def register(folder, role="listener"):
    # Darwin 的 flock 不能直接查询持有者 PID。持有主锁期间再持有一把
    # 可用 F_GETLK 核验的进程锁。仅在主锁释放时关闭此描述符。
    handle = (folder / f"{role}.owner").open("a+b")
    try:
        fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        token = secrets.token_hex(16)
        handle.truncate(0)
        handle.write(token.encode("ascii"))
        handle.flush()
        return handle, token
    except BaseException:
        handle.close()
        raise


def holder(folder, token, role="listener"):
    if sys.platform == "darwin":
        fmt, args, index = "qqihh", (0, 0, 0, fcntl.F_WRLCK, 0), 2
    elif sys.platform == "linux" and struct.calcsize("P") == 8:
        fmt, args, index = "hhqqi4x", (fcntl.F_WRLCK, 0, 0, 0, 0), 4
    else:
        raise ValueError("unsupported platform")
    with (folder / f"{role}.owner").open("rb") as handle:
        if not token or handle.read(64) != token.encode("ascii"):
            raise ValueError("owner changed")
        result = fcntl.fcntl(handle, fcntl.F_GETLK, struct.pack(fmt, *args))
        return struct.unpack(fmt, result)[index]


def read_status(folder, role="listener"):
    info = json.loads((folder / ("status.json" if role == "listener" else "takeover.json")).read_text())
    if not isinstance(info, dict):
        raise ValueError("invalid listener status")
    return info


def overdue(info, role="listener"):
    if role == "takeover":
        return expired(info.get("startedMono"), info.get("startedAt"), GUARD_TIMEOUT)
    stamp = info.get("heartbeatMono")
    wall = info.get("heartbeatAt")
    if stamp is None and wall is None and info.get("state") == "connecting":
        stamp, wall = info.get("startedMono"), info.get("startedAt")
    timeout = info.get("heartbeatTimeout")
    return type(timeout) is int and 3 <= timeout <= 3600 and expired(stamp, wall, timeout + GRACE)


def expired(stamp, wall, seconds):
    return (type(stamp) in (float, int) and math.isfinite(stamp) and stamp > 0
            and type(wall) is int and 0 < wall < time.time() - seconds
            and time.monotonic() - stamp > seconds)


def verify(folder, info, role="listener"):
    pid = info["pid"]
    if (type(pid) is not int or pid <= 1 or pid == os.getpid() or not overdue(info, role)
            or (role == "listener" and info["state"] not in ("connecting", "connected", "reconnecting"))
            or Path(sys.argv[0]).resolve() != SCRIPT):
        return False
    born, command = process(pid)
    if born != info["processStart"] or command != process(os.getpid())[1]:
        return False
    # 还需确认目标进程确实打开了本目录的主锁文件。
    path = folder / f"{role}.lock"
    if sys.platform == "darwin":
        opened = subprocess.check_output(
            ["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-Fp", str(path.resolve())],
            text=True, stderr=subprocess.DEVNULL, timeout=2)
        if f"p{pid}" not in opened.splitlines():
            return False
    elif not any(fd.resolve() == path.resolve() for fd in Path(f"/proc/{pid}/fd").iterdir()):
        return False
    current = read_status(folder, role)
    keys = ("pid", "lease", "processStart", "startedAt", "startedMono",
            "heartbeatAt", "heartbeatMono", "heartbeatTimeout")
    return (all(info.get(k) == current.get(k) for k in keys)
            and overdue(current, role)
            and not (folder / "STOP").exists()
            and holder(folder, info["lease"], role) == pid)


def try_lock(handle):
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


async def reclaim(folder, role, info, available):
    """对两类锁使用同样的核验及退出流程。通过内核确认旧持有者退出或放锁。"""
    if not await asyncio.to_thread(verify, folder, info, role):
        return "unverified"
    await asyncio.sleep(RECHECK)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if (folder / "STOP").exists():
            return "stopped"
        if available():
            return "ready"
        if not await asyncio.to_thread(verify, folder, info, role):
            return "unverified"
        if (folder / "STOP").exists():
            return "stopped"
        if available():
            return "ready"
        pid = holder(folder, info["lease"], role)
        if pid != info["pid"] or pid <= 1 or pid == os.getpid():
            return "unverified"
        if role == "takeover":
            # 不能因为接管锁过期而终止已经晋升为监听者的进程。
            current = read_status(folder)
            if current["pid"] == pid or not overdue(current):
                return "unverified"
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass
        until = time.monotonic() + TERM_WAIT
        while time.monotonic() < until:
            if (folder / "STOP").exists():
                return "stopped"
            if available():
                return sig.name
            await asyncio.sleep(.1)
    return "locked"


async def recover(bridge, owner):
    """只在监听超时后竞争接管锁。接管者自身挂起时也可被独立核验、回收。"""
    folder = bridge.folder
    if bridge.owner or bridge.closing:
        return "duplicate"
    try:
        info = read_status(folder)
        if not overdue(info):
            return "duplicate"
        with (folder / "takeover.lock").open("a+") as guard:
            if not try_lock(guard):
                previous = read_status(folder, "takeover")
                if not overdue(previous, "takeover"):
                    return "contended"
                if not await asyncio.to_thread(verify, folder, info):
                    return "unverified"
                result = await reclaim(folder, "takeover", previous, lambda: try_lock(guard))
                if result not in ("ready", "SIGTERM", "SIGKILL"):
                    return result
            handle, token = register(folder, "takeover")
            with handle:
                temp = folder / "takeover.tmp"
                temp.write_text(json.dumps(dict(pid=os.getpid(), processStart=bridge.process_start,
                                                lease=token, startedMono=time.monotonic(), startedAt=int(time.time()))))
                temp.replace(folder / "takeover.json")
                if bridge.stop_file.exists():
                    return "stopped"
                # 持有接管锁时只查询内核记录，不再临时持有监听锁。避免卡死时同时占用两把锁。
                def released():
                    return holder(folder, info["lease"]) != info["pid"]

                result = await reclaim(folder, "listener", info, released)
        if result not in ("ready", "SIGTERM", "SIGKILL"):
            return result
        # 身份锁在主锁前关闭。短暂等待主锁释放，新的监听者若已抢先启动则让出。
        until = time.monotonic() + TERM_WAIT
        while time.monotonic() < until:
            if bridge.stop_file.exists():
                return "stopped"
            if bridge.acquire(owner):
                return result
            if read_status(folder).get("lease") != info.get("lease"):
                return "contended"
            await asyncio.sleep(.1)
        return "locked"
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, subprocess.SubprocessError):
        return "unverified"
