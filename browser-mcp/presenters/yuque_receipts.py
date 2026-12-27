"""Match incomplete recycle metadata against a verified local deletion, without saving document content."""
import hashlib
import json
import os
from pathlib import Path
import time
import tempfile

ROOT = Path(__file__).resolve().parents[1] / "state/receipts"


def digest(values):
    raw = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).digest()


def identity(owner, ref):
    return [owner, ref["book_id"], ref["doc_id"], ref["slug"]]


def record_private_identity(owner, ref):
    if ref.get("public") != 0 or not ref.get("title"):
        raise ValueError("Missing private document identity")
    fields = identity(owner, ref)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise ValueError("Unsafe receipt directory")
    path = ROOT / digest(fields).hex()
    proof = digest(fields + [ref["title"], 0])
    with tempfile.NamedTemporaryFile(dir=ROOT, delete=False) as out:
        out.write(proof)
    os.replace(out.name, path)


def proof(owner, ref):
    path = ROOT / digest(identity(owner, ref)).hex()
    if not path.is_file() or ROOT.is_symlink() or path.is_symlink():
        return None
    info = path.stat()
    if (info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size != 32
            or time.time() - info.st_mtime > 30 * 86400):
        return None
    return ".".join(map(str, path.read_bytes()))


def forget(owner, ref):
    if not ROOT.is_symlink():
        (ROOT / digest(identity(owner, ref)).hex()).unlink(missing_ok=True)
