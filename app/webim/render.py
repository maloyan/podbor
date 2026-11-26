"""Our answer (text, cards, quick replies, sources, КП link, notice) → plain Webim messages.

The Webim chat shows text and buttons; it has no card widget. A card becomes a short text block with the link.
Limits (assumptions, the Webim documentation names no number, see docs/WEBIM.md):
- WEBIM_MAX_MESSAGE_CHARS (default 2000): a longer text is split on paragraph or line ends.
- WEBIM_MAX_BUTTONS (default 6) buttons, WEBIM_BUTTON_TEXT_CHARS (default 64) characters per button text.
Documented limit: a button id has only [A-Za-z0-9_-] and at most 24 characters.
"""
from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

BUTTON_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")


def max_chars() -> int:
    return int(os.getenv("WEBIM_MAX_MESSAGE_CHARS", "2000"))


def max_buttons() -> int:
    return int(os.getenv("WEBIM_MAX_BUTTONS", "6"))


def button_chars() -> int:
    return int(os.getenv("WEBIM_BUTTON_TEXT_CHARS", "64"))


def buttons_mode() -> str:
    """keyboard = Webim buttons (kind keyboard); numbers = a numbered list, the client answers with a number."""
    return "numbers" if os.getenv("WEBIM_BUTTONS", "keyboard").lower() == "numbers" else "keyboard"


@dataclass
class Rendered:
    texts: list[str] = field(default_factory=list)
    keyboard: list[list[dict]] | None = None    # rows of {"id", "text"}
    buttons: list[tuple[str, str]] = field(default_factory=list)   # (id, full text) for the click → text map
    quick: list[str] = field(default_factory=list)                  # quick replies in shown order (number map)


def public_url(url: str | None) -> str | None:
    if not url:
        return None
    if url.startswith(("http://", "https://")):
        return url
    base = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    return f"{base}{url if url.startswith('/') else '/' + url}" if base else url


def card_text(c: dict) -> str:
    lines = [f"▪ {c.get('name') or 'Позиция'}"]
    if c.get("article"):
        lines.append(f"Артикул: {c['article']}")
    price = c.get("price_text") or (f"{c['price']} ₽" if c.get("price") else "цена по запросу")
    unit = f" {c['unit']}" if c.get("unit") and c.get("price") else ""
    avail = f" · {c['availability']}" if c.get("availability") else ""
    lines.append(f"Цена: {price}{unit}{avail}")
    if c.get("covers_text"):
        lines.append(str(c["covers_text"]))
    if c.get("quantity") and c.get("total"):
        lines.append(f"Кол-во: {c['quantity']} · итого: {c['total']}")
    if c.get("coupon_code"):
        after = c.get("total_after_coupon") or c.get("price_after_coupon")
        lines.append(f"Купон {c['coupon_code']} (−{c.get('coupon_percent', 5)} %)" + (f": {after}" if after else ""))
    if c.get("buyer_note"):
        lines.append(str(c["buyer_note"]))
    if c.get("note"):
        lines.append(str(c["note"]))
    link = c.get("buy_url") or c.get("url")
    if link:
        lines.append(("Купить: " if c.get("buy_url") else "Страница: ") + str(link))
    return "\n".join(lines)


def sources_text(sources: list[Any]) -> str | None:
    rows = []
    for s in sources or []:
        if isinstance(s, dict):
            title, url = s.get("title") or s.get("id") or "", s.get("url")
        else:
            title, url = str(s), None
        if not title and not url:
            continue
        rows.append(f"{len(rows) + 1}. {title}" + (f": {url}" if url else ""))
    return ("Источники:\n" + "\n".join(rows)) if rows else None


def split_text(text: str, limit: int | None = None) -> list[str]:
    """Split on blank lines, then lines, then spaces; never cut a word unless one word is over the limit."""
    limit = limit or max_chars()
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    out: list[str] = []
    cur = ""
    for sep_parts in _pieces(text, limit):
        add = sep_parts if not cur else cur + sep_parts
        if len(add.rstrip()) <= limit:
            cur = add
        else:
            if cur.strip():
                out.append(cur.strip())
            cur = sep_parts.lstrip()
    if cur.strip():
        out.append(cur.strip())
    return out


def _pieces(text: str, limit: int) -> list[str]:
    """Pieces that keep their trailing separator; each piece is at most `limit` characters."""
    res: list[str] = []
    for para in re.split(r"(?<=\n\n)", text):
        if len(para) <= limit:
            res.append(para)
            continue
        for line in re.split(r"(?<=\n)", para):
            if len(line) <= limit:
                res.append(line)
                continue
            for word in re.split(r"(?<= )", line):
                while len(word) > limit:
                    res.append(word[:limit])
                    word = word[limit:]
                res.append(word)
    return res


def new_button_id(i: int) -> str:
    bid = f"q{uuid.uuid4().hex[:12]}_{i}"
    assert BUTTON_ID_RE.match(bid)
    return bid


def render_answer(out: dict, mode: str | None = None) -> Rendered:
    """One answer of the agent → Webim messages. The main text and the cards go first, the sources, the КП link and
    the notice after them. Quick replies become a keyboard (or a numbered list in the numbers mode)."""
    mode = mode or buttons_mode()
    r = Rendered()
    body = [str(out.get("text") or "").strip()]
    cards = [card_text(c) for c in out.get("cards") or [] if isinstance(c, dict)]
    blocks = [b for b in body if b] + cards
    src = sources_text(out.get("sources") or [])
    if src:
        blocks.append(src)
    kp = public_url(out.get("kp_url"))
    if kp:
        blocks.append(f"КП (черновик, его проверит менеджер): {kp}")
    if out.get("notice"):
        blocks.append(str(out["notice"]))
    quick = [str(q).strip() for q in out.get("quick_replies") or [] if str(q).strip()][:max_buttons()]
    r.quick = quick
    if quick and mode == "numbers":
        blocks.append("Ответьте цифрой:\n" + "\n".join(f"{i + 1}. {q}" for i, q in enumerate(quick)))
    r.texts = split_text("\n\n".join(blocks))
    if quick and mode == "keyboard":
        rows = []
        for i, q in enumerate(quick):
            bid = new_button_id(i)
            label = q if len(q) <= button_chars() else q[: button_chars() - 1].rstrip() + "…"
            rows.append([{"id": bid, "text": label}])
            r.buttons.append((bid, q))
        r.keyboard = rows
    return r


def number_choice(text: str, quick: list[str]) -> str | None:
    """«2» → the 2nd quick reply of the last answer (numbers mode only)."""
    m = re.fullmatch(r"\s*(\d{1,2})\s*[.)]?\s*", text or "")
    if not m or not quick:
        return None
    i = int(m.group(1))
    return quick[i - 1] if 1 <= i <= len(quick) else None
