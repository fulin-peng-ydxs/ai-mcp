"""Register only this extension with Google Chrome for the current macOS user."""
import base64
import hashlib
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOST = "local.yuque.reader"


def install():
    key = json.loads((ROOT / "extension/manifest.json").read_text())["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    extension_id = "".join(chr(97 + int(c, 16)) for c in digest)
    path = Path.home() / "Library/Application Support/Google/Chrome/NativeMessagingHosts"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = path / (HOST + ".json")
    config = dict(name=HOST, description="Local browser read-only bridge", type="stdio",
                  path=str(ROOT / "native.py"),
                  allowed_origins=["chrome-extension://" + extension_id + "/"])
    if target.is_symlink():
        raise SystemExit("注册文件是符号链接，未覆盖")
    if target.exists():
        original = target.read_bytes()
        existing = json.loads(original)
        # A symlink to our own executable is safe to migrate while it still exists.
        if (not isinstance(existing, dict) or not isinstance(existing.get("path"), str)
                or not Path(existing["path"]).is_absolute()
                or Path(existing["path"]).resolve() != ROOT / "native.py"
                or {**existing, "path": config["path"], "description": config["description"]} != config):
            raise SystemExit("已有不同的同名注册，未覆盖")
        if existing != config:
            with tempfile.NamedTemporaryFile(dir=path, mode="w", delete=False) as output:
                pending = Path(output.name)
                json.dump(config, output, indent=2)
            try:
                if target.is_symlink() or target.read_bytes() != original:
                    raise SystemExit("注册文件已变更，未覆盖")
                os.replace(pending, target)
            finally:
                pending.unlink(missing_ok=True)
    else:
        with target.open("x") as output:
            json.dump(config, output, indent=2)
    print("Native host registered for", extension_id)


if __name__ == "__main__":
    install()
