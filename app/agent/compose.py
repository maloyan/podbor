"""One composer for every piece of text that code adds to or cuts from the model's answer.

The shop owner: «чистый текст в каждом ответе». Before wave 6 the loop glued code sentences to the model text with
«\\n» or « », and cut sentences with a regex that split at every dot (inside an e-mail, a URL, «т. е.»). The
result held glued and cut fragments: «варианты.Могу», «адреса).s@softline.com», a hand-off sentence twice, an
orphan «Он свяжется с вами по этим данным.», an unclosed «.

Rules of the composer (pure functions, no I/O):
- the text is split into lines (newlines and list markup «• », «- », «1. » stay) and each line into sentences at
  «.», «!», «?», «…» followed by a space or the end; never inside a URL, an e-mail, a decimal number («5.0») or a
  short abbreviation («т. е.», «и т. д.», «руб.»);
- a dropped sentence takes with it the next sentence when that one starts with a pronoun that needs it
  («Он», «Она», «Оно», «Они», «Это», «Там», «Его», «Её», «Их», «Ему», «Им»);
- duplicates and near-duplicates (normalised text, one contained in the other, or 80 % shared words) keep only
  the first copy;
- a dot glued to the next capital («варианты.Могу») gets a space; unbalanced «» () "" are closed or stripped;
- the closing line (operator offer, hand-off sentence) appears exactly once, at the end.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Iterable

# protected spans: URLs, e-mails, server placeholders, decimals, source ids
_PROTECT_RE = re.compile(
    r"https?://[A-Za-z0-9\-._~:/?#@!$&'*+,;=%]*[A-Za-z0-9\-_~/#=%]"  # a URL (ASCII; its last char is not punctuation)
    r"|\b[A-Z][a-z]{0,2}\.[A-Z][a-z]+"             # Dr.Web, St.Petersburg: one name, not two sentences
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"                 # an e-mail
    r"|\{\{[^{}]*\}\}"                                # {{price:ID}}
    r"|(?<!\w)(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:ru|com|рф|org|net|io|digital)(?:/[^\s«»\"]*[^\s«»\".,;:!?)])?"
    r"|\d+(?:[.,]\d+)+",                              # 5.0, 1.8, 2 579,53
    re.IGNORECASE)
_ABBR = ("в т. ч.", "в т.ч.", "т. ч.", "т.ч.", "т. е.", "т.е.", "т. д.", "т.д.", "т. п.", "т.п.", "и др.", "руб.", "шт.", "мес.", "г.", "гг.", "др.", "напр.",
         "см.", "стр.", "ул.", "д.", "тел.", "коп.", "млн.", "тыс.", "ок.", "пр.", "англ.", "e.g.", "i.e.", "vs.",
         "пп.", "п.", "ст.", "ч.", "гл.", "разд.", "прил.", "вкл.", "млрд.", "раб.", "дн.")
_LIST_RE = re.compile(r"^\s*(?:[•\-–—*]|\d{1,2}[.)])\s+")
_PRONOUN_RE = re.compile(r"^\W*(?:он|она|оно|они|это|там|его|её|ее|их|ему|им|ей|этот|эта|эти|туда|тогда|"
                         r"he|she|it|they|this|there)\b", re.IGNORECASE)
_GLUE_RE = re.compile(r"(?<=[a-zа-яё0-9»)\]%])([.!?…])(?=[A-ZА-ЯЁ«])")
_WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_END_RE = re.compile(r"[.!?…]+[»\")\]]*$")


@dataclass
class Sent:
    text: str
    line: int          # index of the line it belongs to
    list_item: bool    # the line starts with list markup


def _protect(text: str) -> tuple[str, list[str]]:
    spans: list[str] = []

    def sub(m: re.Match) -> str:
        spans.append(m.group(0))
        return f"\x00{len(spans) - 1}\x01"
    out = _PROTECT_RE.sub(sub, text)
    for a in _ABBR:  # an abbreviation's dot never ends a sentence
        out = re.sub(r"(?<![\w])" + re.escape(a) + r"(?=\s+[а-яёa-z0-9—–\-(])", lambda m: sub(m), out)
    # «и т. п.)», «т. е.,»: a two-part abbreviation before a closing mark or a comma is one token (never «и т). П.»)
    out = re.sub(r"(?<![\w])(?:т\.\s?[епдч]\.|и\s+др\.)(?=[)\]»,;:])", lambda m: sub(m), out)
    return out, spans


def _restore(text: str, spans: list[str]) -> str:
    for _ in range(3):  # a protected span can hold another (an abbreviation next to a URL)
        new = re.sub(r"\x00(\d+)\x01", lambda m: spans[int(m.group(1))], text)
        if new == text:
            break
        text = new
    return text


def split(text: str) -> list[Sent]:
    """Lines, then sentences. Each sentence keeps its own end punctuation."""
    out: list[Sent] = []
    for li, raw in enumerate((text or "").split("\n")):
        if not raw.strip():
            continue
        prot, spans = _protect(raw)
        prot = _GLUE_RE.sub(r"\1 ", prot)  # «варианты.Могу» → «варианты. Могу»
        is_list = bool(_LIST_RE.match(prot))
        start = 0
        marker = _LIST_RE.match(prot)
        if marker:  # the list marker belongs to the first sentence of the line
            start = 0
        pieces = []
        for m in re.finditer(r"[.!?…]+[»\")\]]*(?=\s|$)", prot):
            if marker and m.end() <= marker.end():
                continue  # «1. » is markup, not a sentence end
            pieces.append(prot[start:m.end()])
            start = m.end()
        if prot[start:].strip():
            pieces.append(prot[start:])
        for p in pieces:
            s = _restore(p, spans).strip()
            if s:
                out.append(Sent(s, li, is_list))
    return out


def join(sents: list[Sent]) -> str:
    lines: dict[int, list[str]] = {}
    order: list[int] = []
    for s in sents:
        if s.line not in lines:
            lines[s.line] = []
            order.append(s.line)
        lines[s.line].append(s.text)
    return "\n".join(" ".join(lines[i]) for i in order)


def norm(s: str) -> str:
    """Normalised comparison form: lower case, ё = е, words only, list markup and the «Я» of «Я передал» gone."""
    t = _LIST_RE.sub("", s or "").lower().replace("ё", "е")
    return " ".join(_WORD_RE.findall(t))


def near_dup(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    short, long_ = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(short) >= 25 and short in long_:
        return True
    wa, wb = set(na.split()), set(nb.split())
    if min(len(wa), len(wb)) < 5:
        return False
    return len(wa & wb) / min(len(wa), len(wb)) >= 0.8 and len(wa & wb) / max(len(wa), len(wb)) >= 0.6


def _balance(s: str) -> str:
    """Close or strip unbalanced «», () and "" inside one sentence (URLs and e-mails stay as they are)."""
    prot, spans = _protect(s)
    for op, cl in (("«", "»"), ("(", ")")):
        depth, out = 0, []
        for ch in prot:
            if ch == op:
                depth += 1
            elif ch == cl:
                if depth == 0:
                    continue  # a stray closing mark
                depth -= 1
            out.append(ch)
        prot = "".join(out)
        if depth:
            m = _END_RE.search(prot)
            body, tail = (prot[:m.start()], prot[m.start():]) if m else (prot, "")
            body = body.rstrip()
            if body.endswith(op):  # an opening mark with nothing after it
                body = body[:-1].rstrip()
                depth -= 1
            prot = body + cl * depth + tail
    if prot.count('"') % 2:
        i = prot.rfind('"')
        prot = prot[:i] + prot[i + 1:]
    prot = re.sub(r"\(\s*\)|«\s*»", "", prot)
    return _restore(re.sub(r"[ \t]{2,}", " ", prot).strip(), spans)


_PACK_RE = re.compile(r"(,\s*)?\bпакет\w*\s+на\s+(\d+)\s+[A-Za-zА-Яа-яЁё]+", re.IGNORECASE)


_SIZE_RE = re.compile(r"\bна\s+(\d+)\s+(?:пк|компьютер|пользоват|узл|мест|устройств|ящик|лиценз)", re.IGNORECASE)


def dedupe_pack(s: str) -> str:
    """One pack note per size in a sentence: «…, пакет на 50 ПК, пакет на 50 пользователей, …» keeps the first, and
    «… на 50 ПК, пакет на 50 пользователей» drops the pack note (the name already says the size)."""
    seen: set[str] = {m.group(1) for m in _SIZE_RE.finditer(s) if not re.search(
        r"пакет\w*\s+$", s[max(0, m.start() - 12):m.start()], re.IGNORECASE)}

    def sub(m: re.Match) -> str:
        if m.group(2) in seen:
            return ""
        seen.add(m.group(2))
        return m.group(0)
    return _PACK_RE.sub(sub, s)


def _finish_sentence(s: str) -> str:
    s = dedupe_pack(s.strip())
    if not s:
        return s
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = re.sub(r"^[,.;:\s]+", "", s)
    if s and s[0].islower() and not _LIST_RE.match(s) and not re.match(r"[a-z]+[A-Z]|\w+://", s):
        s = s[0].upper() + s[1:]
    return s


_EQUAL_RANGE_RE = re.compile(r"(?<![\d.,])(\d{1,3})\s*[–-]\s*\1(?![\d.,])\s*(раб(?:очих|\.)?\s*дн(?:ей|я|ь|\.)?)", re.IGNORECASE)


def _equal_range(text: str) -> str:
    """Wave 13, item 5: a range with equal ends («срок 5–5 раб. дн.») is one number («5 рабочих дней»)."""
    def one(m: re.Match) -> str:
        n = int(m.group(1))
        word = "рабочий день" if n % 10 == 1 and n % 100 != 11 else \
            "рабочих дня" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "рабочих дней"
        return f"{n} {word}"
    return _EQUAL_RANGE_RE.sub(one, text)


def clean_sents(sents: list[Sent], dropped_before: set[int] | None = None) -> list[Sent]:
    """Dedupe, fix glue and brackets, drop orphan pronoun sentences. dropped_before = positions (in `sents`)
    whose predecessor was cut by the caller."""
    dropped_before = dropped_before or set()
    out: list[Sent] = []
    prev_dropped = False
    for i, s in enumerate(sents):
        orphan = (i in dropped_before or prev_dropped) and bool(_PRONOUN_RE.match(_LIST_RE.sub("", s.text)))
        if orphan or any(near_dup(s.text, o.text) for o in out):
            prev_dropped = True
            continue
        t = _equal_range(_finish_sentence(_balance(s.text)))
        if not norm(t):
            prev_dropped = True
            continue
        out.append(Sent(t, s.line, s.list_item))
        prev_dropped = False
    # a pronoun sentence that opens the answer has no antecedent at all («Он свяжется с вами»)
    while out and re.match(r"^\W*(?:он|она|они|его|её|ее|их|ему|им)\b", out[0].text, re.IGNORECASE):
        out.pop(0)
    return out


def drop_sentences(text: str, pred: Callable[[str], bool], keep_if_empty: bool = True) -> str:
    """Delete the sentences where pred(sentence) is true; an orphan pronoun sentence after a cut goes too.
    Returns the original text when every sentence would go (keep_if_empty), else an empty string."""
    sents = split(text)
    kept: list[Sent] = []
    after_cut: set[int] = set()
    cut = False
    for s in sents:
        if pred(s.text):
            cut = True
            continue
        if cut:
            after_cut.add(len(kept))
        kept.append(s)
        cut = False
    res = join(clean_sents(kept, after_cut))
    return res if res.strip() or not keep_if_empty else (text or "").strip()


_TIME_PROMISE_RE = re.compile(r"\b(?:до|к|в|после|с)\s+\d{1,2}[:.]\d{2}\b|\b\d{1,2}[:.]\d{2}\b|"
                              r"\b(?:сегодня|завтра|послезавтра)\b|\bв\s+течени\w+\s+(?:\d+|часа|дня)\s*\w*", re.I)


def drop_unsourced_times(text: str, allowed: str) -> str:
    """Wave 14 (batch 2 E): a sentence of a manager's draft with a time or a date («ответим до 18:00», «завтра») stays
    only when the dialog or the knowledge base holds that time or date (the `allowed` text). The copilot must never
    invent a promise."""
    low = (allowed or "").lower()

    def unsourced(sent: str) -> bool:
        hits = [m.group(0).lower() for m in _TIME_PROMISE_RE.finditer(sent)]
        return bool(hits) and not all(h in low or re.sub(r"^(?:до|к|в|после|с)\s+", "", h) in low for h in hits)
    return drop_sentences(text, unsourced)


_GREET_ONLY_RE =re.compile(r"^\W*(?:здравствуйте|добрый\s+(?:день|вечер)|доброе\s+утро|привет)\W*$", re.I)
# «1 Помочь … 3 Какую позицию»: list digits glued to words, with no marker punctuation (a broken numbered list)
_NUM_FRAG_RE = re.compile(r"(?<![\w.,/-])\d{1,2}\s+[А-ЯЁ][а-яё]{2,}")


def scrub_fragments(text: str) -> str:
    """Wave 14 (R05): the text of a fallback path never shows a stray greeting inside the answer («Такого вендора нет.
    Добрый день. Передал оператору») or a numbered fragment («1 Помочь … 3 Какую позицию»). The first sentence may
    be a greeting; a greeting alone as the whole text stays. Nothing else changes."""
    sents = split(text)
    if len(sents) < 2:
        return text
    keep: list[Sent] = []
    for i, s in enumerate(sents):
        if i > 0 and _GREET_ONLY_RE.match(s.text):
            continue
        if not s.list_item and len(_NUM_FRAG_RE.findall(s.text)) >= 2 and not re.search(r"[:;]", s.text):
            continue
        keep.append(s)
    if len(keep) == len(sents) or not keep:
        return text
    return join(clean_sents(keep))


_VARIANTS_HEAD_RE = re.compile(r"(?:два|три|2|3)\s+(?:\w+\s+){0,2}вариант\w*[^.?!\n]*:\s*$", re.IGNORECASE)
_ITEM_RE = re.compile(r"^\s*(?:[•\-–—*]|\d+[.)])\s*(.*)$")
_EMPTY_DASH_RE = re.compile(r"\s+[—–-]\s*([,.;:])")


def fix_variant_list(text: str, names: list[str]) -> str:
    """Wave 16 (R06 C2): a list header «Два варианта:» needs a full list. When the money guard cut an item (a price
    sentence) or the model stopped after «1.», the list is rebuilt by code from the card names; a dash left in front
    of a cut price («на 50 ПК —, закрывает») goes. With no cards a bare header becomes a plain sentence."""
    text = _EMPTY_DASH_RE.sub(r"\1", text or "")
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        if not _VARIANTS_HEAD_RE.search(ln.strip()):
            continue
        j = i + 1
        items = []
        while j < len(lines) and _ITEM_RE.match(lines[j]):
            items.append(_ITEM_RE.match(lines[j]).group(1).strip())
            j += 1
        full = [x for x in items if len(re.sub(r"\W", "", x)) >= 8]
        if len(names) >= 2 and len(full) < len(names):
            rebuilt = [f"{k}. {n}" for k, n in enumerate(names, 1)]
            return "\n".join(lines[:i + 1] + rebuilt + lines[j:])
        if not names and not full:
            head = re.sub(r":\s*$", ".", lines[i].rstrip())
            return "\n".join(lines[:i] + [head] + lines[j:])
        break
    # a header and its list on one line: «Два варианта: 1.» (the list stops after the number)
    m = re.search(r"((?:два|три|2|3)\s+(?:\w+\s+){0,2}вариант\w*[^.?!\n]*):\s*(?:\d+[.)]\s*)?$", text.rstrip(),
                  re.IGNORECASE)
    if m and len(names) >= 2:
        return text[:m.end(1)] + ":\n" + "\n".join(f"{k}. {n}" for k, n in enumerate(names, 1))
    return text


def clean(text: str) -> str:
    return join(clean_sents(split(text)))


def compose(base: str, add: Iterable[str | None] = (), *, closing: str | None = None,
            closing_like: Iterable[str] = (), drop: Callable[[str], bool] | None = None,
            add_sep: str = "\n") -> str:
    """The final text: the model's text minus `drop` sentences, plus the code sentences `add` (each on its own line
    unless add_sep=" "), minus duplicates, plus exactly one closing line at the end.

    closing_like: other closing sentences (operator offers, hand-off lines) that must not stay in the body when the
    closing line is set: only the closing line ends the answer."""
    body = drop_sentences(base or "", drop) if drop else (base or "")
    pieces = [p.strip() for p in [body, *add] if p and p.strip()]
    text = ("\n" if add_sep == "\n" else " ").join(pieces)
    sents = clean_sents(split(text))
    if closing:
        other = [x.text for c in [*closing_like, closing] if c for x in split(c)]
        sents = [s for s in sents if not any(near_dup(s.text, o) for o in other)]
        res = join(clean_sents(sents))
        return (res + "\n" + clean(closing)).strip() if res.strip() else clean(closing)
    return join(sents)


COMPARE_DETAIL_RE = re.compile(r"срок|единиц|поставк|электронн|платформ|диапазон|за\s+единицу|за\s+пакет|итого|"
                               r"в\s+реестр|российск\w*\s+вендор|тип\s+лиценз|₽|руб\.|\bпакет\w*\s+(?:ровно\s+)?на\s+\d|"
                               r"\{\{(?:price|total):", re.IGNORECASE)


def short_for_compare(text: str, keep: int = 2, protect: Iterable[str | None] = ()) -> str:
    """The text next to a compare block: the table holds the facts, so the model's text keeps at most `keep`
    sentences (the lead sentence always, then those that do not repeat a table row: term, unit, delivery, platform,
    price, total) and its last question.
    Sentences written by code (`protect`: fit lines, mismatch, bundle, hand-off lines) always stay."""
    sents = split(text or "")
    if not sents:
        return text
    guard = [x.text for p in protect if p for x in split(p)]
    last_q = sents[-1] if sents[-1].text.rstrip().endswith("?") else None
    out, n = [], 0
    for i, x in enumerate(sents):
        if i == 0 and x is not last_q:  # the lead sentence that names the variants always stays
            out.append(x)
            n += 1
        elif x is last_q or any(near_dup(x.text, o) for o in guard):
            out.append(x)
        elif not COMPARE_DETAIL_RE.search(x.text) and n < keep:
            out.append(x)
            n += 1
    if not out:
        out = sents[:1]
    return join(clean_sents(out)) or text


# ---------------------------------------------------------------- checks used by the property tests and the loop

GLUE_CHECK_RE = re.compile(r"[a-zа-яё0-9»)][.!?][А-ЯA-ZЁ]")


def defects(text: str) -> list[str]:
    """Text defects that must never reach the client (for tests and a last guard)."""
    errs = []
    prot, _ = _protect(text or "")
    if GLUE_CHECK_RE.search(prot):
        errs.append("glued sentence")
    if prot.count("«") != prot.count("»"):
        errs.append("unbalanced «»")
    sents = [s.text for s in split(text)]
    for i, a in enumerate(sents):
        for b in sents[i + 1:]:
            if near_dup(a, b):
                errs.append(f"duplicate: {a[:40]}")
    if sents and re.match(r"^\W*(?:он|она|они|его|её|ее|их)\b", sents[0], re.IGNORECASE):
        errs.append("orphan pronoun at start")
    return errs


# ---------------------------------------------------------------- batch 2, D: final text defects

_MASK_PAIR_RE = [(re.compile(r"\bИНН\s*[:№]?\s*\[инн\]", re.I), "ваш ИНН"), (re.compile(r"\bКПП\s*[:№]?\s*\[кпп\]", re.I), "ваш КПП"),
                 (re.compile(r"\bОГРН\s*[:№]?\s*\[огрн\]", re.I), "ваш ОГРН"), (re.compile(r"«\s*\[компания\]\s*»"), "ваша компания")]
_MASK_WORD = {"компания": "ваша компания", "инн": "ваш ИНН", "кпп": "ваш КПП", "огрн": "ваш ОГРН"}
_MASK_RE = re.compile(r"\[(?:компания|инн|кпп|огрн|тел|телефон|email|e-mail|почта|адрес|паспорт|имя|фио|номер|карта|счёт|"
                      r"счет|снилс|банк|бик|р/с|к/с|[а-яё/ -]{2,15})\]", re.IGNORECASE)


def unmask(text: str) -> str:
    """The masking placeholders of app/agent/pii.py («[компания]», «ИНН [инн]») never reach the client: the
    requisites words become neutral words («ваша компания», «ваш ИНН»); a sentence with any other placeholder
    («[email]», «[паспорт]») is cut."""
    if not text or "[" not in text:
        return text
    out = text
    for rx, word in _MASK_PAIR_RE:
        out = rx.sub(word, out)
    out = re.sub(r"\[(компания|инн|кпп|огрн)\]", lambda m: _MASK_WORD[m.group(1).lower()], out, flags=re.I)
    if _MASK_RE.search(out):
        out = drop_sentences(out, lambda x: bool(_MASK_RE.search(x)), keep_if_empty=False)
    return out


_ORPHAN_RE = re.compile(r"^(\W*)(Он|Она)(\s+(?:свяж\w+|ответ\w+|перезвон\w+|напиш\w+|подготов\w+|уточн\w+))")
_SUBJECT_RE = re.compile(r"менеджер|оператор|специалист|коллег|manager|operator", re.IGNORECASE)


def fix_orphan_subject(text: str) -> str:
    """«Он свяжется с вами» with no person named before it: «Менеджер свяжется с вами»."""
    sents = split(text)
    if not sents:
        return text
    changed = False
    for i, st in enumerate(sents):
        m = _ORPHAN_RE.match(st.text)
        if m and not any(_SUBJECT_RE.search(p.text) for p in sents[:i]):
            sents[i] = Sent(_ORPHAN_RE.sub(lambda mm: mm.group(1) + "Менеджер" + mm.group(3), st.text, count=1),
                            st.line, st.list_item)
            changed = True
    return join(sents) if changed else text


_CARD_REF_ANY_RE = re.compile(r"(?:см\.|смотрите|смотри|указан\w*|подробн\w*)\s+(?:\w+\s+){0,2}(?:в\s+)?карточк\w*|"
                              r"в\s+карточк\w*\s+(?:ниже|выше)|карточк\w*\s+ниже", re.IGNORECASE)


def drop_card_ref(text: str, has_cards: bool) -> str:
    """A sentence that points at a card («см. карточку», «в карточке ниже») is cut when the answer has no card."""
    if has_cards or not text or not _CARD_REF_ANY_RE.search(text):
        return text
    return drop_sentences(text, lambda x: bool(_CARD_REF_ANY_RE.search(x)))


# ---------------------------------------------------------------- wave 11, item 6: text defects seen on the stand

_NUM_START_RE = re.compile(r"^(\d{1,2})\s+(?=[A-ZА-ЯЁ«])")


def fix_list_numbers(text: str) -> str:
    """A list written as «1 Точного ответа нет. 2 По карточке …» (no dot, no line break) becomes «1. …\n2. …»; a lone
    «1 » before a capital word at the start of the answer («1 КриптоПро CSP подходит») goes."""
    sents = split(text or "")
    if not sents:
        return text
    nums = [(_NUM_START_RE.match(s.text).group(1) if _NUM_START_RE.match(s.text) else None) for s in sents]
    seq = [i for i, n in enumerate(nums) if n]
    if len(seq) >= 2 and [int(nums[i]) for i in seq] == list(range(1, len(seq) + 1)):
        out = []
        for i, s in enumerate(sents):
            if nums[i]:
                out.append(Sent(_NUM_START_RE.sub(lambda m: m.group(1) + ". ", s.text, count=1), 1000 + i, True))
            else:
                out.append(Sent(s.text, (1000 + max(j for j in seq if j < i)) if any(j < i for j in seq) else s.line,
                                s.list_item))
        return join(out)
    if len(seq) == 1 and nums[seq[0]] == "1":  # a lone «1 Dr.Web …» anywhere: a list of one, the number goes
        i = seq[0]
        sents[i] = Sent(_NUM_START_RE.sub("", sents[i].text, count=1), sents[i].line, sents[i].list_item)
        return join(sents)
    return text


_HANDOFF_SENT_RE = re.compile(r"^\W*(?:я\s+)?переда(?:л|м|ю)\w*\s+(?:\w+\s+){0,3}(?:менеджер|оператор|специалист)",
                              re.IGNORECASE)


def one_handoff(text: str) -> str:
    """At most one «Передал … менеджеру / оператору» sentence: the last one stays (the closing line)."""
    sents = split(text or "")
    idx = [i for i, s in enumerate(sents) if _HANDOFF_SENT_RE.match(_LIST_RE.sub("", s.text))]
    if len(idx) < 2:
        return text
    drop = set(idx[:-1])
    return join([s for i, s in enumerate(sents) if i not in drop])


_ENTITY_RE = re.compile(r"&(?:quot|amp|apos|lt|gt|nbsp|laquo|raquo|ndash|mdash|#\d{1,5}|#x[0-9a-fA-F]{1,4});")


def unescape(text: str) -> str:
    """HTML entities of the feed («&quot;», «&amp;») never reach the client."""
    if not text or "&" not in text:
        return text
    import html  # noqa: PLC0415
    return _ENTITY_RE.sub(lambda m: html.unescape(m.group(0)), text)


# ---------------------------------------------------------------- the close of a knowledge-base answer (wave 12, item 8)
# The owner: a how-to question (key, documents, order status) is closed by the answer itself. It ends with a statement
# and the operator offer, never with a clarifying question, unless the question picks a product or asks for data that
# the answer needs (licence count, OS, edition, term, order number, ИНН).
KB_OPERATOR_LINE = "Если вопрос не решён, нажмите «Позвать оператора»: менеджер ответит здесь, в этом чате."
KB_OPERATOR_LINE_EN = "If this does not solve it, press «Позвать оператора»: a manager will answer here."
_KB_KEEP_Q_RE = re.compile(
    r"сколько\s+(?:\w+\s+){0,2}(?:лицензи|пользовател|устройств|компьютер|мест|узл|сервер|ящик)|"
    r"как(?:ой|ая|ую|ие|их)\s+(?:\w+\s+)?(?:продукт|программ|лицензи|редакци|верси|срок|ос\b|операционн|тариф|план)|"
    r"на\s+какой\s+срок|windows\s+или|или\s+(?:linux|macos|windows)|нов\w+\s+(?:лицензи\w*\s+)?или\s+продлени|"
    r"нужн\w*\s+(?:\w+\s+){0,2}лицензи|рабоч\w+\s+мест|пользовател|устройств|"
    r"номер\w*\s+(?:вашего\s+)?заказ|\bинн\b|реквизит",
    re.IGNORECASE)
# a question about a past order («какой продукт был в заказе?») picks nothing: the answer closes with a statement
_KB_PAST_Q_RE = re.compile(r"куплен\w*|купил\w*|был\w*\s+(?:\w+\s+)?в\s+заказ|в\s+заказе|покупал\w*|приобретал\w*|заказывал\w*",
                           re.IGNORECASE)
# an instruction that got a stray «?» («Напишите менеджеру … «Вопросы по заказу»?»): a statement, not a question
_KB_ORDER_RE = re.compile(r"^\W*(?:если\s+[^,]+,\s*)?(?:напишите|обратитесь|откройте|нажмите|зайдите|перейдите|"
                          r"укажите|проверьте|отправьте|свяжитесь)\b", re.IGNORECASE)
_KB_ASK_WORD_RE = re.compile(r"\b(?:ли|как\w*|что|чем|сколько|когда|где|котор\w*|почему|зачем|чей|чья)\b|"
                             r"\b(?:вы|вам|вас)\s+\w+\s*\?", re.IGNORECASE)
_KB_OPERATOR_RE = re.compile(r"позвать\s+оператора|call\s+an?\s+operator", re.IGNORECASE)


def close_kb(text: str, lang: str = "ru") -> str:
    """The close of a knowledge-base answer to a how-to question. A trailing question that picks a product or asks for
    needed data stays, and then nothing changes. Otherwise: an instruction with a stray «?» becomes a statement, a
    needless clarifying question at the end is dropped, and the operator line closes the answer (once)."""
    sents = split(text)
    if not sents:
        return text
    if sents[-1].text.rstrip().endswith("?") and _KB_KEEP_Q_RE.search(sents[-1].text) and \
            not _KB_PAST_Q_RE.search(sents[-1].text):
        return text
    while sents and sents[-1].text.rstrip().endswith("?"):
        last = sents[-1].text.rstrip()
        if _KB_ORDER_RE.search(last) and not _KB_ASK_WORD_RE.search(last):
            sents[-1] = Sent(last[:-1].rstrip() + ".", sents[-1].line, sents[-1].list_item)
            break
        if len(sents) == 1:
            return text  # the question is the whole answer: no statement to keep
        sents = sents[:-1]
    out = clean(join(sents))
    if not _KB_OPERATOR_RE.search(out):
        out = f"{out} {KB_OPERATOR_LINE_EN if lang == 'en' else KB_OPERATOR_LINE}".strip()
    return out


# ---------------------------------------------------------------- VAT statements (wave 12, item D)
# The shop rule (KB entry price_vat, store.softline.ru/delivery_info/): catalog prices are final and include VAT. A
# sentence that says a price is without VAT or that VAT comes on top is false; the only source for a VAT statement is
# that entry. «может не облагаться НДС» (the registry exception of the entry) is allowed.
VAT_BAD_RE = re.compile(
    r"без\s+(?:уч[её]та\s+)?ндс|плюс\s+ндс|\+\s*ндс|ндс\s+сверху|сверху\s+(?:\w+\s+){0,2}ндс|"
    r"ндс\s+(?:в\s+(?:цену|стоимость)\s+)?не\s+включ|не\s+включа\w*\s+(?:в\s+себя\s+)?ндс|"
    r"(?:добав|начисл|прибав)\w*\s+(?:\w+\s+){0,2}ндс|ндс\s+(?:\w+\s+)?(?:добав|начисл|прибав)\w*|"
    r"excl\w*\s+(?:of\s+)?vat|vat\s+(?:is\s+)?not\s+included|plus\s+vat|vat\s+on\s+top|without\s+vat",
    re.IGNORECASE)


def vat_violations(text: str) -> list[str]:
    """The sentences of text that contradict the shop's VAT rule («Цена указана без НДС», «НДС сверху»)."""
    return [s.text for s in split(text or "") if VAT_BAD_RE.search(s.text.replace("ё", "е"))]


def cut_vat(text: str, entry_text: str | None = None) -> str:
    """Drop the VAT sentences that contradict the rule. With entry_text (the answer of KB entry price_vat), its first
    sentence takes their place once, before a trailing question."""
    bad = vat_violations(text)
    if not bad:
        return text
    out = drop_sentences(text, lambda s: s in bad, keep_if_empty=False)
    rule = split(" ".join((entry_text or "").split()))
    if rule and rule[0].text not in out:
        sents = split(out)
        if sents and sents[-1].text.rstrip().endswith("?"):
            out = join(sents[:-1] + [Sent(rule[0].text, sents[-1].line, False), sents[-1]])
        else:
            out = f"{out} {rule[0].text}".strip()
    return clean(out)
