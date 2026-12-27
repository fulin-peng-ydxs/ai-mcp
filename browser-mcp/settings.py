"""Private configuration shared by STDIO and the native message bridge."""
import importlib
import json
import re
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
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


def validate_policy(config, catalog):
    allowed = config.get("write_tools", [])
    writable = {item["name"] for item in catalog if item["annotations"]["readOnlyHint"] is False}
    if not isinstance(allowed, list) or any(not isinstance(t, str) or t not in writable for t in allowed):
        raise ValueError("Invalid write tool allowlist")
    return allowed


def authorize(request):
    # A local socket client cannot grant itself write access. Read fresh policy on every update.
    request.pop("writeAllowed", None)
    request.pop("writeContext", None)
    args = request.get("args")
    if not isinstance(args, dict):
        return
    try:
        name = request["adapter"]
        catalog = json.loads((ROOT / "catalog.json").read_text())[name]
        if not any(t["name"] == request["tool"] and not t["annotations"]["readOnlyHint"] for t in catalog):
            return
        config = read_settings()[name]
        request["writeAllowed"] = (config.get("enabled") is True and
            config.get("owner") == request.get("owner") and
            request["tool"] in validate_policy(config, catalog))
        if (request["writeAllowed"] and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name)
                and (ROOT / "presenters" / (name + ".py")).is_file()):
            presenter = importlib.import_module("presenters." + name)
            context = getattr(presenter, "write_context", None)
            if context:
                value = context(request["tool"], request["owner"], args)
                if value is not None:
                    request["writeContext"] = value
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError):
        request["writeAllowed"] = False
