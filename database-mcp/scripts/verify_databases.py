"""No model turn. Only metadata, constant queries and a missing-key read."""
import argparse
from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
import select
import subprocess
import sys
import uuid

import register
from datasources import ENGINES, ROOT, identifier, load

sys.path.insert(0, str(ROOT.parent / "shared"))
import codex_client


def decode(result, source):
    data = json.loads(result["content"][0]["text"])
    if result.get("isError"):
        raise RuntimeError(data["error"])
    if source is None:
        return data
    if data["datasource"] != source:
        raise RuntimeError("wrong_source")
    return data["result"]


def expected_sources(kind):
    """Check the service inventory against independent, local policy files."""
    expected = {}
    for path in sorted((ROOT / "config" / kind).glob("*.json")):
        name = identifier(path.stem)
        cfg = load(path)
        if cfg["id"] != name or type(cfg["enabled"]) is not bool:
            raise SystemExit("Invalid profile")
        if cfg["enabled"]:
            expected[name] = cfg["policy"].get("writable", False)
    return expected


def select_sources(expected, source):
    if not expected or (source is not None and source not in expected):
        raise SystemExit("No matching enabled source in scope")
    return sorted(expected) if source is None else [source]


def check_inventory(call, kind, expected):
    # Listing metadata does not open database connections. Never probe an unexpected ID.
    result = call("list_datasources")
    if result["engine"] != kind:
        raise SystemExit("Unexpected engine")
    items = result["sources"]
    if (len(items) != len(expected) or {x["id"] for x in items} != set(expected)
            or any(x["writable"] is not expected[x["id"]] for x in items)):
        raise SystemExit("Unexpected source visibility or write policy")


def check_claude(directory, name, launcher):
    # Confirm the effective CLI scope before probing the user-level launcher.
    status = register.claude_cli(directory, "get", name)
    fields = {}
    for line in status.splitlines():
        key, sep, value = line.strip().partition(":")
        if sep and key in ("Scope", "Status", "Command", "Args"):
            if key in fields:
                raise RuntimeError("ambiguous_claude_registration")
            fields[key] = value.strip()
    if (fields.get("Status") not in ("Connected", "✔ Connected")
            or not fields.get("Scope", "").startswith("User config")
            or fields.get("Command") != str(launcher) or fields.get("Args") != ""):
        raise RuntimeError("claude_not_connected_or_wrong_scope")


@contextmanager
def transport(directory, launcher):
    """Direct STDIO probe, without starting a model turn."""
    with subprocess.Popen([str(launcher)], cwd=directory, text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        def send(**message):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            proc.stdin.flush()

        def rpc(method, **params):
            send(id=1, method=method, params=params)
            if not select.select([proc.stdout], [], [], 32)[0]:
                raise RuntimeError("transport_timeout")
            reply = json.loads(proc.stdout.readline())
            if reply.get("id") != 1 or "result" not in reply:
                raise RuntimeError("unexpected_stdio_response")
            return reply["result"]

        def call(tool, **args):
            return decode(rpc("tools/call", name=tool, arguments=args), args.get("datasource"))

        try:
            rpc("initialize", protocolVersion="2025-11-25", capabilities={},
                clientInfo={"name": "database_check", "version": "1.0"})
            send(method="notifications/initialized")
            yield call
        finally:
            proc.stdin.close()
            try:
                proc.wait(4)
            except subprocess.TimeoutExpired:
                proc.kill()


@contextmanager
def connect(client, name, launcher):
    if client is None:
        check_claude(ROOT, name, launcher)
        with transport(ROOT, launcher) as call:
            yield call
    else:
        client.check_server(name, {"list_datasources", "health_check"})

        def call(tool, **args):
            return decode(client.call(name, tool, **args), args.get("datasource"))

        yield call


def verify(call, kind, source, writable):
    def read(tool, **kwargs):
        return call(tool, datasource=source, **kwargs)

    status = read("health_check")
    if status["connected"] is not True or status["writable"] is not writable:
        raise RuntimeError("not_connected_or_wrong_policy")
    if kind == "redis":
        key = "mcp:verify:" + uuid.uuid4().hex
        if read("ttl", key=key)["ttl"] != -2 or read("get", key=key)["type"] != "none":
            raise RuntimeError("missing_key_check")
        page = read("scan_keys", pattern=key, limit=5)
        if page["keys"]:
            raise RuntimeError("unexpected_key")
        return "PING, TTL, GET, SCAN"
    tables = read("list_tables", limit=5)
    if kind == "taos":
        stables = read("list_stables", limit=5)
        tables = stables or tables
    if not tables:
        raise RuntimeError("empty_metadata")
    cols = read("describe_table", table=tables[0]["name"])
    if not cols:
        raise RuntimeError("empty_columns")
    sql = "SELECT 1 AS MCP_OK FROM DUAL" if kind=="dm" else "SELECT DATABASE()"
    rows = read("query_sql", sql=sql, limit=1)
    if len(rows) != 1:
        raise RuntimeError("test_query_failed")
    val = next(iter(rows[0].values()))
    cfg = load(ROOT / "config" / kind / (source + ".json"))
    expected = "1" if kind=="dm" else cfg["connection"]["database"]
    if str(val).lower() != expected.lower():
        raise RuntimeError("target_mismatch")
    return "health, metadata, columns, query"


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--host", choices=register.HOSTS, default="codex")
    parser.add_argument("--engine", choices=ENGINES)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--source", type=identifier)
    selection.add_argument("--all", action="store_true")
    args = parser.parse_args()
    if args.source and not args.engine:
        parser.error("--source requires --engine")
    kinds = [args.engine] if args.engine else ENGINES
    inventories = {k: expected_sources(k) for k in kinds}
    targets = {k: select_sources(inventories[k], args.source) for k in kinds}
    launchers = {k + "-mcp": ROOT / (k + "-mcp") / "run.sh" for k in kinds}
    codex = args.host == "codex"
    servers = codex_client.registrations() if codex else register.claude_servers()
    for name, launcher in launchers.items():
        if not register.registered(servers, name, launcher):
            raise SystemExit("Missing global registration for " + name)
        if not codex and servers[name].get("env"):
            raise SystemExit("Cannot reproduce custom Claude environment")

    failures = 0
    with codex_client.session(ROOT, servers, launchers) if codex else nullcontext() as client:
        for kind in kinds:
            name = kind + "-mcp"
            with connect(client, name, launchers[name]) as call:
                check_inventory(call, kind, inventories[kind])
                for source in targets[kind]:
                    try:
                        passed = verify(call, kind, source, inventories[kind][source])
                        print("PASS", args.host, kind, source, passed)
                    except RuntimeError as err:
                        failures += 1
                        print("FAIL", args.host, kind, source, err)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
