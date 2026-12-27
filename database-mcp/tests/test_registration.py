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
import register as host


class Registration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, CODEX_HOME=tmp.name, CLAUDE_CONFIG_DIR=tmp.name))
        self.path = self.home / "config.toml"
        self.launcher = str(ROOT / "dm-mcp/run.sh")

    def test_preview_never_launches_or_writes(self):
        with patch("subprocess.Popen", side_effect=AssertionError):
            self.assertEqual(host.register("codex", "dm"), "would add")
            with self.assertRaises(ValueError):
                host.register("codex", "browser", True)
        self.assertFalse(list(self.home.iterdir()))

    def test_preserve_settings_and_unrelated_tables(self):
        original = ('# user settings\n[mcp_servers.dm-mcp]\ncommand=' + json.dumps(self.launcher)
                    + '\nargs=[]\nenabled=false\n'
                      'tool_timeout_sec=61\n[mcp_servers.other]\nurl="http://localhost"\n'
                      '[mcp_servers.dm-mcp.env]\nMODE="safe"\n')
        self.path.write_text(original)
        self.assertEqual(host.register("codex", "dm", True), "unchanged")
        self.assertEqual(self.path.read_text(), original)
        self.assertEqual(host.register("codex", "redis", True), "added")
        self.assertTrue(self.path.read_text().startswith(original))
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    def test_conflicts_do_not_mutate(self):
        for key, fields in [('dm-mcp', 'command=' + json.dumps(self.launcher) + '\nargs=["unexpected"]'),
                            ('dm-mcp', 'command="/other"'), ('dm-mcp', 'url="http://localhost"'),
                            ('dm_mcp', 'command=' + json.dumps(self.launcher))]:
            before = f"[mcp_servers.{key}]\n{fields}\n"
            self.path.write_text(before)
            with self.assertRaises(ValueError):
                host.register("codex", "dm", True)
            self.assertEqual(self.path.read_text(), before)

    def test_failed_replace_and_stale_snapshot(self):
        self.path.write_bytes(b"# changed")
        with self.assertRaises(ValueError):
            host.replace(self.path, b"# before", b"# next")
        with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
            host.register("codex", "dm", True)
        self.assertEqual(self.path.read_bytes(), b"# changed")
        self.assertEqual({p.name for p in self.home.iterdir()}, {"config.toml", ".database-mcp.lock"})

    def test_parallel_writers(self):
        children = [subprocess.Popen([sys.executable, "-B", host.__file__, "--host", "codex", kind, "--register"],
                                     stdout=subprocess.DEVNULL)
                    for kind in ("dm", "taos", "redis", "dm")]
        self.assertEqual([child.wait(10) for child in children], [0] * len(children))
        servers = tomllib.loads(self.path.read_text())["mcp_servers"]
        self.assertEqual(servers, {kind+"-mcp": {"command": str(ROOT / (kind+"-mcp") / "run.sh")}
                                   for kind in ("dm", "taos", "redis")})

    def test_claude_global_preview_add_and_reuse(self):
        file = self.home / ".claude.json"
        original = {"projects": {"/other": {"mcpServers": {"dm-mcp": {"command": "/other"}}}}}
        file.write_text(json.dumps(original))

        def add(directory, *args):
            self.assertEqual(directory, ROOT)
            self.assertEqual(args[:-1], ("add-json", "--scope", "user", "dm-mcp"))
            cfg = json.loads(args[-1])
            self.assertEqual(cfg, {"type": "stdio", "command": self.launcher})
            file.write_text(json.dumps(dict(original, mcpServers={"dm-mcp": dict(cfg, args=[])})))

        with patch.object(host, "claude_cli", side_effect=add) as cli:
            self.assertEqual(host.register("claude", "dm"), "would add")
            cli.assert_not_called()
            self.assertEqual(host.register("claude", "dm", True), "added")
            self.assertEqual(host.register("claude", "dm", True), "unchanged")
            cli.assert_called_once()

    def test_claude_rejects_conflicts_before_cli(self):
        file = self.home / ".claude.json"
        for name, cfg in [("dm-mcp", {"command": "/other"}), ("alias", {"command": self.launcher}),
                          ("dm-mcp", {"command": self.launcher, "args": ["unexpected"]})]:
            file.write_text(json.dumps({"mcpServers": {name: cfg}}))
            with patch.object(host, "claude_cli") as cli, self.assertRaises(ValueError):
                host.register("claude", "dm", True)
            cli.assert_not_called()
