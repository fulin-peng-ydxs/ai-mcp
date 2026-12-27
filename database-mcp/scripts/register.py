"""Preview or add one database launcher. Never start a server or rewrite existing entries."""
from contextlib import contextmanager, nullcontext
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib

from datasources import ENGINES, ROOT, unique

HOSTS = ("codex", "claude")


@contextmanager
def locked(path):
    # Lock a stable inode: atomic replacement changes the config file's inode.
    lock = path.with_name(".database-mcp.lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def read(path):
    if path.is_symlink():
        raise ValueError("Refusing a symlinked Codex config")
    return path.read_bytes() if path.exists() else None


def replace(path, before, after):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    pending = Path(stream.name)
    try:
        with stream:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        if read(path) != before:
            raise ValueError("Codex config changed concurrently")
        if before is None:
            os.link(pending, path)
        else:
            os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def registered(servers, name, launcher):
    """Only reuse an unambiguous global STDIO command with no startup arguments."""
    if not isinstance(servers, dict):
        raise ValueError("Invalid MCP registration table")
    for key, entry in servers.items():
        if not isinstance(entry, dict):
            raise ValueError("Invalid MCP registration")
        if key == name:
            if (entry.get("command") != str(launcher) or entry.get("type", "stdio") != "stdio"
                    or "url" in entry or entry.get("args", []) != []):
                raise ValueError("Conflicting registration for " + name)
        elif entry.get("command") and Path(entry["command"]).expanduser().resolve() == launcher.resolve():
            raise ValueError("Database launcher already registered under another name")
    return name in servers


def claude_servers():
    path = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(), object_pairs_hook=unique).get("mcpServers", {})


def claude_cli(directory, *args):
    env = {**os.environ, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "NO_COLOR": "1"}
    result = subprocess.run(["claude", "mcp", *args], cwd=directory, env=env,
                            capture_output=True, text=True, timeout=35)
    if result.returncode:
        raise RuntimeError("claude_mcp_" + args[0] + "_failed")
    return result.stdout


def register(host, engine, write=False):
    if host not in HOSTS or engine not in ENGINES:
        raise ValueError("Unsupported host or database engine")
    name = engine + "-mcp"
    launcher = ROOT / name / "run.sh"
    if not launcher.is_file() or not os.access(launcher, os.X_OK):
        raise ValueError("Database launcher unavailable")
    if host == "claude":
        if registered(claude_servers(), name, launcher):
            return "unchanged"
        if not write:
            return "would add"
        cfg = {"type": "stdio", "command": str(launcher)}
        claude_cli(ROOT, "add-json", "--scope", "user", name, json.dumps(cfg))
        if not registered(claude_servers(), name, launcher):
            raise RuntimeError("Missing Claude user registration")
        return "added"

    home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    path = home / "config.toml"
    if write:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with locked(path) if write else nullcontext():
        before = read(path)
        text = (before or b"").decode("utf-8")
        expected = tomllib.loads(text)
        servers = expected.setdefault("mcp_servers", {})
        if registered(servers, name, launcher):
            return "unchanged"
        servers[name] = {"command": str(launcher)}
        updated = text + f"\n[mcp_servers.{name}]\ncommand = {json.dumps(str(launcher), ensure_ascii=False)}\n"
        if tomllib.loads(updated) != expected:
            raise ValueError("Unexpected configuration change")
        if not write:
            return "would add"
        replace(path, before, updated.encode("utf-8"))
        return "added"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--host", choices=HOSTS, required=True)
    parser.add_argument("engine", choices=ENGINES)
    parser.add_argument("--register", action="store_true", help="Add missing registration (default: preview)")
    args = parser.parse_args()
    try:
        print(args.host, args.engine + "-mcp", register(args.host, args.engine, args.register))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, json.JSONDecodeError, TypeError):
        raise SystemExit("Unreadable or invalid host configuration") from None
    except subprocess.TimeoutExpired:
        raise SystemExit("CLI timeout, verify registration before retrying") from None
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None
