import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, ".codex-mcp/websocket")
from endpoint import config, DEFAULT_ENV, queue_file
from register import register


class EnvironmentTest(unittest.TestCase):
    def test_defaults(self):
        connection, listener = config({})
        self.assertEqual(config({}), config(DEFAULT_ENV))
        self.assertNotIn("WS_AGENT_ID", DEFAULT_ENV)
        self.assertEqual(config({"WS_AGENT_ID":""}), config({}))
        for value in ("custom-1", "7e1ae3b4-fb34-42dd-8356-41df5e2e7453"):
            with self.assertRaisesRegex(ValueError, "WS_AGENT_ID"):
                config({"WS_AGENT_ID":value})
        self.assertEqual(connection, dict(url="ws://127.0.0.1:1897/ws", headers={}, loopback_only=False,
                                         open_seconds=8, ping_seconds=20, retry_max_seconds=30,
                                         result_retry_seconds=30, token_env=""))
        self.assertEqual(listener,dict(wait_seconds=86400,on_timeout="renew",max_pending=500,max_concurrency=3,retention_days=7,
                                       heartbeat_seconds=60,heartbeat_timeout_seconds=240,
                                       report_enabled=True,report_projects=None,report_seconds=300,codex_bin="",
                                       recovery_timeout_seconds=600,auto_release_unknown=False))

    def test_override(self):
        c,s = config(dict(WS_URL="ws://127.0.0.1:1999",WS_LOOPBACK_ONLY="true",
                          WS_HEADERS='{"Tenant-Id":"example"}',WS_OPEN_SECONDS="1",WS_PING_SECONDS="2",
                          WS_RETRY_SECONDS="3",WS_RESULT_RETRY_SECONDS="4",WS_WAIT_SECONDS="5",
                          WS_ON_TIMEOUT="exit",WS_REPORT_ENABLED="false",WS_MAX_PENDING="6",WS_RETENTION_DAYS="7",
                          WS_MAX_CONCURRENCY="2",WS_TOKEN_ENV="TEST_TOKEN",
                          WS_RECOVERY_TIMEOUT_SECONDS="42",WS_AUTO_RELEASE_UNKNOWN="true",
                          WS_HEARTBEAT_SECONDS="10",WS_HEARTBEAT_TIMEOUT_SECONDS="30"))
        self.assertEqual(c, dict(url="ws://127.0.0.1:1999",loopback_only=True,headers={"Tenant-Id":"example"},
                                 open_seconds=1,ping_seconds=2,retry_max_seconds=3,result_retry_seconds=4,
                                 token_env="TEST_TOKEN"))
        self.assertEqual(s,dict(wait_seconds=5,on_timeout="exit",max_pending=6,max_concurrency=2,retention_days=7,
                                 heartbeat_seconds=10,heartbeat_timeout_seconds=30,
                                 report_enabled=False,report_projects=None,report_seconds=300,codex_bin="",
                                 recovery_timeout_seconds=42,auto_release_unknown=True))

    def test_invalid(self):
        for key,value in [("WS_HEADERS","{"),("WS_HEADERS","[]"),("WS_HEADERS",'{"A":"1","A":"2"}'),
                          ("WS_LOOPBACK_ONLY","nope"),("WS_ON_TIMEOUT","invalid"),("WS_WAIT_SECONDS","86401"),
                          ("WS_OPEN_SECONDS","-1"),("WS_MAX_PENDING","1.1"),("WS_RETENTION_DAYS","0"),
                          ("WS_RETRY_SECONDS","601"),("WS_URL",""),("WS_MAX_CONCURRENCY","0"),
                          ("WS_MAX_CONCURRENCY","65"),("WS_MAX_CONCURRENCY","2.5"),
                          ("WS_HEARTBEAT_SECONDS","0"),("WS_HEARTBEAT_TIMEOUT_SECONDS","179"),
                          ("WS_REPORT_ENABLED","no"),("WS_AUTO_RELEASE_UNKNOWN","yes"),("WS_RECOVERY_TIMEOUT_SECONDS","0")]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                config({key:value})

    def test_rename_preserves_config_and_rejects_conflicts(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            path = home / "config.toml"
            command = Path(__file__).resolve().parent / ".codex-mcp/websocket/run.sh"
            original = (f'[mcp_servers.codex-ws]\ncommand = "{command}"\n'
                        'tool_timeout_sec = 88000\n[mcp_servers.codex-ws.env]\n'
                        'WS_MAX_CONCURRENCY = "7"\nWS_URL = "wss://example.org/codex-ws"\n'
                        '[mcp_servers.other]\ncommand = "other"\n')
            conflict = original + '[mcp_servers.agent-ws]\ncommand = "unrelated"\n'
            path.write_text(conflict)
            with self.assertRaises(SystemExit):
                register(home)
            self.assertEqual(path.read_text(), conflict)
            path.write_text(original)
            register(home)
            register(home)
            self.assertEqual(path.read_text(), original.replace("mcp_servers.codex-ws", "mcp_servers.agent-ws"))

    def test_directory_migration(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            path = home / "config.toml"
            old = home / "codex-ws/.codex-mcp/websocket/run.sh"
            new = home / "agent-ws/.codex-mcp/websocket/run.sh"
            with patch("register.ROOT", home / "agent-ws"):
                for name in ("agent-ws", "codex-ws"):
                    original = (f'[mcp_servers.{name}]\ncommand = "{old}" # launcher\n'
                                f'tool_timeout_sec = 88888\n[mcp_servers.{name}.env]\n'
                                f'WS_URL = "wss://example.org/codex-ws"\n'
                                f'[mcp_servers.other]\ncommand = "{old}"\n')
                    path.write_text(original)
                    register(home)
                    register(home)
                    expected = original.replace(f"mcp_servers.{name}", "mcp_servers.agent-ws")
                    self.assertEqual(path.read_text(), expected.replace(str(old), str(new), 1))
                old.parent.mkdir(parents=True)
                old.touch()
                path.write_text(original)
                with self.assertRaises(SystemExit):
                    register(home)
                self.assertEqual(path.read_text(), original)

    def test_register_preserves_edits_and_status_uses_host_url(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            path = home / "config.toml"
            path.write_text('model = "example"\n')
            register(home)
            data = tomllib.loads(path.read_text())
            self.assertEqual(data["mcp_servers"]["agent-ws"]["env"],DEFAULT_ENV)
            url = "wss://example.com/test"
            changed = path.read_text().replace(DEFAULT_ENV["WS_URL"],url)
            path.write_text(changed)
            register(home)
            self.assertEqual(path.read_text(),changed)
            result = subprocess.check_output([sys.executable,"-B","control.py","status"],
                                             env={**os.environ,"CODEX_HOME":d},text=True)
            self.assertIn(queue_file(home,url).name,result)
            self.assertNotIn(url,result)
