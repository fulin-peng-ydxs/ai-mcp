"""Exercise only private, temporary host configurations."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import register_codex as codex


class Registration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, CODEX_HOME=tmp.name))
        self.path = self.home / "config.toml"
        self.launcher = str(ROOT / "dm-mcp/run.sh")

    def test_preview_never_launches_or_writes(self):
        with patch("subprocess.Popen", side_effect=AssertionError):
            self.assertEqual(codex.register("dm"), "would add")
            with self.assertRaises(ValueError):
                codex.register("browser", True)
        self.assertFalse(list(self.home.iterdir()))

    def test_preserve_scope_and_unrelated_tables(self):
        original = ('# user settings\n[mcp_servers.dm-mcp]\ncommand=' + json.dumps(self.launcher)
                    + '\nargs=["--project","app","--read-only"]\nenabled=false\n'
                      'tool_timeout_sec=61\n[mcp_servers.other]\nurl="http://localhost"\n'
                      '[mcp_servers.dm-mcp.env]\nMODE="safe"\n')
        self.path.write_text(original)
        self.assertEqual(codex.register("dm", True), "unchanged")
        self.assertEqual(self.path.read_text(), original)
        self.assertEqual(codex.register("redis", True), "added")
        self.assertTrue(self.path.read_text().startswith(original))
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    def test_conflicts_do_not_mutate(self):
        for key, fields in [('dm-mcp', 'command="/other"'), ('dm-mcp', 'url="http://localhost"'),
                            ('dm_mcp', 'command=' + json.dumps(self.launcher))]:
            before = f"[mcp_servers.{key}]\n{fields}\n"
            self.path.write_text(before)
            with self.assertRaises(ValueError):
                codex.register("dm", True)
            self.assertEqual(self.path.read_text(), before)

    def test_failed_replace_and_stale_snapshot(self):
        self.path.write_bytes(b"# changed")
        with self.assertRaises(ValueError):
            codex.replace(self.path, b"# before", b"# next")
        with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
            codex.register("dm", True)
        self.assertEqual(self.path.read_bytes(), b"# changed")
        self.assertEqual({p.name for p in self.home.iterdir()}, {"config.toml", ".database-mcp.lock"})

    def test_parallel_writers(self):
        children = [subprocess.Popen([sys.executable, "-B", codex.__file__, kind, "--register"],
                                     stdout=subprocess.DEVNULL)
                    for kind in ("dm", "taos", "redis", "dm")]
        self.assertEqual([child.wait(10) for child in children], [0] * len(children))
        servers = tomllib.loads(self.path.read_text())["mcp_servers"]
        self.assertEqual(servers, {kind+"-mcp": {"command": str(ROOT / (kind+"-mcp") / "run.sh")}
                                   for kind in ("dm", "taos", "redis")})
