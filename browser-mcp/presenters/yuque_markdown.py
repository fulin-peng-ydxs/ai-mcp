"""Convert the supported Markdown subset without loading links or executing HTML."""
import json
import re
from html.parser import HTMLParser
from urllib.parse import unquote

TICK = chr(96)
INLINE = re.compile(r"\\([\\*_|\[\]\x60])|\*\*\*(.+?)\*\*\*|\*\*([^*]+)\*\*|"
                    r"\*([^*]+)\*|\x60([^\x60]+)\x60|\[([^\[\]]+)\]\((https?://[^\s)]+)\)")


def paragraph(line):
    if len(line) > 16000:
        raise ValueError("too_large")
    runs = []
    cursor = 0
    for token in INLINE.finditer(line):
        if token.start() > cursor:
            runs.append(dict(text=line[cursor:token.start()]))
        escaped, both, bold, italic, code, label, href = token.groups()
        run = dict(text=escaped or both or bold or italic or code or label)
        if both or bold:
            run["bold"] = True
        if both or italic:
            run["italic"] = True
        if code:
            run["code"] = True
        if href:
            run["href"] = href
        runs.append(run)
        if len(runs) > 256:
            raise ValueError("too_large")
        cursor = token.end()
    if not runs:
        return dict(type="paragraph", text=line)
    if cursor < len(line):
        runs.append(dict(text=line[cursor:]))
    return dict(type="paragraph", runs=runs)


def cells(line):
    return [re.sub(r"\\([|\\])", r"\1", value.strip())
            for value in re.split(r"(?<!\\)\|", line.strip()[1:-1])]


def table_line(line):
    return line.strip().startswith("|") and line.strip().endswith("|") and len(line.strip()) > 1


def parse(markdown):
    lines = markdown.replace("\r\n", "\n").split("\n")
    blocks = []
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line:
            continue
        if len(blocks) >= 128:
            raise ValueError("too_large")
        fence = re.fullmatch(r'(\x60{3,}|~{3,})(?:\s*([a-zA-Z0-9_+#.-]+))?(?:[ \t]+name=(".*"))?', line)
        heading = re.fullmatch(r"(#{1,6})\s+(.+)", line)
        image = re.fullmatch(r"!\[(.*?)\]\((.+)\)", line)
        if fence:
            first = index
            marker, language, name = fence.groups()
            while index < len(lines) and lines[index].strip() != marker:
                index += 1
            if index == len(lines) or index == first:
                raise ValueError("bad_request")
            block = dict(type="code", language=language or "text", code="\n".join(lines[first:index]))
            if name:
                try:
                    block["name"] = json.loads(name)
                except ValueError:
                    raise ValueError("bad_request") from None
            blocks.append(block)
            index += 1
        elif line.startswith((TICK * 3, "~~~")):
            raise ValueError("bad_request")
        elif heading:
            blocks.append(dict(type="heading", level=len(heading[1]), text=heading[2]))
        elif image:
            alt, source = image.groups()
            block = dict(type="image")
            if alt:
                block["alt"] = alt
            if source.startswith("https://"):
                block["src"] = source
            else:
                block["file"] = source
            blocks.append(block)
        elif table_line(line) and index < len(lines) and table_line(lines[index]) and all(
                re.fullmatch(r":?-{3,}:?", c) for c in cells(lines[index])):
            rows = [cells(line)]
            if len(rows[0]) != len(cells(lines[index])):
                raise ValueError("bad_request")
            index += 1
            while index < len(lines) and table_line(lines[index]):
                row = cells(lines[index])
                if len(row) != len(rows[0]):
                    raise ValueError("bad_request")
                rows.append(row)
                index += 1
            blocks.append(dict(type="table", rows=rows))
        else:
            blocks.append(paragraph(line))
    if not blocks:
        raise ValueError("bad_request")
    return blocks


def card(attrs):
    name = attrs.get("name")
    try:
        value = json.loads(unquote((attrs.get("value") or "").removeprefix("data:")))
    except (ValueError, RecursionError):
        value = None
    if isinstance(value, dict):
        if name == "codeblock" and isinstance(value.get("code"), str):
            block = dict(type="code", language=value.get("mode") or "text", code=value["code"])
            if isinstance(value.get("name"), str) and value["name"].strip():
                block["name"] = value["name"]
            return block
        if name == "image" and isinstance(value.get("src"), str):
            return dict(type="image", **{k: value[k] for k in ("src", "alt", "width", "height")
                                        if k in value})
    return dict(type="card", name=name, value=value if value is not None else attrs.get("value"))


