"""Unified STDIO endpoint for explicitly enabled, account-bound browser adapters."""
import json
import os
import sys

from adapter import Adapter, CATALOG, ROOT, failure

CONFIG = ROOT / "state/adapters.json"


def unique_keys(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Duplicate configuration key")
        fields[key] = value
    return fields


def read_settings(path=CONFIG):
    info = path.stat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Expected private settings")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


class BrowserMCP:
    def __init__(self, settings):
        if not isinstance(settings, dict):
            raise ValueError("Invalid adapter configuration")
        self.routes = {}
        self.tools = {}
        for name, config in settings.items():
            if (not isinstance(config, dict) or set(config) - {"enabled", "owner"}
                    or type(config.get("enabled")) is not bool):
                raise ValueError("Invalid adapter configuration")
            if not config["enabled"]:
                continue
            if name not in CATALOG:
                raise ValueError("Unknown adapter")
            adapter = Adapter(name, config.get("owner"))
            for tool, descriptor in adapter.tools.items():
                # Resolve exact names, including adapters and tools containing underscores.
                public = f"{name}_{tool}"
                if public in self.routes:
                    raise ValueError("Conflicting MCP tool names")
                self.routes[public] = (adapter, tool)
                self.tools[public] = dict(descriptor, name=public,
                                          description=f"[{name}] {descriptor['description']}")
        if not self.routes:
            raise ValueError("No enabled adapters")

    def call(self, name, args):
        if not isinstance(name, str) or name not in self.routes:
            return failure("bad_request")
        adapter, tool = self.routes[name]
        try:
            return adapter.call(tool, args)
        except Exception:
            # A presenter failure must not expose response data or stop other adapters.
            print(f"Adapter failed for {name}", file=sys.stderr)
            return failure("invalid_response")

    def handle(self, req):
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
            return dict(jsonrpc="2.0", id=None, error=dict(code=-32600, message="Invalid Request"))
        if "id" not in req:
            return None
        response = dict(jsonrpc="2.0", id=req["id"])
        method = req.get("method")
        params = req.get("params", {})
        if not isinstance(params, dict):
            response["error"] = dict(code=-32602, message="Invalid params")
        elif method == "initialize":
            version = params.get("protocolVersion")
            if version not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
                version = "2025-11-25"
            response["result"] = dict(protocolVersion=version, capabilities={"tools": {}},
                                      serverInfo={"name": "browser-mcp", "version": "3.0.0"})
        elif method == "tools/list":
            response["result"] = {"tools": list(self.tools.values())}
        elif method == "tools/call":
            response["result"] = self.call(params.get("name"), params.get("arguments", {}))
        elif method == "ping":
            response["result"] = {}
        else:
            response["error"] = dict(code=-32601, message="Method not found")
        return response


def main():
    if len(sys.argv) != 1:
        raise SystemExit("Run browser-mcp without adapter arguments")
    try:
        server = BrowserMCP(read_settings())
    except (OSError, ValueError, ImportError):
        raise SystemExit("Check state/adapters.json, account bindings, permissions and catalog") from None
    for line in sys.stdin.buffer:
        try:
            response = server.handle(json.loads(line))
        except (ValueError, RecursionError):
            response = dict(jsonrpc="2.0", id=None, error=dict(code=-32700, message="Parse error"))
        if response is not None:
            print(json.dumps(response, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
