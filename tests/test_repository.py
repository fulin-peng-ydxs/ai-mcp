"""Offline repository checks. Never inspect the contents of private profiles or secrets."""
from pathlib import Path
import os
import re
import subprocess
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


def git(*args, paths=None):
    data = b"".join(os.fsencode(p) + b"\0" for p in paths) if paths else None
    output = subprocess.check_output(["git", *args], cwd=ROOT, input=data)
    return {os.fsdecode(p) for p in output.split(b"\0") if p}


def links(doc):
    """Read inline links in prose, skipping code examples."""
    fenced = False
    for number, line in enumerate(doc.read_text().splitlines(), 1):
        if line.strip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced:
            for target in re.findall(r"\]\(([^)]+)\)", line):
                u = urlsplit(target)
                if not u.scheme and not u.netloc:
                    dest = doc.parent / unquote(u.path) if u.path else doc
                    yield number, dest, unquote(u.fragment)


class Repository(unittest.TestCase):
    def test_navigation(self):
        names = git("ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.md")
        docs = {ROOT / n for n in names if (ROOT / n).is_file()}
        todo = [doc for doc in docs if doc.parent.parent == ROOT and doc.name == "README.md"]
        self.assertTrue(todo, "No module documentation found")
        seen = set()
        incoming = {}
        while todo:
            doc = todo.pop()
            if doc in seen:
                continue
            seen.add(doc)
            self.assertIn(doc, docs)
            for line, path, anchor in links(doc):
                loc = f"{doc.relative_to(ROOT)}:{line} -> {path}#{anchor}"
                dest = path.resolve()
                self.assertTrue(dest.is_relative_to(ROOT) and dest.exists(), loc)
                current = ROOT
                for part in Path(os.path.abspath(path)).relative_to(ROOT).parts:
                    self.assertIn(part, os.listdir(current), loc)
                    current /= part
                if dest.suffix == ".md":
                    todo.append(dest)
                    if dest != doc:
                        incoming.setdefault(dest, set()).add(doc)
                    if anchor:
                        headings = re.findall(r"^#+\s+(.+)$", dest.read_text(), re.M)
                        slugs = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
                        self.assertIn(anchor, slugs, loc)
        # A new adapter or service needs a guide linked from its own catalog.
        browser = ROOT / "browser-mcp"
        database = ROOT / "database-mcp"
        adapters = browser / "agent-works/adapters"
        catalogs = {
            adapters / "catalog.md": [adapters / (p.stem + ".md")
                                      for p in (browser / "extension/adapters").glob("*.mjs")],
            database / "agent-works/database/catalog.md": [p.parent / "README.md"
                                                           for p in database.glob("*-mcp/run.sh")],
        }
        for catalog, guides in catalogs.items():
            for guide in guides:
                self.assertEqual(incoming.get(guide, set()), {catalog}, guide.relative_to(ROOT))

        for doc in docs:
            parts = doc.relative_to(ROOT).parts
            if doc.name in {"AGENTS.md", "CLAUDE.md", "LICENSE.md"}:
                continue
            if doc.name != "README.md":
                self.assertIn("agent-works", parts, doc)
            if "development-process" not in parts:
                self.assertIn(doc, seen, doc)
            for ref in re.findall(r"~/ai-mcp/([\w./-]+)", doc.read_text()):
                target = (ROOT / ref).resolve()
                self.assertTrue(target.is_relative_to(ROOT) and target.exists(), (doc, ref))

    def test_local_files_are_ignored(self):
        private = ["database-mcp/config", "database-mcp/secrets", "database-mcp/state",
                   "browser-mcp/state", "agent-ws/state"]
        # Use repository rules only. Personal Git excludes vary across machines.
        tracked = git("ls-files", "-z", "--cached", "--ignored",
                      "--exclude-per-directory=.gitignore", "--exclude=*.env")
        self.assertFalse(tracked, "Git tracks files covered by private or generated file rules")
        examples = {f"{folder}/sample/entry.json" for folder in private}
        examples.update(f"database-mcp/{kind}-mcp/.mcp.json" for kind in ("dm", "redis", "taos"))
        examples.update({".env", ".env.local", "config.toml", "sample.key", "sample.pem",
                         "agent-ws/.mcp.json", "browser-mcp/.mcp.json",
                         "database-mcp/mcp-core/target/classes/X.class"})
        self.assertEqual(git("check-ignore", "-z", "--stdin", paths=examples), examples)