class Structure(HTMLParser):
    """Retain tag boundaries, attributes and opaque cards in the structured view."""
    VOID = {"br", "wbr", "hr", "img", "input", "col", "link", "source", "meta"}

    def __init__(self):
        super().__init__()
        self.blocks = []
        self.stack = []
        self.cards = 0

    def add(self, node):
        if self.stack:
            self.stack[-1]["children"].append(node)
        else:
            self.blocks.append(node)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            return
        if len(self.stack) >= 128:
            raise ValueError("unsupported_format")
        if tag == "card":
            self.cards += 1
            node = card(attrs)
            attrs.pop("value", None)
        else:
            node = dict(type={"p": "paragraph", "img": "image"}.get(tag, tag))
            if re.fullmatch("h[1-6]", tag):
                node.update(type="heading", level=int(tag[1]))
                if not self.stack and attrs.get("id"):
                    node["section_id"] = attrs["id"]
        node.update(tag=tag, attrs=attrs, children=[])
        self.add(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1]["tag"] == tag:
            self.stack.pop()

    def handle_data(self, data):
        if self.stack or data.strip():
            self.add(data)


def structure(content):
    parser = Structure()
    parser.feed(content)
    parser.close()
    return parser.blocks, parser.cards


def rows_in(node):
    for child in node["children"]:
        if not isinstance(child, dict):
            continue
        if child["tag"] == "tr":
            yield [cell for cell in child["children"] if isinstance(cell, dict) and cell["tag"] in ("td", "th")]
        elif child["tag"] in ("thead", "tbody", "tfoot"):
            yield from rows_in(child)


def markdown(node, plain=False):
    if isinstance(node, str):
        text = node.replace("\u200b", "")
        return text if plain else re.sub(r"([\\*\[\]\x60])", r"\\\1", text)
    tag, kind, attrs = node["tag"], node["type"], node["attrs"]
    if tag in ("script", "style"):
        return ""
    if tag == "br":
        return "\n"
    if kind == "code" or tag == "pre":
        code = node.get("code")
        if code is None:
            code = "".join(markdown(c, True) for c in node["children"])
        size = max([2] + [len(m[0]) for m in re.finditer(r"\x60+", code)])
        fence = TICK * (size + 1)
        language = str(node.get("language") or attrs.get("data-language") or "")
        name = node.get("name") or attrs.get("data-name")
        if name:
            language += " name=" + json.dumps(name, ensure_ascii=False).replace(TICK, r"\u0060")
        return fence + language + "\n" + code + "\n" + fence
    if kind == "image":
        src = node.get("src") or attrs.get("src") or ""
        if not isinstance(src, str):
            return "[图片]"
        if src.startswith("//"):
            src = "https:" + src
        alt = node.get("alt") or attrs.get("alt") or ""
        return f"![{alt}]({src})" if src.startswith("https://") else "[图片]"
    if kind == "card":
        return "[" + str(node.get("name") or "富文本卡片") + "]"
    if tag == "table":
        rows = list(rows_in(node))
        if not rows:
            return "[表格]"
        lines = []
        for row in rows:
            values = [markdown(c, True).strip().replace("\\", "\\\\").replace("|", "\\|")
                      .replace("\n", "<br>") for c in row]
            lines.append("| " + " | ".join(values) + " |")
        lines.insert(1, "| " + " | ".join(["---"] * len(rows[0])) + " |")
        return "\n".join(lines)
    text = "".join(markdown(child, plain or kind == "heading" or tag == "code") for child in node["children"])
    if plain:
        return text
    if kind == "heading":
        return "#" * node["level"] + " " + text
    if tag in ("strong", "b", "em", "i", "code"):
        marker = TICK if tag == "code" else "**" if tag in ("strong", "b") else "*"
        return marker + text + marker
    if tag == "a" and (attrs.get("href") or "").startswith(("https://", "http://")):
        return "[" + text + "](" + attrs["href"] + ")"
    if tag == "li":
        return "- " + text + "\n"
    if tag == "blockquote":
        return "> " + text
    return text
