"""Reload the installed unpacked extension over the private native bridge."""
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import browser


def reload_extension():
    version = json.loads((ROOT / "extension/manifest.json").read_text())["version"]
    before = browser({"maintenance": "reload"})
    if not before.get("instance"):
        raise SystemExit("The running extension does not support native reload")
    for _ in range(90):
        time.sleep(0.4)
        try:
            after = browser({"maintenance": "status"})
        except (OSError, EOFError):
            continue
        if after.get("instance") and after["instance"] != before["instance"] and after.get("version") == version:
            print(f"Reloaded browser-mcp {version}")
            return
    raise SystemExit("Extension restart not confirmed")


if __name__ == "__main__":
    reload_extension()
