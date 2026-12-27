from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import adapter
from presenters import yuque


class BlockInputs(unittest.TestCase):
    def setUp(self):
        self.client = adapter.Adapter("yuque", "me")
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name) / "images"
        self.folder.mkdir()
        override = patch.object(yuque, "IMAGES", self.folder)
        override.start()
        self.addCleanup(override.stop)

    def test_unsafe_files_are_not_read(self):
        other = self.folder.parent / "outside.png"
        other.write_bytes(b"not an image")
        (self.folder / "link.png").symlink_to(other)
        os.link(other, self.folder / "hard.png")
        os.mkfifo(self.folder / "pipe.png")
        for name in ("../outside.png", str(other), "link.png", "hard.png", "pipe.png", ".hidden.png", "x.svg"):
            args = dict(book_id=7, title="demo", blocks=[dict(type="image", file=name)])
            with patch.object(adapter, "browser") as transport:
                result = self.client.call("create_doc", args)
                self.assertEqual(json.loads(result["content"][0]["text"])["error"], "invalid_image")
                transport.assert_not_called()

    def test_sizing_and_binding(self):
        path = self.folder / "a.jpg"
        path.write_bytes(b"first")
        args = dict(blocks=[dict(type="image", file="a.jpg")])
        before = yuque.prepare("update_doc", args)
        path.write_bytes(b"second")
        after = yuque.prepare("update_doc", args)
        self.assertNotEqual(before, after)
        self.assertNotIn("data", args["blocks"][0])
        self.assertNotIn("file", before["blocks"][0])
        path.write_bytes(b"a" * (yuque.IMAGE_LIMIT + 1))
        with self.assertRaisesRegex(ValueError, "too_large"):
            yuque.prepare("create_doc", args)

    def test_unknown_nested_arguments_are_denied(self):
        for block in [dict(type="image", file="a.png", data="abc"),
                      dict(type="image", url="https://example.org/"),
                      dict(type="heading", text="title", level=True),
                      dict(type="table", rows=[[5]]),
                      dict(type="code", language="js", code="hi", html="extra")]:
            args = dict(book_id=7, title="demo", blocks=[block])
            with patch.object(adapter, "browser") as transport:
                self.assertTrue(self.client.call("create_doc", args)["isError"])
                transport.assert_not_called()
