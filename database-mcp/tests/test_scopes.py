"""No host changes or network calls. Verify the scope before invoking any business tool."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import register_claude as claude
import verify_databases as check


class SourceScope(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for module in (claude, check):
            self.enterContext(patch.object(module, "ROOT", self.root))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        for name in ["a", "b", "off", "unbound"]:
            self.write("dm/" + name, dict(id=name, enabled=name != "off", policy={"writable": True}))
        self.write("projects/app", dict(root=tmp.name, sources={"dm": ["a", "b", "off"]}))
        self.entry = dict(type="stdio", command=str(self.root / "dm-mcp/run.sh"),
                          args=["--project", "app", "--read-only"])
        self.enterContext(patch.object(claude, "entry", return_value=self.entry))
        self.status = ("Scope: Local config (private to you in this project)\nStatus: ✔ Connected\n"
                       f"Command: {self.entry['command']}\nArgs: --project app --read-only")
        self.cli = self.enterContext(patch.object(claude, "cli", return_value=self.status))
        self.verify = self.enterContext(patch.object(claude, "verify"))
        self.listing = Mock(return_value={"sources": [dict(id=x, writable=False) for x in ("a", "b")]})
        self.enterContext(patch.object(claude, "transport", side_effect=lambda *a: contextlib.nullcontext(self.listing)))

    def write(self, name, data):
        p = self.root / "config" / (name + ".json")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))
        p.chmod(0o600)

    def test_cli_shadowing_or_inactive_service_prevents_probe(self):
        for old, new in [("Local config", "User config"), ("✔ Connected", "Not Connected"),
                         ("--read-only", ""), ("--project app", "--project other"),
                         ("run.sh", "run.sh.bak"), ("Args:", "Args: --project other\nArgs:")]:
            self.cli.return_value = self.status.replace(old, new)
            with self.assertRaises(RuntimeError):
                claude.setup("app", "dm", False, False, True, source="a")
        self.listing.assert_not_called()
        self.verify.assert_not_called()

    def test_register_only_does_not_connect_or_replace_conflict(self):
        with patch.object(claude, "entry", side_effect=[None, self.entry]):
            claude.setup("app", "dm", True, False, False)
        self.cli.assert_called_once_with(self.root, "add-json", "--scope", "local", "dm-mcp",
                                         json.dumps(self.entry))
        with patch.object(claude, "entry", return_value={}), self.assertRaises(RuntimeError):
            claude.setup("app", "dm", True, False, False)
        self.cli.assert_called_once()
        self.listing.assert_not_called()

    def test_only_requested_source(self):
        claude.setup("app", "dm", False, False, True, source="b")
        self.verify.assert_called_once_with(self.listing, "dm", "b")

    def test_all_skips_disabled(self):
        claude.setup("app", "dm", False, False, True, all_sources=True)
        self.assertEqual([c.args[-1] for c in self.verify.call_args_list], ["a", "b"])

    def test_no_implicit_all_or_out_of_scope(self):
        for source in (None, "off", "unbound", "", "unknown"):
            with self.assertRaises(SystemExit):
                claude.setup("app", "dm", True, False, True, source)
        self.cli.assert_not_called()
        self.verify.assert_not_called()

    def test_wrong_visibility_or_write_flag_prevents_access(self):
        for names, writable in [(("a",), False), (("a", "b", "off"), False), (("a", "b"), True)]:
            self.listing.return_value = {"sources": [dict(id=n, writable=writable) for n in names]}
            with self.assertRaises(SystemExit):
                claude.setup("app", "dm", False, False, True, "a")
        self.verify.assert_not_called()

    def test_codex_scope_and_single_call(self):
        (self.root / "config.toml").write_text('[mcp_servers.dm-mcp]\nargs=["--project","app","--read-only"]\n')
        client = Mock()
        client.call.return_value = {"content": [{"text": json.dumps(self.listing.return_value)}]}
        with patch.dict(os.environ, CODEX_HOME=str(self.root)), patch.object(check, "verify") as verify, \
                patch.object(check.codex_client, "session", return_value=contextlib.nullcontext(client)) as host:
            for args in ([], ["--source", "a"], ["--engine", "dm", "--source", "off"],
                         ["--engine", "dm", "--source", "a", "--all"]):
                with patch.object(sys, "argv", ["check", *args]), self.assertRaises(SystemExit):
                    check.main()
            host.assert_not_called()
            with patch.object(sys, "argv", ["check", "--engine", "dm", "--source", "a"]):
                self.assertEqual(check.main(), 0)
            verify.assert_called_once_with(unittest.mock.ANY, "dm", "a")
