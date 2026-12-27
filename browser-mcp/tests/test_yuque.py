import io
import json
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native
import server
import adapter
from presenters.yuque import present, render

TOOLS = adapter.Adapter("yuque","initial").tools


class TestServer(unittest.TestCase):
    def test_handshake(self):
        requests = [{"id":1, "method":"initialize", "params":{"protocolVersion":"2024-11-05"}},
                    {"method":"notifications/initialized"}, {"id":2, "method":"tools/list"},
                    {"id":3, "method":"tools/call", "params":{"name":"update_doc"}}]
        app = server.BrowserMCP({"yuque":dict(enabled=True,owner="initial")})
        replies = [app.handle({"jsonrpc":"2.0",**r}) for r in requests]
        self.assertIsNone(replies[1])
        init, tools, unknown = [reply["result"] for reply in replies if reply]
        self.assertEqual(init["serverInfo"]["name"], "browser-mcp")
        for tool in tools["tools"]:
            self.assertEqual(tool["inputSchema"],TOOLS[tool["name"].removeprefix("yuque_")]["inputSchema"])
        self.assertEqual(init["protocolVersion"], "2024-11-05")
        self.assertEqual(len(tools["tools"]), 33)
        self.assertEqual([t["name"] for t in tools["tools"] if not t["annotations"]["readOnlyHint"]],
                         ["yuque_update_doc", "yuque_create_doc", "yuque_create_directory",
                          "yuque_move_doc", "yuque_rename_doc", "yuque_copy_doc", "yuque_delete_doc",
                          "yuque_restore_doc", "yuque_create_group", "yuque_rename_group",
                          "yuque_sort_group", "yuque_delete_group", "yuque_create_book", "yuque_rename_book",
                          "yuque_move_book", "yuque_delete_book", "yuque_rename_directory", "yuque_move_directory",
                          "yuque_sort_directory", "yuque_delete_directory", "yuque_move_doc_to_book",
                          "yuque_copy_doc_to_book", "yuque_rollback_doc"])
        self.assertTrue(unknown["isError"])

    def test_params(self):
        for bad in [{}, {"book_id":True}, {"book_id":0}, {"book_id":1,"url":"x"},
                    {"book_id":2,"offset":-1}, {"book_id":4,"limit":101}]:
            self.assertFalse(adapter.valid(TOOLS, "get_toc", bad))
        for bad in ["x?", "../a", "h/b", "a\n", "%2e", "x"*161]:
            self.assertFalse(adapter.valid(TOOLS, "get_doc",dict(book_id=1,slug=bad)))
        self.assertFalse(adapter.valid(TOOLS, "search_docs", dict(book_id=1,q=" ")))
        self.assertTrue(adapter.valid(TOOLS, "search_docs",dict(book_id=4,q="测试",page=1)))

    def test_rich_text(self):
        code = quote(json.dumps({"code":"a < 2\n  print(a)"}))
        html = ('<p>Hi &amp; bye</p><details><summary>x</summary>inside</details>'
                '<script>no</script><card name="image" value="secret"></card>'
                '<card name="codeblock" value="data:'+code+'"></card>')
        text, count = render({"format":"lake","content":html})
        self.assertEqual(count,2)
        for value in ["Hi & bye","inside","[图片]","a < 2\n  print(a)"]:
            self.assertIn(value,text)
        for value in ["secret","no"]:
            self.assertNotIn(value,text)
        self.assertEqual(render({"format":"lake","content":"<p>\u200b</p>"}),("",0))

    def test_page(self):
        data = present("get_doc",dict(format="markdown",content="中"*10000),{})
        self.assertEqual((data["next_offset"],len(data["text"])),(8000,8000))
        self.assertNotIn("content",data)
        data = present("list_books",dict(books=list(range(52))),{"offset":50})
        self.assertEqual(data["books"],[50,51])
        self.assertIsNone(data["next_offset"])

    def test_version_diff_and_paging(self):
        args = dict(version_id=1, to_version_id=None, before="<p>one</p>", after="<p>two</p>")
        data = present("diff_doc_versions", args.copy(), {})
        self.assertIn("-one", data["diff"])
        self.assertIn("+two", data["diff"])
        page = present("diff_doc_versions", args.copy(), {"limit": 8})
        self.assertEqual(page["next_offset"], 8)
        self.assertEqual(page["diff"], data["diff"][:8])
        self.assertFalse({"before", "after"} & page.keys())
        args["after"] = '<p id="changed">one</p>'
        data = present("diff_doc_versions", args, {})
        self.assertTrue(data["content_changed"])
        self.assertFalse(data["rendered_changed"])
        self.assertEqual(data["diff"], "")
        version = present("get_doc_version", dict(format="lake", content="<p>hi</p>"), {"output": "text"})
        self.assertEqual(version["text"], "hi")
        groups = present("list_groups", dict(groups=[1, 2, 3]), {"offset": 1, "limit": 1})
        self.assertEqual(groups["groups"], [2])
        self.assertEqual(groups["next_offset"], 2)

    def test_untrusted_response(self):
        s = adapter.Adapter("yuque","initial")
        for reply in [dict(adapter="yuque",owner="other",data={"secret":1}),dict(error="secret")]:
            with patch.object(adapter,"browser",return_value=reply):
                answer = s.call("health_check",{})
                self.assertTrue(answer["isError"])
                self.assertNotIn("secret",str(answer))

    def test_native_transport(self):
        with self.assertRaises(ValueError):
            native.receive(io.BytesIO(native.frame({"a":1})),1)
        client, host = socket.socketpair()
        outgoing, incoming = socket.socketpair()
        with client, host, outgoing, incoming, outgoing.makefile("rb") as reader, incoming.makefile("rb") as peer, outgoing.makefile("wb") as writer:
            client.settimeout(3)
            incoming.settimeout(3)
            client.sendall(native.frame({"tool":"health_check"}))
            worker = threading.Thread(target=native.exchange,args=(host,reader,writer))
            worker.start()
            req = native.receive(peer)
            self.assertEqual(req["request"]["tool"],"health_check")
            incoming.sendall(native.frame({"id":req["id"],"data":{"logged_in":True}}))
            with client.makefile("rb") as stream:
                self.assertTrue(native.receive(stream)["data"]["logged_in"])
            worker.join(3)
            self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()
