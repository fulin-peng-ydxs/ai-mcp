"""仅首次注册时写入默认值，再次执行保留 Codex 中的环境设置。"""
import json
import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / ".codex-mcp/websocket"))
from endpoint import DEFAULT_ENV


def register(host):
    path = host / "config.toml"
    command = str(ROOT / ".codex-mcp/websocket/run.sh")
    original = path.read_bytes() if path.exists() else b""
    entry = tomllib.loads(original.decode()).get("mcp_servers", {}).get("codex-ws")
    if entry is not None:
        if entry.get("command") != command:
            raise SystemExit("已存在同名服务，保留原注册。")
        print("codex-ws 已注册，保留现有设置。")
        return

    lines = ["", "[mcp_servers.codex-ws]", f"command = {json.dumps(command)}",
             "tool_timeout_sec = 87000", "", "[mcp_servers.codex-ws.env]"]
    lines.extend(f"{key} = {json.dumps(val)}" for key, val in DEFAULT_ENV.items())
    suffix = ("\n".join(lines) + "\n").encode()
    tomllib.loads((original + suffix).decode())
    host.mkdir(mode=0o700, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        if stream.read() != original:
            raise SystemExit("Codex 注册已变化，请重新核对。")
        stream.write(suffix)
    print("已注册 codex-ws。")


if __name__ == "__main__":
    os.umask(0o077)
    register(Path(os.getenv("CODEX_HOME") or Path.home()/".codex"))
