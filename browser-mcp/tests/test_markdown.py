import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import Adapter
from presenters.yuque import present, prepare
from presenters.yuque_markdown import parse

TICKS = chr(96) * 3


class Formats(unittest.TestCase):
    def test_markdown_to_blocks(self):
        md = ("## 章节\n\n这是 **重点** 与 *说明* [文档](https://example.org/)\n\n"
              "|标题|类型|\n|---|---|\n|A\\|B|C|\n\n"
              f"{TICKS}java\n  x < y;\n{TICKS}\n\n![图](https://cdn.nlark.com/a.png)")
        for tool in ("update_doc", "create_doc"):
            result = prepare(tool, {"markdown": md})
            self.assertNotIn("markdown", result)
            h, p, table, code, image = result["blocks"]
            self.assertEqual(h, dict(type="heading", level=2, text="章节"))
            self.assertTrue(p["runs"][1]["bold"])
            self.assertTrue(p["runs"][3]["italic"])
            self.assertEqual(p["runs"][-1]["href"], "https://example.org/")
            self.assertEqual(table["rows"][1], ["A|B", "C"])
            self.assertEqual(code["code"], "  x < y;")
            self.assertEqual(image["src"], "https://cdn.nlark.com/a.png")

    def test_rich_and_raw(self):
        payload = quote(json.dumps({"mode": "java", "code": "  " + TICKS + "\nx & y"}))
        raw = ('<!doctype lake><meta name="doc-version" content="1"/><h2 id="a">标题</h2>'
               '<p><strong>保留</strong> <a href="https://example.org/">link</a></p>'
               '<card name="codeblock" value="data:' + payload + '"></card>'
               '<card name="custom" value="opaque"></card>')
        def output(fmt, **kwargs):
            return present("get_doc", dict(content=raw, format="lake"), dict(output=fmt, **kwargs))
        first = output("rich", limit=2)
        self.assertEqual(first["blocks"][0]["section_id"], "a")
        last = output("rich", offset=first["next_offset"])
        self.assertEqual(last["blocks"][1]["value"], "opaque")
        self.assertEqual(last["cards"], 2)
        self.assertEqual(output("lake")["lake"], raw)
        md = output("markdown")["markdown"]
        self.assertIn("**保留** [link](https://example.org/)", md)
        self.assertEqual(parse(md)[2]["code"], "  " + TICKS + "\nx & y")

    def test_code_names_round_trip(self):
        name = '类名 "A" & <B> ' + TICKS + '\\path'
        for title in (name, "", None, 7):
            payload = quote(json.dumps(dict(mode="java", code="x\n\ty", name=title)))
            data = dict(format="lake", content=f'<card name="codeblock" value="data:{payload}"></card>')
            rich = present("get_doc", data.copy(), dict(output="rich"))["blocks"][0]
            md = present("get_doc", data.copy(), dict(output="markdown"))["markdown"]
            block = parse(md)[0]
            self.assertEqual(block["code"], "x\n\ty")
            for result in (rich, block):
                self.assertEqual(result.get("name"), name if title == name else None)

    def test_invalid_code_names(self):
        client = Adapter("yuque", "me")
        for title in ("", " ", 3, "a\nb", "a\tb", "x"*257):
            for arg in (dict(blocks=[dict(type="code", language="java", code="x", name=title)]),
                        dict(markdown=f"{TICKS}java name={json.dumps(title)}\nx\n{TICKS}")):
                with patch("adapter.browser") as browser:
                    self.assertTrue(client.call("create_doc", dict(book_id=7, title="T", **arg))["isError"])
                    browser.assert_not_called()

    def test_invalid_inputs_do_not_reach_browser(self):
        client = Adapter("yuque", "me")
        for item in [dict(markdown="A", text="B"), dict(markdown=TICKS+"java\nopen"),
                     dict(markdown="|a|b|\n|---|---|\n|a|"),dict(markdown="![x](../bad.png)"),
                     dict(markdown="A", blocks=[dict(type="paragraph", text="B")])]:
            with patch("adapter.browser") as browser:
                self.assertTrue(client.call("create_doc", dict(book_id=7, title="T", **item))["isError"])
                browser.assert_not_called()
