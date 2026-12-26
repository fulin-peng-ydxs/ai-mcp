"""Exercise native host registration using a private mock Chrome home."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import install_host


class HostRegistration(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch("builtins.print"))
        install_host.install()
        self.target = next(self.home.rglob(install_host.HOST + ".json"))
        self.config = json.loads(self.target.read_text())

    def test_migrate_link_and_reinstall_without_link(self):
        link = self.home / "legacy_launcher"
        link.symlink_to(self.config["path"])
        self.target.write_text(json.dumps({**self.config, "path": str(link)}))
        install_host.install()
        self.assertEqual(json.loads(self.target.read_text()), self.config)
        link.unlink()
        before = self.target.stat().st_ino
        install_host.install()
        self.assertEqual(self.target.stat().st_ino, before)
        self.assertTrue(Path(self.config["path"]).is_file())

    def test_reject_different_executable_or_origin(self):
        for change in ({"path":str(self.home/"other")}, {"allowed_origins":[]}):
            different = json.dumps({**self.config, **change})
            self.target.write_text(different)
            with self.assertRaises(SystemExit):
                install_host.install()
            self.assertEqual(self.target.read_text(), different)
