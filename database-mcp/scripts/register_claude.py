"""Register and check scoped database services through the installed Claude Code CLI."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import subprocess

from datasources import ENGINES, ROOT, identifier, load
from verify_databases import (
    add_scope, check_inventory, decode, expected_sources, select_sources, verify,
)


def cli(directory, *args):
    env = {**os.environ, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "NO_COLOR": "1"}
    r=subprocess.run(["claude","mcp",*args], cwd=directory, env=env,
                     capture_output=True, text=True, timeout=35)
    if r.returncode:
        raise RuntimeError("claude_mcp_"+args[0]+"_failed")
    return r.stdout


def entry(directory,name):
    config=Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home())/".claude.json"
    if not config.exists():
        return None
    data=json.loads(config.read_text())
    return data.get("projects",{}).get(str(directory),{}).get("mcpServers",{}).get(name)


@contextmanager
def transport(directory,cfg):
    with subprocess.Popen([cfg["command"], *cfg["args"]],cwd=directory,text=True,
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
        def rpc(method,**params):
            proc.stdin.write(json.dumps(dict(jsonrpc="2.0",method=method,id=1,params=params))+"\n")
            proc.stdin.flush()
            if not select.select([proc.stdout],[],[],32)[0]:
                raise RuntimeError("transport_timeout")
            return json.loads(proc.stdout.readline())["result"]
        def call(server,tool,**args):
            return decode(rpc("tools/call",name=tool,arguments=args),args.get("datasource"))
        try:
            rpc("initialize",protocolVersion="2025-11-25")
            proc.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            proc.stdin.flush()
            yield call
        finally:
            proc.stdin.close()
            try:
                proc.wait(4)
            except subprocess.TimeoutExpired:
                proc.kill()


def setup(project, engine, register, allow_write, check, source=None, all_sources=False):
    project = identifier(project)
    binding = load(ROOT / "config/projects" / (project + ".json"))
    directory = Path(binding["root"]).resolve(strict=True)
    if not directory.is_dir() or directory == Path.home():
        raise SystemExit("Invalid project directory")
    expected = expected_sources(engine, project, read_only=not allow_write)
    if check:
        targets = select_sources(expected, source, all_sources)
    elif source is not None or all_sources:
        raise SystemExit("Source selection requires --check")
    name = engine + "-mcp"
    cfg = {"type": "stdio", "command": str(ROOT/name/"run.sh"), "args": ["--project", project]}
    if not allow_write:
        cfg["args"].append("--read-only")
    actual = entry(directory, name)
    if actual is None and register:
        cli(directory, "add-json", "--scope", "local", name, json.dumps(cfg))
        actual = entry(directory, name)
    if actual != cfg:
        raise RuntimeError("missing_or_conflicting_registration")
    if not check:
        return
    status = cli(directory, "get", name)
    fields = {}
    for line in status.splitlines():
        key, sep, value = line.strip().partition(":")
        if sep and key in ("Scope", "Status", "Command", "Args"):
            if key in fields:
                raise RuntimeError("ambiguous_claude_registration")
            fields[key] = value.strip()
    if (fields.get("Status") not in ("Connected", "✔ Connected")
            or not fields.get("Scope", "").startswith("Local config")
            or fields.get("Command") != cfg["command"]
            or fields.get("Args", "").split() != cfg["args"]):
        raise RuntimeError("claude_not_connected_or_wrong_scope")
    with transport(directory, actual) as call:
        check_inventory(call, name, expected)
        for target in targets:
            print("PASS Claude local + STDIO", project, engine, target, verify(call, engine, target))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("project")
    parser.add_argument("engine", choices=ENGINES)
    parser.add_argument("--register", action="store_true")
    parser.add_argument("--allow-writes-by-policy", action="store_true")
    parser.add_argument("--check", action="store_true")
    add_scope(parser, required=False)
    a = parser.parse_args()
    if not (a.register or a.check):
        parser.error("Choose --register or --check")
    setup(a.project, a.engine, a.register, a.allow_writes_by_policy, a.check, a.source, a.all)
