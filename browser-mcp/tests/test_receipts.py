import tempfile
import unittest
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import adapter
import settings
from presenters import yuque_receipts as receipts


class ReceiptChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "receipts"
        self.enterContext(patch.object(receipts, "ROOT", self.root))
        self.ref = dict(book_id=7, doc_id=8, slug="note")
        self.data = dict(**self.ref, title="private", public=0, verified=True)
        self.client = adapter.Adapter("yuque", "me")
        self.args = dict(**self.ref, dry_run=False, preview_id="0"*36)

    def test_verified_only_and_restore_clears(self):
        reply = dict(owner="me", adapter="yuque", data=self.data)
        with patch.object(adapter, "browser", return_value=reply):
            self.client.call("delete_doc", self.ref)
            self.assertFalse(self.root.exists())
            self.data["verified"] = False
            self.client.call("delete_doc", self.args)
            self.assertFalse(self.root.exists())
            self.data["verified"] = True
            self.assertFalse(self.client.call("delete_doc", self.args)["isError"])
            path, = self.root.iterdir()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.stat().st_size, 32)
            self.assertTrue(receipts.proof("me", self.ref))
            self.assertIsNone(receipts.proof("other", self.ref))
            self.assertIsNone(receipts.proof("me", dict(self.ref, doc_id=9)))
            with patch.object(receipts.time, "time", return_value=path.stat().st_mtime+31*86400):
                self.assertIsNone(receipts.proof("me", self.ref))
            self.assertFalse(self.client.call("restore_doc", self.args)["isError"])
            self.assertFalse(path.exists())

    def test_socket_context_cannot_override_local_state(self):
        config = dict(enabled=True, owner="me", write_tools=["restore_doc"])
        with patch.object(settings, "read_settings", return_value={"yuque":config}):
            request = dict(adapter="yuque", owner="me", tool="restore_doc", args=self.ref, writeContext="forged")
            settings.authorize(request)
            self.assertNotIn("writeContext", request)
            receipts.record_private_identity("me", self.data)
            settings.authorize(request)
            self.assertEqual(request["writeContext"], receipts.proof("me", self.ref))
            config["write_tools"] = []
            settings.authorize(request)
            self.assertNotIn("writeContext", request)
            self.assertFalse(request["writeAllowed"])
