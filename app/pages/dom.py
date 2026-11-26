"""A small, forgiving HTML tree on the standard library html.parser.

The site HTML is server-rendered and mostly well-formed. This builder closes
unmatched tags leniently, which is enough for the class-based lookups in parse.py.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
}
SKIP_TEXT = {"script", "style", "svg", "noscript", "template", "button", "select", "form", "input"}
BLOCK = {
    "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table",
    "section", "article", "blockquote", "br", "dt", "dd", "dl", "header", "footer",
    "thead", "tbody",
}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "Node | None"):
        self.tag = tag
        self.attrs = attrs
        self.children: list["Node | str"] = []
        self.parent = parent

    # --- lookup -------------------------------------------------------------
    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())

    def iter(self):
        stack: list[Node] = [self]
        while stack:
            n = stack.pop()
            yield n
            for c in reversed(n.children):
                if isinstance(c, Node):
                    stack.append(c)

    def find_all(self, tag: str | None = None, cls: str | None = None, **attrs: str) -> list["Node"]:
        out = []
        for n in self.iter():
            if n is self:
                continue
            if tag and n.tag != tag:
                continue
            if cls and cls not in n.classes:
                continue
            if any(n.attrs.get(k.replace("_", "-")) != v for k, v in attrs.items()):
                continue
            out.append(n)
        return out

    def find(self, tag: str | None = None, cls: str | None = None, **attrs: str) -> "Node | None":
        for n in self.find_all(tag, cls, **attrs):
            return n
        return None

    # --- text ---------------------------------------------------------------
    def text(self, *, blocks: bool = True) -> str:
        """Visible text. With blocks=True, block elements give line breaks and list items a bullet."""
        parts: list[str] = []
        _collect(self, parts, blocks)
        raw = "".join(parts)
        if not blocks:
            return re.sub(r"\s+", " ", raw).strip()
        lines = [re.sub(r"[ \t\r\f\v ]+", " ", ln).strip() for ln in raw.split("\n")]
        out: list[str] = []
        for ln in lines:
            if ln in ("", "•"):
                if out and out[-1] != "":
                    out.append("")
                continue
            out.append(ln)
        # Paragraph break = one empty line; list items stay on adjacent lines.
        text = "\n".join(out).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        text = re.sub(r"\n\n(• )", r"\n\1", text)
        return text


def _collect(node: Node, parts: list[str], blocks: bool) -> None:
    for c in node.children:
        if isinstance(c, str):
            parts.append(c.replace("\n", " "))
            continue
        if c.tag in SKIP_TEXT:
            continue
        if blocks and c.tag in BLOCK:
            parts.append("\n\n" if c.tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol") else "\n")
            if c.tag == "li":
                parts.append("• ")
        elif c.tag in ("td", "th"):
            parts.append(" | ")
        _collect(c, parts, blocks)
        if blocks and c.tag in BLOCK:
            parts.append("\n\n" if c.tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol") else "\n")


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(tag, {k: (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return
        # Unmatched end tag: ignore.

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse_html(html: str) -> Node:
    b = _Builder()
    b.feed(html)
    b.close()
    return b.root
