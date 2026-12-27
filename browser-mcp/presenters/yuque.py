"""Extract readable text without rendering any external resources."""
import base64
import difflib
import os
from pathlib import Path
import stat
import re
from html.parser import HTMLParser

from . import yuque_receipts
from .yuque_markdown import card, markdown, parse, structure


IMAGES = Path(__file__).resolve().parents[1] / "state/images"
IMAGE_LIMIT = 2 * 1024 * 1024


def local_image(name, remaining):
    if not re.fullmatch(r"[^/\\\x00]+[.](?:png|jpe?g)", name, re.I) or name.startswith("."):
        raise ValueError("invalid_image")
    # Never follow a user-supplied path, symlink, hard link, or device.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(IMAGES.parent, flags)
    try:
        folder = os.open(IMAGES.name, flags, dir_fd=parent)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        finally:
            os.close(folder)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("invalid_image")
        data = stream.read(remaining + 1)
    if len(data) > remaining:
        raise ValueError("too_large")
    return data


def prepare(name, args):
    if name not in ("create_doc", "update_doc"):
        return args
    if "markdown" in args:
        if "blocks" in args or "text" in args:
            raise ValueError("bad_request")
        args = args.copy()
        args["blocks"] = parse(args.pop("markdown"))
    if "blocks" not in args:
        return args
    blocks = []
    remaining = IMAGE_LIMIT
    for original in args["blocks"]:
        block = original.copy()
        if block["type"] == "image" and "src" not in block:
            if "file" in block:
                raw = local_image(block.pop("file"), remaining)
                block["data"] = base64.b64encode(raw).decode("ascii")
            encoded = block["data"]
            remaining -= len(encoded) // 4 * 3 - min(2, len(encoded) - len(encoded.rstrip("=")))
            if remaining < 0:
                raise ValueError("too_large")
        blocks.append(block)
    return dict(args, blocks=blocks)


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
                info = card(attr)
                if info["type"] == "code":
                    if info.get("name"):
                        self.parts.append("\n" + info["name"])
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


def count_documents(data):
    # Older workers use total and total_source for the site's reported count.
    reported = data.get("reported_total", data.get("total"))
    source = data.get("reported_source", data.get("total_source"))
    if source == "unknown":
        if reported is not None:
            raise ValueError("invalid_response")
    elif source not in ("meta", "book") or type(reported) is not int or reported < 0:
        raise ValueError("invalid_response")

    unique = {}
    for doc in data["docs"]:
        unique.setdefault(doc["id"], doc)
    total = len(unique)
    duplicates = len(data["docs"]) - total
    return dict(docs=list(unique.values()), total=total, total_source="docs",
                reported_total=reported, reported_source=source, duplicate_count=duplicates,
                complete=total == reported and not duplicates)


def version_diff(data):
    before, after = data.pop("before"), data.pop("after")
    data["content_changed"] = before != after
    texts = []
    for source in (before, after):
        blocks, _ = structure(source)
        texts.append("\n\n".join(filter(None, (markdown(block) for block in blocks))))
    data["rendered_changed"] = texts[0] != texts[1]
    # Bound SequenceMatcher on repetitive documents, even when each line is short.
    lines = [value.splitlines() for value in texts]
    if len(lines[0]) * len(lines[1]) > 8_000_000:
        lines = [[value] for value in texts]
    data["diff"] = "\n".join(difflib.unified_diff(*lines, fromfile=str(data["version_id"]),
                             tofile=str(data["to_version_id"] or "current"), lineterm=""))


def present(name, data, args):
    if name == "get_doc_version":
        name = "get_doc"
    if name == "diff_doc_versions":
        version_diff(data)
    key = {"list_groups": "groups", "diff_doc_versions": "diff", "list_books": "books", "list_docs": "docs", "get_toc": "nodes", "get_doc": "text"}.get(name)
    if not key:
        return data
    offset = args.get("offset", 0)
    size = 8000 if key == "diff" else 50
    if name == "list_docs":
        data = count_documents(data)
    if key == "text":
        output = args.get("output", "text")
        size = 8000
        if output == "text":
            data[key], data["cards"] = render(data)
        elif output == "lake":
            if data["format"] != "lake":
                raise ValueError("unsupported_format")
            key = output
            data[key] = data["content"]
        elif data["format"] == "markdown":
            if output == "rich":
                raise ValueError("unsupported_format")
            key = output
            data[key] = data["content"]
        else:
            blocks, data["cards"] = structure(data["content"])
            if output == "rich":
                size, key = 20, "blocks"
                data[key] = blocks
            else:
                key = output
                data[key] = "\n\n".join(filter(None, (markdown(b) for b in blocks)))
        del data["content"]
    values = data[key]
    limit = args.get("limit", size)
    end = offset + (min(limit, 100) if key == "blocks" else limit)
    data.update(offset=offset, available=len(values), next_offset=end if end < len(values) else None)
    data[key] = values[offset:end]
    return data


def write_context(name, owner, args):
    if name == "restore_doc" and {"doc_id", "book_id", "slug"} <= args.keys():
        return yuque_receipts.proof(owner, args)


def after_write(name, owner, data):
    if name == "delete_doc":
        yuque_receipts.record_private_identity(owner, data)
    elif name == "restore_doc":
        yuque_receipts.forget(owner, data)
