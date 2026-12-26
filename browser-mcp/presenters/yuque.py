"""Extract readable text without rendering any external resources."""
import json
import re
from html.parser import HTMLParser
from urllib.parse import unquote


class Reader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = 0
        self.cards = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if self.skip:
            return
        if tag in ("br", "p", "li", "tr", "summary", "blockquote", "pre"):
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")
        if re.fullmatch("h[1-6]", tag):
            self.parts.append("\n" + "#" * int(tag[1]) + " ")
        if tag == "img":
            self.parts.append("[图片]")
        if tag == "card":
            self.cards += 1
            attr = dict(attrs)
            name = attr.get("name")
            if name == "codeblock":
                raw = attr.get("value") or ""
                try:
                    info = json.loads(unquote(raw.removeprefix("data:")))
                except (ValueError, RecursionError):
                    info = None
                if isinstance(info, dict) and isinstance(info.get("code"), str):
                    self.parts.extend(["\n", chr(96) * 3, "\n", info["code"], "\n", chr(96) * 3, "\n"])
                    return
            label = {"image": "图片", "file": "附件", "codeblock": "代码块"}.get(name, "富文本卡片")
            self.parts.append("[" + label + "]")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        if not self.skip:
            if tag in ("td", "th"):
                self.parts.append("\t")
            if tag in ("p", "li", "tr", "div", "summary", "blockquote", "pre") or re.fullmatch("h[1-6]", tag):
                self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data.replace("\u200b", ""))


def render(data):
    if data["format"] == "markdown":
        return data["content"], 0
    reader = Reader()
    reader.feed(data["content"])
    reader.close()
    return "".join(reader.parts).strip(), reader.cards


def present(name, data, args):
    key = {"list_books": "books", "list_docs": "docs", "get_toc": "nodes", "get_doc": "text"}.get(name)
    if not key:
        return data
    offset = args.get("offset", 0)
    if key == "text":
        data[key], data["cards"] = render(data)
        del data["content"]
    values = data[key]
    end = offset + args.get("limit", 8000 if key == "text" else 50)
    data.update(offset=offset, available=len(values), next_offset=end if end < len(values) else None)
    data[key] = values[offset:end]
    return data
