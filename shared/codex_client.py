"""Read-only verification through a temporary Codex app-server thread, without a model turn."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import selectors
import subprocess
import time
import tomllib


def registrations():
    home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
    return tomllib.loads((home / "config.toml").read_text())["mcp_servers"]


def command_for(servers, launchers):
    if not launchers:
        raise ValueError("Select at least one MCP server")
    command = ["codex", "app-server", "--stdio"]
    for name, launcher in launchers.items():
        entry = servers.get(name, {})
        if (entry.get("command") != str(launcher) or "url" in entry
                or entry.get("enabled", True) is not True):
            raise SystemExit(f"Expected enabled STDIO registration for {name}")
    for name in sorted(servers.keys() - launchers.keys()):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
            raise SystemExit("Cannot isolate unrelated MCP registration")
        command.extend(["-c", f"mcp_servers.{name}.enabled=false"])
    return command


class Client:
    def __init__(self, proc, selected):
        self.proc = proc
        self.selected = frozenset(selected)
        self.seq = 0
        self.buf = b""

    def _send(self, message):
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.proc.stdin.flush()

    def _rpc(self, method, **params):
        self.seq += 1
        self._send(dict(id=self.seq, method=method, params=params))
        deadline = time.monotonic() + 45
        with selectors.DefaultSelector() as selector:
            selector.register(self.proc.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                if b"\n" not in self.buf:
                    if not selector.select(max(0, deadline - time.monotonic())):
                        break
                    chunk = os.read(self.proc.stdout.fileno(), 65536)
                    if not chunk:
                        raise SystemExit("Codex app-server stopped")
                    self.buf += chunk
                    continue
                line, self.buf = self.buf.split(b"\n", 1)
                message = json.loads(line)
                if message.get("id") != self.seq or "method" in message:
                    continue
                if "error" in message:
                    raise SystemExit(method + " failed, code=" + str(message["error"]["code"]))
                return message["result"]
        raise SystemExit(method + " timed out")

    def connect(self, root):
        self._rpc("initialize", clientInfo={"name": "mcp_check", "version": "1.0"},
                  capabilities={"experimentalApi": True})
        self._send({"method": "initialized"})
        self.thread = self._rpc("thread/start", ephemeral=True, cwd=str(root),
                                sandbox="read-only")["thread"]["id"]

    def check_server(self, name, required):
        if name not in self.selected:
            raise ValueError("Server outside verification scope")
        status = self._rpc("mcpServerStatus/list", threadId=self.thread, serverName=name)
        found = [item for item in status["data"] if item["name"] == name]
        if len(found) != 1 or found[0].get("runtimeStatus") != "connected" or found[0].get("httpOrigin"):
            raise SystemExit(f"{name} not connected via STDIO")
        if not required.issubset(found[0]["tools"]):
            raise SystemExit(f"Missing tools on {name}")
        print(name, "connected via Codex STDIO", len(found[0]["tools"]))

    def call(self, server, tool, **args):
        if server not in self.selected:
            raise ValueError("Server outside verification scope")
        return self._rpc("mcpServer/tool/call", threadId=self.thread, server=server,
                         tool=tool, arguments=args)


@contextmanager
def session(root, servers, launchers):
    command = command_for(servers, launchers)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, cwd=root) as proc:
        try:
            client = Client(proc, launchers)
            client.connect(root)
            yield client
        finally:
            proc.stdin.close()
            try:
                proc.wait(6)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
