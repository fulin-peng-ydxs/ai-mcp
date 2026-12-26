"""No model turn. Only metadata, constant queries and a missing-key read."""
import argparse
import json
from pathlib import Path
import sys
import uuid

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


def add_scope(parser, required=True):
    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument("--source", type=identifier, help="Verify only this enabled source")
    group.add_argument("--all", action="store_true", help="Verify every enabled source in scope")


def expected_sources(kind, project=None, read_only=False):
    """Use the private inventory as the independent reference for visibility and write flags."""
    folder = ROOT / "config" / kind
    if project is None:
        names = [p.stem for p in folder.glob("*.json")]
    else:
        binding = load(ROOT / "config/projects" / (identifier(project) + ".json"))
        names = binding["sources"].get(kind)
        if not isinstance(names, list) or not names:
            raise SystemExit("Missing project binding")
    expected = {}
    for name in names:
        cfg = load(folder / (identifier(name) + ".json"))
        if cfg["id"] != name or type(cfg["enabled"]) is not bool:
            raise SystemExit("Invalid profile")
        if cfg["enabled"]:
            expected[name] = not read_only and cfg["policy"].get("writable", False)
    return expected


def select_sources(expected, source, all_sources):
    if (source is not None) == all_sources:
        raise SystemExit("Choose --source or --all")
    if not expected or (source is not None and source not in expected):
        raise SystemExit("No matching enabled source in scope")
    return sorted(expected) if all_sources else [source]


def check_inventory(call, name, expected):
    # Listing metadata does not open database connections. Never probe an unexpected ID.
    items = call(name, "list_datasources")["sources"]
    if (len(items) != len(expected) or {x["id"] for x in items} != set(expected)
            or any(x["writable"] is not expected[x["id"]] for x in items)):
        raise SystemExit("Unexpected source visibility or write policy")


def codex_scope(kind, servers):
    entry = servers[kind + "-mcp"]
    args = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    args.add_argument("--read-only", action="store_true")
    args.add_argument("--project", type=identifier)
    scope = args.parse_args(entry.get("args", []))
    return expected_sources(kind, scope.project, scope.read_only)


def verify(call, kind, source):
    def read(tool, **kwargs):
        return call(kind+"-mcp", tool, datasource=source, **kwargs)

    if read("health_check")["connected"] is not True:
        raise RuntimeError("not_connected")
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
    parser.add_argument("--engine", choices=ENGINES)
    add_scope(parser)
    args = parser.parse_args()
    if args.source and not args.engine:
        parser.error("--source requires --engine")
    kinds = [args.engine] if args.engine else ENGINES
    servers = codex_client.registrations()
    launchers = {k + "-mcp": ROOT / (k + "-mcp") / "run.sh" for k in kinds}
    if not launchers.keys() <= servers.keys():
        raise SystemExit("Missing database registration")
    inventories = {k: codex_scope(k, servers) for k in kinds}
    targets = {k: select_sources(inventories[k], args.source, args.all) for k in kinds}
    failures = 0
    with codex_client.session(ROOT, servers, launchers) as client:
        def call(server, tool, **kwargs):
            return decode(client.call(server, tool, **kwargs), kwargs.get("datasource"))

        for kind in kinds:
            name = kind + "-mcp"
            client.check_server(name, {"list_datasources", "health_check"})
            check_inventory(call, name, inventories[kind])
            for source in targets[kind]:
                try:
                    passed = verify(call, kind, source)
                    print("PASS", kind, source, passed)
                except RuntimeError as err:
                    failures += 1
                    print("FAIL", kind, source, err)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
