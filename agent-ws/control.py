"""查看全局监听状态，优雅停机或解除停机标记。"""
import argparse
import fcntl
import sqlite3
import sys
import tomllib
import os
import json
import time
from pathlib import Path

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / ".codex-mcp/websocket"))
from endpoint import DEFAULT_ENV, queue_file

p = argparse.ArgumentParser()
p.add_argument("action", choices=["status","stop","enable","resolve","fingerprint"], default="status", nargs="?")
p.add_argument("--confirmed-idle", metavar="TASK_ID", help="仅限已人工确认原会话结束的任务")
args = p.parse_args()
if (args.action == "resolve") != bool(args.confirmed_idle):
    p.error("解除遗留占用请使用 resolve --confirmed-idle TASK_ID")
state = root / "state"
if args.action == "fingerprint":
    from pairing import public_info, AuthError
    try:
        info = public_info(state)
    except (AuthError, OSError):
        raise SystemExit("本机公钥记录异常，请检查身份文件。") from None
    if "fingerprint" not in info:
        raise SystemExit("尚未初始化公钥，请先启动新版监听，再检查 health_check 的 authentication。")
    print("Agent ID", info["agentId"])
    print("Ed25519 · SHA-256", info["fingerprint"])
    raise SystemExit(0)
active_queue = None
state.mkdir(mode=0o700, exist_ok=True)
flag = state/"STOP"
if args.action == "stop":
    flag.touch()
elif args.action == "enable":
    flag.unlink(missing_ok=True)
status = state/"status.json"
with (state/"listener.lock").open("a+") as f:
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("idle")
        if status.exists():
            previous = json.loads(status.read_text())
            if previous.get("state") == "heartbeat_expired":
                print("上次监听因调度心跳超时退出", time.ctime(previous["at"]))
    except BlockingIOError:
        if status.exists():
            record = json.loads(status.read_text())
            active_queue = record.get("queue")
            record.pop("lease", None)
            print(record)
            if record.get("recovery"):
                recovery = record["recovery"]
                print("本次接管信号", recovery["signal"], "时间", time.ctime(recovery["at"]))
            if record.get("heartbeatAt"):
                age = max(0, int(time.time()) - record["heartbeatAt"])
                print("上次调度心跳距今", age, "秒，超时阈值", record["heartbeatTimeout"], "秒")
        else:
            print("starting")
print("stop requested:",flag.exists())
# 命令行管理进程不会继承 MCP 的专属环境。按注册的地址、租户及最后一次成功认证的范围定位队列。
host = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex") / "config.toml"
registry = tomllib.loads(host.read_text()) if host.is_file() else {}
registered = registry.get("mcp_servers", {}).get("agent-ws", {}).get("env", {})
url = registered.get("WS_URL", os.environ.get("WS_URL", DEFAULT_ENV["WS_URL"]))
headers = json.loads(registered.get("WS_HEADERS", os.environ.get("WS_HEADERS", "{}")))
db = queue_file(state, url, headers)
print("configured queue:",db.name)
if active_queue and active_queue != db.name:
    print("当前监听尚未认证或范围不同，请核对地址、租户与认证状态。")
if args.action == "resolve":
    with (state/"listener.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("监听仍在运行，请先 stop 并等待退出")
        if not flag.exists() or not db.is_file():
            sys.exit("需要先 stop，且当前队列必须存在")
        with sqlite3.connect(f"file:{db}?mode=rw", uri=True) as conn:
            if not any(row[1] == "workspace" for row in conn.execute("PRAGMA table_info(jobs)")):
                sys.exit("该队列没有遗留占用记录")
            row = conn.execute("SELECT thread,status FROM jobs WHERE id=? AND workspace IS NOT NULL",
                               (args.confirmed_idle,)).fetchone()
            if row and row[1] == "recovering":
                result = dict(type="result",id=args.confirmed_idle,threadId=row[0],ok=False,
                              error="manually_resolved_check_before_retry")
                conn.execute("""UPDATE jobs SET status='outbox',workspace=NULL,dispatch=NULL,
                                result=?,updated=unixepoch() WHERE id=? AND status='recovering'""",
                             (json.dumps(result),args.confirmed_idle))
            elif not conn.execute("""UPDATE jobs SET workspace=NULL WHERE id=? AND workspace IS NOT NULL
                                     AND status IN ('acked','outbox')""", (args.confirmed_idle,)).rowcount:
                sys.exit("未找到对应的遗留占用")
        print("已解除指定占用，停机标记保留")
if db.is_file():
    conn = sqlite3.connect(f"file:{db}?mode=ro",uri=True)
    for row in conn.execute("SELECT status,count(*) FROM jobs GROUP BY status"):
        print(*row)
    if any(row[1] == "workspace" for row in conn.execute("PRAGMA table_info(jobs)")):
        for key, thread in conn.execute("""SELECT id,thread FROM jobs WHERE workspace IS NOT NULL
                                           AND status IN ('acked','outbox')"""):
            print("遗留占用", key, thread or "未记录会话 ID，需人工核实")
        if any(row[1] == "dispatch" for row in conn.execute("PRAGMA table_info(jobs)")):
            for key, thread, plan, since in conn.execute(
                    "SELECT id,thread,dispatch,updated FROM jobs WHERE status='recovering'"):
                print("自动找回中", key, thread or json.loads(plan)["title"], "开始于",time.ctime(since))
