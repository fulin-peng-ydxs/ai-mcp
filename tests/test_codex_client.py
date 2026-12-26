"""Offline checks for both Codex verification entry points."""
import unittest
from unittest.mock import Mock

from shared.codex_client import Client, command_for


class CodexClient(unittest.TestCase):
    def test_omit_unrelated_tools(self):
        servers = {"test": {"command": "/run"}, "other-app": {"url": "https://example.org"}}
        command = command_for(servers, {"test": "/run"})
        self.assertEqual(command[3:], ["-c", "mcp_servers.other-app.enabled=false"])
        with self.assertRaises(SystemExit):
            command_for({**servers, "unsafe.name": {}}, {"test": "/run"})
        with self.assertRaises(ValueError):
            command_for(servers, {})

    def test_require_enabled_stdio_launcher(self):
        for entry in ({}, {"command": "/other"}, {"command": "/run", "enabled": False},
                      {"command": "/run", "url": "https://example.org"}):
            with self.assertRaises(SystemExit):
                command_for({"test": entry}, {"test": "/run"})

    def test_reject_out_of_scope_before_rpc(self):
        client = Client(None, {"test"})
        client._rpc = Mock()
        with self.assertRaises(ValueError):
            client.call("other", "health_check")
        with self.assertRaises(ValueError):
            client.check_server("other", set())
        client._rpc.assert_not_called()
