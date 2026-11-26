"""Code checks of the model's final answer. Pure functions, no model, no I/O.

Rules:
1. The answer is a JSON object of the schema {text, cards, quick_replies, sources, handoff}.
2. Every card id is an offer id and every source id is a source that a tool returned in this dialog.
3. The text holds no money: digits next to ₽ / руб / р. / $ / € / тыс., and no 4+ digit number
   that is not a seen quantity or a number inside a seen product name.
4. The text holds no article: no seen article, no Latin letter+digit token of 6+ chars that is
   not in a seen name, no «ID Store <n>».
5. The text names no product that the tools did not return: each Latin word, each brand-like
   Cyrillic word and each «quoted name» must be in the seen names, the
   category list, the client's own words or a small list of common words. Cyrillic words are
   checked only when brand-like (inner capital or digit) or inside «quotes», so plain Russian
   words never trigger the rule.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

ANSWER_KEYS = {"text", "cards", "quick_replies", "sources", "handoff"}

COMMON_LATIN = {
    "email", "mail", "vpn", "dlp", "edr", "xdr", "siem", "crm", "erp", "api", "pdf", "saas", "cloud", "web",
    "windows", "linux", "macos", "mac", "android", "ios", "server", "online", "store", "softline",
    "id", "it", "ok", "usb", "ssd", "hdd", "cpu", "ram", "nas", "smb", "ad", "ldap", "sso", "pro",
}
COMMON_CYR = {
    "вы", "вас", "вам", "ваш", "ваша", "ваше", "ваши", "вашей", "вашего", "вами", "россия", "российский",
    "рф", "москва", "ндс", "инн", "ип", "ооо", "ао", "пао", "кп", "софтлайн", "мойофис", "реестр", "минцифры",
    "ос", "пк", "пользователей", "менеджер",
}

MONEY_RE = re.compile(
    r"\d[\d\s .,]*\s*(?:₽|руб|рублей|р\.|р\b|rub\b|\$|€|usd\b|eur\b|тыс|млн)"
    r"|(?:₽|\$|€)\s*\d",
    re.IGNORECASE,
)
BIGNUM_RE = re.compile(r"(?<![\w.,])\d{1,3}(?:[  ]\d{3})+(?![\d])|(?<![\w.,])\d{4,}(?![\d])")
ARTICLE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_/.]{4,}[A-Za-z0-9]")
IDSTORE_RE = re.compile(r"ID\s*Store", re.IGNORECASE)
LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9+]*")
# brand-like Cyrillic tokens: an inner capital or a digit (МойОфис, Р7-Офис, КриптоПро)
CYR_CAP_RE = re.compile(r"\b([А-ЯЁ0-9][а-яё0-9\-]*[А-ЯЁ0-9][А-Яа-яЁё0-9\-]*)")
QUOTE_RE = re.compile(r"«([^»]{2,80})»")
TOKEN_RE = re.compile(r"[a-zа-я0-9]+")
# Cyrillic spellings of Latin vendor names: a seen Latin token also allows these stems.
ALIASES = {"kaspersky": ["каспе"], "web": ["веб"], "dr": ["доктор"], "microsoft": ["майкр"],
           "acronis": ["акрон"], "mdaemon": ["мдэмо", "эмдэм"], "eset": ["есет"], "cisco": ["циско"],
           "astra": ["астра"], "linux": ["линук"], "myoffice": ["мойоф"], "office": ["офис"]}


def vocab_of(text: str) -> set[str]:
    """Stems of a text, in the form that the checker compares."""
    out = set()
    for t in norm_tokens(text):
        out.add(_stem(t))
        out.update(ALIASES.get(t, []))
    return out


def norm_tokens(text: str) -> list[str]:
    return TOKEN_RE.findall((text or "").lower().replace("ё", "е"))


def _stem(tok: str) -> str:
    return tok[:5] if re.match(r"[а-я]", tok) else tok


@dataclass
class Seen:
    """Ids, names and numbers that tools returned in this dialog."""

    offer_ids: set[str] = field(default_factory=set)
    line_ids: set[str] = field(default_factory=set)
    sources: dict[str, dict] = field(default_factory=dict)
    articles: set[str] = field(default_factory=set)
    vocab: set[str] = field(default_factory=set)
    numbers: set[str] = field(default_factory=set)

    def add_words(self, text: str | None) -> None:
        for t in norm_tokens(text or ""):
            self.vocab.add(_stem(t))
            self.vocab.update(ALIASES.get(t, []))
            if t.isdigit():
                self.numbers.add(t)

    def add_number(self, n: Any) -> None:
        if n is None:
            return
        try:
            self.numbers.add(str(int(n)))
        except (TypeError, ValueError):
            pass

    def add_offer(self, offer_id: str, name: str | None = None, article: str | None = None,
                  band: tuple | None = None) -> None:
        self.offer_ids.add(str(offer_id))
        self.add_words(name)
        if article:
            self.articles.add(article.lower())
        for b in band or ():
            self.add_number(b)

    def add_line(self, line_id: str, title: str | None = None, vendor: str | None = None) -> None:
        self.line_ids.add(str(line_id))
        self.add_words(title)
        self.add_words(vendor)

    def add_source(self, source_id: str, title: str, url: str | None) -> None:
        self.sources[str(source_id)] = {"id": str(source_id), "title": title, "url": url}
        self.add_words(title)

    def to_json(self) -> str:
        return json.dumps({"offer_ids": sorted(self.offer_ids), "line_ids": sorted(self.line_ids),
                           "sources": self.sources, "articles": sorted(self.articles),
                           "vocab": sorted(self.vocab), "numbers": sorted(self.numbers)}, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | None) -> "Seen":
        if not raw:
            return cls()
        d = json.loads(raw)
        return cls(set(d.get("offer_ids", [])), set(d.get("line_ids", [])), d.get("sources", {}),
                   set(d.get("articles", [])), set(d.get("vocab", [])), set(d.get("numbers", [])))


@dataclass
class CheckResult:
    ok: bool
    answer: dict | None
    errors: list[str]


def parse_final(raw: str | dict | None) -> tuple[dict | None, str | None]:
    """Extract the JSON object of the final answer from the model text."""
    if isinstance(raw, dict):
        return raw, None
    if not raw or not raw.strip():
        return None, "пустой ответ: нужен JSON-объект"
    s = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, re.DOTALL)
    if m:
        s = m.group(1)
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        # plain text: a text-only answer with no cards; the text rules still apply
        return {"text": s, "cards": [], "quick_replies": [], "sources": [], "handoff": False,
                "_plain_text": True}, None
    try:
        d = json.loads(s[start:end + 1])
    except json.JSONDecodeError as e:
        return None, f"ответ не разбирается как JSON: {e}"
    if not isinstance(d, dict):
        return None, "ответ должен быть JSON-объектом"
    return d, None


def _check_text(text: str, seen: Seen, client_vocab: set[str], where: str) -> list[str]:
    errors = []
    for m in MONEY_RE.finditer(text):
        errors.append(f"{where}: похоже на сумму денег «{m.group(0).strip()}» (цены показывает карточка)")
    allowed_numbers = seen.numbers | {t for t in client_vocab if t.isdigit()}
    for m in BIGNUM_RE.finditer(text):
        num = re.sub(r"\D", "", m.group(0))
        if num not in allowed_numbers:
            errors.append(f"{where}: число «{m.group(0)}» не из результатов инструментов (похоже на цену или сумму)")
    if IDSTORE_RE.search(text):
        errors.append(f"{where}: артикул «ID Store» в тексте (артикул показывает карточка)")
    for m in ARTICLE_RE.finditer(text):
        tok = m.group(0)
        low = tok.lower()
        if low in seen.articles:
            errors.append(f"{where}: артикул «{tok}» в тексте (артикул показывает карточка)")
        elif re.search(r"[A-Za-z]", tok) and re.search(r"\d", tok) and len(tok) >= 6:
            parts = norm_tokens(tok)
            if not all(_stem(p) in seen.vocab for p in parts):
                errors.append(f"{where}: «{tok}» похоже на артикул или код, которого нет в результатах")
    known = seen.vocab | client_vocab
    for m in LATIN_WORD_RE.finditer(text):
        for tok in norm_tokens(m.group(0)):
            if len(tok) < 3 or tok.isdigit() or tok in COMMON_LATIN:
                continue
            if tok not in known:
                errors.append(f"{where}: название «{m.group(0)}» не найдено в результатах инструментов")
                break
    for m in CYR_CAP_RE.finditer(text):
        word = m.group(1)
        if word.isupper() and len(word) <= 5 and not re.search(r"\d", word):
            continue  # abbreviation: НДС, СЭД, СУБД, ВКС
        toks = norm_tokens(word)
        if all(t in COMMON_CYR or _stem(t) in known or t.isdigit() for t in toks):
            continue
        errors.append(f"{where}: название «{word}» не найдено в результатах инструментов")
    for m in QUOTE_RE.finditer(text):
        span = m.group(1)
        if not span[:1].isupper():
            continue
        toks = [t for t in norm_tokens(span) if len(t) >= 3]
        if toks and not all(t in COMMON_CYR or t in COMMON_LATIN or _stem(t) in known for t in toks):
            errors.append(f"{where}: название «{span}» не найдено в результатах инструментов")
    return list(dict.fromkeys(errors))


def check_answer(raw: str | dict, seen: Seen, client_text: str = "", base_vocab: set[str] | None = None) -> CheckResult:
    """Validate the final answer. Returns the normalised answer or the list of errors."""
    d, err = parse_final(raw)
    if err:
        return CheckResult(False, None, [err])
    errors: list[str] = []
    text = d.get("text")
    if not isinstance(text, str) or not text.strip():
        errors.append("поле text: нужна непустая строка")
        text = ""
    elif len(text) > 2500:
        errors.append("поле text: слишком длинно (до 2500 символов)")
    cards = d.get("cards", [])
    if not isinstance(cards, list):
        errors.append("поле cards: нужен список id предложений")
        cards = []
    cards = [str(c) for c in cards if isinstance(c, (str, int))]
    qrs = d.get("quick_replies", [])
    if not isinstance(qrs, list) or not all(isinstance(q, str) for q in qrs):
        errors.append("поле quick_replies: нужен список строк")
        qrs = []
    sources = d.get("sources", [])
    if not isinstance(sources, list):
        errors.append("поле sources: нужен список id источников")
        sources = []
    sources = [str(s) for s in sources if isinstance(s, (str, int))]
    handoff = d.get("handoff", False)
    if not isinstance(handoff, bool):
        errors.append("поле handoff: нужен true или false")
        handoff = bool(handoff)
    for c in cards:
        if c not in seen.offer_ids:
            errors.append(f"cards: id «{c}» не приходил из инструментов (нужен offer_id из pick_offer/line_variants/lookup_list)")
    for s in sources:
        if s not in seen.sources:
            errors.append(f"sources: id «{s}» не приходил из инструментов")
    client_vocab = {_stem(t) for t in norm_tokens(client_text)} | set(norm_tokens(client_text))
    if base_vocab:  # words of the category list and the need map that the prompt shows
        client_vocab |= {t for t in base_vocab if not t.isdigit()}
    errors += _check_text(text, seen, client_vocab, "text")
    for q in qrs:
        errors += _check_text(q, seen, client_vocab, "quick_replies")
    slots = d.get("slots") if isinstance(d.get("slots"), dict) else {}
    answer = {"text": text.strip(), "cards": list(dict.fromkeys(cards))[:6],
              "quick_replies": [q.strip() for q in qrs if q.strip()][:5],
              "sources": list(dict.fromkeys(sources)), "handoff": handoff, "slots": slots}
    return CheckResult(not errors, answer, errors)
