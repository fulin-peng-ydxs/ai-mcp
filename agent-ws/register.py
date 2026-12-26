"""仅首次注册时写入默认值，再次执行保留 Codex 中的环境设置。"""
import json
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / ".codex-mcp/websocket"))
from endpoint import DEFAULT_ENV


def register(host):
    path = host / "config.toml"
    launcher = Path(".codex-mcp/websocket/run.sh")
    command = str(ROOT / launcher)
    previous = ROOT.with_name("codex-ws") / launcher
    original = path.read_bytes() if path.exists() else b""
    config = tomllib.loads(original.decode())
    servers = config.get("mcp_servers", {})
    entry = servers.get("agent-ws")
    legacy = servers.get("codex-ws")
    old_command = str(previous)
    rename = legacy is not None and legacy.get("command") in (command, old_command)
    relocate = entry is not None and entry.get("command") == old_command and old_command != command
    if rename or relocate:
        if rename and entry is not None:
            raise SystemExit("新旧名称同时存在，请核对注册后再迁移。")
        updated = original
        if rename:
            updated = re.sub(rb'(?m)^(\s*\[\s*mcp_servers\s*\.\s*)codex-ws(?=\s*[.\]])',
                             rb'\1agent-ws', updated)
            servers["agent-ws"] = servers.pop("codex-ws")
        # 仅接管已迁走的同级旧目录，不覆盖仍在使用的其他安装。
        if servers["agent-ws"]["command"] != command:
            if previous.exists():
                raise SystemExit("旧目录仍有启动脚本，保留原注册。")
            lines = updated.splitlines(keepends=True)
            in_service = False
            for index, line in enumerate(lines):
                if line.lstrip().startswith(b"["):
                    in_service = line.split(b"#", 1)[0].strip() == b"[mcp_servers.agent-ws]"
                elif in_service and re.match(rb"\s*command\s*=", line):
                    lines[index] = line.replace(json.dumps(old_command).encode(), json.dumps(command).encode(), 1)
                    break
            updated = b"".join(lines)
            servers["agent-ws"]["command"] = command
        if tomllib.loads(updated.decode()) != config:
            raise SystemExit("未能无损迁移，保留原配置。")
        target = path.resolve()
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            temp = Path(tmp.name)
        try:
            temp.write_bytes(updated)
            if target.read_bytes() != original:
                raise SystemExit("Codex 注册已变化，请重新核对。")
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        print("已迁移 agent-ws 注册，保留现有设置。")
        return
    if entry is not None:
        if entry.get("command") != command:
            raise SystemExit("已存在同名服务，保留原注册。")
        print("agent-ws 已注册，保留现有设置。")
        return

    lines = ["", "[mcp_servers.agent-ws]", f"command = {json.dumps(command)}",
             "tool_timeout_sec = 87000", "", "[mcp_servers.agent-ws.env]"]
    lines.extend(f"{key} = {json.dumps(val)}" for key, val in DEFAULT_ENV.items())
    suffix = ("\n".join(lines) + "\n").encode()
    tomllib.loads((original + suffix).decode())
    host.mkdir(mode=0o700, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        if stream.read() != original:
            raise SystemExit("Codex 注册已变化，请重新核对。")
        stream.write(suffix)
    print("已注册 agent-ws。")


if __name__ == "__main__":
    os.umask(0o077)
    register(Path(os.getenv("CODEX_HOME") or Path.home()/".codex"))
