"""Check target selection and host configuration without accessing a real service."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import ANY, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_databases as check


class Verification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(check, "ROOT", self.root))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        folder = self.root / "config/dm"
        folder.mkdir(parents=True)
        for name in ("a", "b", "off"):
            file = folder / (name + ".json")
            file.write_text(json.dumps(dict(id=name, enabled=name != "off", policy={"writable": name == "a"})))
            file.chmod(0o600)
        self.command = str(self.root / "dm-mcp/run.sh")
        self.servers = {"dm-mcp": {"type": "stdio", "command": self.command, "args": []}}
        self.status = ("Scope: User config (available in all your projects)\nStatus: ✔ Connected\n"
                       f"Command: {self.command}\nArgs:")
        self.enterContext(patch.object(check.register, "claude_servers", return_value=self.servers))
        self.cli = self.enterContext(patch.object(check.register, "claude_cli", return_value=self.status))
        self.verify = self.enterContext(patch.object(check, "verify", return_value="ok"))
        self.inventory = {"engine": "dm", "sources": [dict(id="a", writable=True), dict(id="b", writable=False)]}
        self.transport = self.enterContext(patch.object(check, "transport",
                                           return_value=nullcontext(Mock(return_value=self.inventory))))
        self.enterContext(patch.object(check.codex_client, "registrations", return_value=self.servers))
        self.client = Mock()
        self.client.call.return_value = {"content": [{"text": json.dumps(self.inventory)}]}
        self.session = self.enterContext(patch.object(check.codex_client, "session",
                                                      return_value=nullcontext(self.client)))

    def run_check(self, host, *args):
        with patch.object(sys, "argv", ["check", "--host", host, *args]):
            return check.main()

    def test_identical_policy_and_selection(self):
        for host in ("claude", "codex"):
            self.assertEqual(self.run_check(host, "--engine", "dm", "--source", "b"), 0)
            self.verify.assert_called_once_with(ANY, "dm", "b", False)
            self.verify.reset_mock()
            self.assertEqual(self.run_check(host, "--engine", "dm", "--all"), 0)
            self.assertEqual([c.args[2:] for c in self.verify.call_args_list], [("a", True), ("b", False)])
            self.verify.reset_mock()

    def test_invalid_selection_or_registration_never_connects(self):
        for host in ("claude", "codex"):
            for args in ([], ["--source", "a"], ["--engine", "dm", "--source", "off"],
                         ["--engine", "dm", "--source", "missing"], ["--source", "a", "--all"]):
                with self.assertRaises(SystemExit):
                    self.run_check(host, *args)
            with patch.dict(self.servers["dm-mcp"], args=["unexpected"]), self.assertRaises(ValueError):
                self.run_check(host, "--engine", "dm", "--all")
        self.session.assert_not_called()
        self.cli.assert_not_called()

    def test_claude_override_or_inactive_service_prevents_probe(self):
        for old, new in [("User config", "Local config"), ("✔ Connected", "Not Connected"),
                         ("run.sh", "run.sh.bak"), ("Args:", ""), ("Args:", "Args: unexpected"), ("Args:", "Args:\nArgs:")]:
            self.cli.return_value = self.status.replace(old, new)
            with self.assertRaises(RuntimeError):
                self.run_check("claude", "--engine", "dm", "--all")
        self.transport.assert_not_called()

    def test_inventory_mismatch_blocks_business_tools(self):
        for key, value in [("engine", "redis"), ("sources", []),
                           ("sources", [dict(id="a", writable=False), dict(id="b", writable=False)])]:
            with patch.dict(self.inventory, {key: value}), self.assertRaises(SystemExit):
                self.run_check("claude", "--engine", "dm", "--source", "a")
        self.verify.assert_not_called()
