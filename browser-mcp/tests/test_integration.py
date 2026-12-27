"""Unified MCP with two adapters, a single native host, real worker code and synthetic HTTPS responses."""
import base64
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


def line(proc):
    if not select.select([proc.stdout], [], [], 6)[0]:
        raise TimeoutError("No reply from test process")
    return proc.stdout.readline()


def finish(proc):
    proc.stdin.close()
    try:
        proc.wait(4)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    finally:
        proc.stdout.close()


def rpc(proc, method, **params):
    req = dict(id=1, jsonrpc="2.0", method=method, params=params)
    proc.stdin.write(json.dumps(req) + "\n")
    proc.stdin.flush()
    return json.loads(line(proc))["result"]


def call(proc, name, **args):
    answer = rpc(proc,"tools/call",name=name,arguments=args)
    data = json.loads(answer["content"][0]["text"])
    if answer["isError"]:
        return data["error"]
    return data


class MultiSystem(unittest.TestCase):
    def start(self, args, **env):
        proc = subprocess.Popen(args, cwd=self.root, env={**os.environ, **env},
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(finish,proc)
        return proc

    def setUp(self):
        # macOS AF_UNIX paths are short. Isolate the bridge away from the live profile.
        base = Path("/private/tmp" if Path("/private/tmp").exists() else "/tmp") / "ai-agent/ai-mcp"
        base.mkdir(parents=True,exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix="browser-",dir=base)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ["build.mjs","manifest.base.json","run.sh","native.py","settings.py","server.py","adapter.py"]:
            shutil.copy2(ROOT/name,self.root/name)
        shutil.copytree(ROOT/"extension",self.root/"extension")
        shutil.copytree(ROOT/"presenters", self.root/"presenters", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT/"examples/tickets.mjs",self.root/"extension/adapters/tickets.mjs")
        (self.root/"package.json").write_text('{"type":"module"}')
        subprocess.run(["node","build.mjs"],cwd=self.root,check=True,timeout=8,stdout=subprocess.PIPE)
        self.peer = self.start(["node",ROOT/"tests/peer.mjs"])
        self.host_pid = int(line(self.peer))
        self.sock = self.root/"state/reader.sock"
        deadline = time.monotonic() + 10
        while not self.sock.is_socket():
            if self.peer.poll() is not None or time.monotonic() >= deadline:
                self.fail("Native host did not open its socket")
            time.sleep(.03)

    def launch(self, tickets):
        config = self.root / "state/adapters.json"
        config.write_text(json.dumps({"yuque": dict(enabled=True, owner="reader"),
                                      "tickets": tickets}))
        config.chmod(0o600)
        proc = self.start(["./run.sh"])
        init = rpc(proc, "initialize", protocolVersion="2025-11-25")
        self.assertEqual(init["serverInfo"]["name"], "browser-mcp")
        proc.stdin.write(json.dumps({"jsonrpc":"2.0", "method":"notifications/initialized"})+"\n")
        proc.stdin.flush()
        return proc

    def test_two_adapters_one_process(self):
        manifest = json.loads((self.root/"extension/manifest.json").read_text())
        upload, = manifest["content_scripts"]
        self.assertEqual(upload["matches"], ["https://www.yuque.com/*/*/*"])
        self.assertEqual(upload["include_globs"], ["https://www.yuque.com/*/*/*?__browser_mcp_upload=*"])
        self.assertEqual(upload["js"], ["yuque-upload.js"])
        self.assertFalse(upload["all_frames"])
        self.assertEqual(set(manifest["permissions"]), {"cookies", "nativeMessaging", "alarms", "tabGroups"})
        self.assertEqual(set(manifest["host_permissions"]),
                         {"https://tickets.example.invalid/*","https://www.yuque.com/*"})
        proc = self.launch(dict(enabled=True, owner="tester"))
        tools = rpc(proc, "tools/list")["tools"]
        self.assertEqual(len(tools), 16)
        self.assertEqual({t["name"] for t in tools if t["name"].startswith("tickets_")},
                         {"tickets_health_check", "tickets_get_ticket"})
        self.assertEqual(call(proc,"yuque_health_check"),{"logged_in":True})
        self.assertEqual(call(proc,"tickets_health_check"),{"logged_in":True})
        self.assertEqual(call(proc,"health_check"),"bad_request")
        self.assertEqual(call(proc,"yuque_get_ticket",id=7),"bad_request")
        self.assertEqual(call(proc,"tickets_list_books"),"bad_request")
        self.assertEqual(call(proc,"tickets_get_ticket",id=8),"out_of_scope")
        self.assertEqual(call(proc,"tickets_get_ticket",id=7,adapter="yuque"),"bad_request")
        self.assertEqual(call(proc,"tickets_get_ticket",id=7),{"id":7,"title":"test","status":"open"})
        self.assertEqual(call(proc,"yuque_list_books")["books"][0]["id"],7)
        proc.stdin.close()
        self.assertEqual(proc.wait(3),0)
        os.kill(self.host_pid,0)

    def test_stale_shelf_count_before_paging(self):
        proc = self.launch(dict(enabled=False))
        first = call(proc, "yuque_list_docs", book_id=7, limit=1)
        last = call(proc, "yuque_list_docs", book_id=7, limit=1, offset=first["next_offset"])
        self.assertEqual([page["docs"][0]["id"] for page in (first, last)], [9, 10])
        for page in (first, last):
            self.assertEqual((page["total"], page["available"], page["total_source"]), (2, 2, "docs"))
            self.assertEqual((page["reported_total"], page["reported_source"]), (1, "book"))
            self.assertFalse(page["complete"])
        self.assertIsNone(last["next_offset"])

    def test_update(self):
        proc = self.launch(dict(enabled=False))
        args = dict(book_id=7, doc_id=9, slug="note", old_text="before", text="更新后的文字")
        preview = call(proc, "yuque_update_doc", **args)
        self.assertTrue(preview["dry_run"])
        self.assertFalse(preview["write_enabled"])
        self.assertEqual(call(proc, "yuque_update_doc", **args, dry_run=False,
                              preview_id=preview["preview_id"]), "write_disabled")
        config = self.root / "state/adapters.json"
        config.write_text(json.dumps({"yuque":dict(enabled=True, owner="reader", write_tools=["update_doc"])}))
        preview = call(proc, "yuque_update_doc", **args)
        self.assertTrue(preview["write_enabled"])
        submit = dict(args, dry_run=False, preview_id=preview["preview_id"])
        self.assertEqual(call(proc, "yuque_update_doc", **{**submit,"text":"changed"}), "preview_expired")
        saved = call(proc, "yuque_update_doc", **submit)
        self.assertTrue(saved["verified"])
        self.assertEqual(saved["content_updated_at"], "v2")
        self.assertEqual(call(proc, "yuque_update_doc", **submit), "preview_expired")
        current = call(proc, "yuque_get_doc", book_id=7, doc_id=9, slug="note")
        self.assertEqual(current["text"], "更新后的文字")
        self.assertNotIn("content", current)

    def test_markdown_roundtrip(self):
        proc = self.launch(dict(enabled=False))
        config = self.root / "state/adapters.json"
        config.write_text(json.dumps({"yuque": dict(enabled=True, owner="reader", write_tools=["update_doc"])}))
        ref = dict(book_id=7, doc_id=9, slug="note")
        md = "## 日志\n\n段落 **加粗**\n\n| A | B |\n| --- | --- |\n| 1 | 2 |"
        preview = call(proc, "yuque_update_doc", **ref, markdown=md)
        saved = call(proc, "yuque_update_doc", **ref, markdown=md, dry_run=False, preview_id=preview["preview_id"])
        self.assertTrue(saved["verified"])
        rich = call(proc, "yuque_get_doc", **ref, output="rich")
        section = rich["blocks"][1]["section_id"]
        result = call(proc, "yuque_get_doc", **ref, output="markdown", section_id=section)
        self.assertEqual(result["markdown"], md)
        self.assertEqual(call(proc, "yuque_get_doc", **ref, output="lake", section_id="invalid"), "invalid_section")

    def test_rich_transport(self):
        proc = self.launch(dict(enabled=False))
        config = self.root / "state/adapters.json"
        config.write_text(json.dumps({"yuque": dict(enabled=True, owner="reader", write_tools=["update_doc"])}))
        blocks = [dict(type="heading", level=2, text="Test"), dict(type="code", name="OrderPizza", language="java", code="a < b;")]
        args = dict(book_id=7, doc_id=9, slug="note", blocks=blocks)
        # Large preview crosses the Native Messaging frame limit, with no real site access.
        pixel = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        folder = self.root / "state/images"
        folder.mkdir()
        (folder / "test.png").write_bytes(pixel + b"0" * 800000)
        blocks.append(dict(type="image", file="test.png"))
        preview = call(proc, "yuque_update_doc", **args)
        self.assertEqual(preview["blocks"][2]["size"], 800000 + len(pixel))
        self.assertNotIn("data", preview["blocks"][2])
        blocks.pop()
        preview = call(proc, "yuque_update_doc", **args)
        saved = call(proc, "yuque_update_doc", **args, dry_run=False, preview_id=preview["preview_id"])
        self.assertTrue(saved["verified"])
        current = call(proc, "yuque_get_doc", book_id=7, doc_id=9, slug="note")
        self.assertIn("## Test", current["text"])
        self.assertIn("a < b;", current["text"])
        self.assertIn("OrderPizza", current["text"])
        self.assertEqual(preview["blocks"][1]["name"], "OrderPizza")
        rich = call(proc, "yuque_get_doc", book_id=7, doc_id=9, slug="note", output="rich")
        self.assertEqual(rich["blocks"][-1]["name"], "OrderPizza")

    def test_disabled_and_offline(self):
        proc = self.launch(dict(enabled=False))
        tools = rpc(proc, "tools/list")["tools"]
        self.assertEqual(len(tools),14)
        self.assertTrue(all(t["name"].startswith("yuque_") for t in tools))
        self.assertEqual(call(proc,"tickets_health_check"),"bad_request")
        self.peer.stdin.close()
        self.assertEqual(self.peer.wait(4),0)
        self.assertFalse(self.sock.exists())
        self.assertEqual(call(proc,"yuque_health_check"),"bridge_offline")

    def test_independent_account_bindings(self):
        proc = self.launch(dict(enabled=True, owner="reader"))
        self.assertEqual(call(proc,"tickets_health_check"),"account_changed")
        self.assertEqual(call(proc,"yuque_health_check"),{"logged_in":True})
