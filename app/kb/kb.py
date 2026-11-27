"""Knowledge base search over entries.yaml (SQLite FTS5) and the log of unanswered questions.

FTS5 finds candidates with Russian prefix match. The final score is a coverage score:
the IDF share of the query terms found in the question forms (weight 1.0) or only in
the answer text (weight 0.3). The score is in 0..1, so one threshold works for all queries.

Fallback: the help pages in app/kb/pages are cut into chunks and indexed in a second
FTS5 table. A chunk gets the same kind of coverage score, times PAGE_WEIGHT. A chunk
passes only when the query also hits its title or heading, so a product question that
shares one common word with a page does not get a page hit. Curated entries always come
first in the result.
"""
from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

ENTRIES_PATH = Path(__file__).with_name("entries.yaml")
PAGES_DIR = Path(__file__).with_name("pages")
DEFAULT_DB = "var/dialogs.sqlite"
DEFAULT_THRESHOLD = 0.3
ANSWER_WEIGHT = 0.3
UNKNOWN_IDF = 1.0

# Page fallback. A page chunk score is coverage * PAGE_WEIGHT, so a chunk scores below
# an entry with the same coverage.
PAGE_WEIGHT = 0.65
PAGE_THRESHOLD = 0.35
# A term found only in the chunk body counts less than a term in its title or heading.
PAGE_BODY_WEIGHT = 0.8
# A chunk must match at least PAGE_MIN_TERMS query terms. With no term in its title or
# heading, it must match PAGE_MIN_TERMS_NO_HEAD terms.
PAGE_MIN_TERMS = 2
PAGE_MIN_TERMS_NO_HEAD = 3
# Words of almost every purchase question. A page match ignores them: they do not add to
# the score and do not count as a matched term. So «купить лицензию Microsoft» does not
# open the page about subscription renewal.
PAGE_GENERIC = ("приобр", "куп", "лиценз", "подписк", "microsoft", "срок", "верси", "продукт",
                "программ", "организац", "интерес")
# Another Softline service (Softline Подписки, subs.softline.com) answers only when the client names it; otherwise
# its entries and pages score OTHER_SERVICE_WEIGHT times lower, so a Store entry about the order, key, documents or
# cabinet ranks first.
SERVICE_NAMED = {"subscriptions": re.compile(r"подписк|softline\s*подпис|подписк\w*\s+softline|сервис\w*\s+подпис|subs\.softline|"
                                             r"панел\w*\s+управлени\w*\s+клиент|биллинг|облачн\w*\s+подпис", re.I)}
OTHER_SERVICE_WEIGHT = 0.5
CHUNK_MIN = 300
CHUNK_MAX = 900
QUOTE_MAX = 350

STOPWORDS = set(
    """
    а и в во на не ни но по под при для до от из у к ко с со о об обо за над же ли бы то это
    как так что чтобы где когда какой какая какие какую каким каком кто чем чего ему его ее её их
    я мы вы ты он она они мне меня нам нас вам вас вами тебе себя свой свою наш наша наше наши ваш
    ваша ваше ваши мой моя мое моё мои есть был была были быть будет будут будите будете
    можно можете может могу могли могли бы нужно нужна нужен нужны надо
    здравствуйте добрый день доброе утро вечер привет спасибо пожалуйста подскажите подскажи
    прошу просим уточните скажите хотел хотела хотели хочу хотим
    еще ещё уже только тоже также очень просто вот этот эта эти тот та те там тут здесь
    сейчас ли или либо да нет все всё всех весь вся
    сколько стоит стоят стоимость цена цену почту почта почте мейл email пк компьютер компьютера
    компьютеров сотрудник сотрудника сотрудников шт штук
    без про один одна одно одного одной одним одном одну
    работа работы работу работе работает работаете работают работать подойдет подойдёт подходит
    напиши напишите
    """.split()
)

# Short client words → words used in the entries.
SYNONYMS = {
    "кп": ["коммерческ", "предложен"],
    "физлиц": ["физическ"],
    "физ": ["физическ"],
    "юрлиц": ["юридическ"],
    "юр": ["юридическ"],
    "частн": ["физическ"],
    "домашн": ["дом"],
    "дома": ["домашн"],
    "безнал": ["банковск"],
    "триал": ["пробн"],
    "демо": ["пробн"],
    "фз": ["госзакупк"],
    "бюджетн": ["госзакупк"],
    "госконтракт": ["госзакупк"],
    "тендер": ["госзакупк"],
    "маркетплейс": ["перепродаж"],
    "перепродаж": ["маркетплейс"],
    "ключ": ["лицензи"],
}

SUFFIXES = sorted(
    """
    иями ями ами ость ости ого его ому ему ыми ими ой ей ий ый ая яя ое ее ые ие ую юю ом ем ам ям
    ах ях ов ев ешь ете ишь ите ет ит ут ют ат ят ать ять ить еть уть ться тся ла ло ли ал ял ил
    ия ья ие ье ию ью а я о е ы и у ю ь й
    """.split(),
    key=len,
    reverse=True,
)


def _stem(word: str) -> str:
    """Cut one common Russian ending; keep at least 3 letters."""
    if not re.search("[а-я]", word):
        return word
    for suf in SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            return word[: -len(suf)]
    return word


def _words(text: str) -> list[str]:
    text = text.lower().replace("ё", "е")
    return re.findall(r"[a-zа-я0-9]+", text)


def _terms(text: str) -> list[str]:
    """Query terms: stems of the non-stop words, plus synonyms, no repeats."""
    out: list[str] = []
    for w in _words(text):
        if w in STOPWORDS or len(w) < 2 or w.isdigit():
            continue
        s = _stem(w)
        for t in [s, *SYNONYMS.get(s, []), *SYNONYMS.get(w, [])]:
            if t not in out:
                out.append(t)
    return out


_NOISE = re.compile(r"[①②③④⑤⑥⑦⑧⑨➀➁➂➃»«*`>]|\u200b")


def _clean_line(line: str) -> str:
    """Strip markdown marks from one line and end it with a sentence mark."""
    line = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line)
    line = _NOISE.sub(lambda m: "" if m.group() not in "«»" else m.group(), line)
    line = re.sub(r"\s+", " ", line).strip()
    if line.endswith(";"):
        line = line[:-1] + "."
    if line and line[-1] not in ".!?:…":
        line += "."
    return line


def _hit(term: str, words: list[str]) -> bool:
    """Prefix match with a short tail, so a short stem does not match a long other word."""
    tail = 3 if len(term) <= 4 else 6
    return any(w.startswith(term) and len(w) - len(term) <= tail for w in words)


def _sentences(text: str) -> list[str]:
    # A split needs a capital letter or a digit after the mark, so «физ. лиц» stays whole.
    return [s for s in re.split(r"(?<=[.!?…])\s+(?=[A-ZА-ЯЁ«\"(0-9])", text) if s]


# ---------- two-part questions (wave 12, item 8)
# A part boundary: a sentence end, a «;», or a joiner word that opens a second ask («И ещё …», «, а также …»).
_PART_SPLIT_RE = re.compile(
    r"(?<=[.!?;])\s+|\n+|[,;]?\s+(?=(?:и\s+|а\s+)?(?:ещ[её]|также|кроме\s+того|плюс\s+к\s+этому)\b)|"
    r",\s+(?=(?:а\s+|и\s+)?(?:где|когда|куда|сколько|можно\s+ли|почему|как)\b)|"
    r"\s+и\s+(?=(?:где|когда|куда|сколько|как)\b)", re.I)
# Min. coverage score of the best entry of one part, so a greeting or a product phrase never makes a part.
PART_SCORE = 0.5
PART_MIN_TERMS = 2
# Max. sentences of one entry in a composed answer to a two-part question.
PART_SENTS = 2


def split_parts(text: str) -> list[str]:
    """The separate asks of one message, in order: sentence parts with 2+ search terms. [] or [one] = one ask."""
    t = " ".join((text or "").split())
    parts = [p.strip(" ,;.") for p in _PART_SPLIT_RE.split(t) if p and p.strip(" ,;.")]
    return [p for p in parts if len(_terms(p)) >= PART_MIN_TERMS]


def compose_parts(hits: list) -> str:
    """One answer to a two-part question: the first PART_SENTS sentences of the entry of each part, part by part, so
    every part has its own sentences. hits = KBHit objects or dicts with «answer» and «part»."""
    out: list[str] = []
    for h in sorted(hits, key=lambda x: _get(x, "part") or 0):
        body = " ".join(str(_get(h, "answer") or _get(h, "text") or "").split())
        all_s = _sentences(body)
        sents = all_s[:PART_SENTS]
        # the cabinet path («lk.softline.ru → …», a section in «») is the answer of a post-purchase part: keep it
        path = next((x for x in all_s if re.search(r"lk\.softline\.ru|subs\.softline\.com|→", x)), None)
        if path and path not in sents:
            sents.append(path)
        out.append(" ".join(sents) if sents else body[:400])
    return " ".join(x for x in out if x).strip()


# ---------- a short question about the page product (wave 12, item R)
NO_CARD_LINE = "Этого в карточке товара нет: точный ответ даст оператор, нажмите «Позвать оператора»."
RULE_SECTIONS = ("Правила лицензирования", "Доставка", "Кому доступно", "Вопросы", "Характеристики")
# words of the product name and of every question: they never count as a match
_RULE_GENERIC = {"лицен", "прода", "купит", "цена", "стоит", "товар", "продук", "прогр", "верси"}


def page_rule_snippet(page, question: str) -> dict | None:
    """The page paragraph (licensing rules, delivery, buyer, FAQ, specs) that answers question: 2+ shared content
    stems that are not words of the product title. None when no paragraph qualifies."""
    from app.pages.snippets import _query_stems, _sections, stems  # noqa: PLC0415
    try:
        sections = _sections(page)
    except Exception:  # noqa: BLE001  a broken page never breaks the turn
        return None
    def p4(xs: set[str]) -> set[str]:  # 4-letter stems: «ядрам» and «ядро» meet
        return {x[:4] for x in xs if len(x) >= 3 or x.isdigit()}
    title = p4(stems(getattr(page, "title", "") or ""))
    q = p4(_query_stems(question)) - title - p4(_RULE_GENERIC)
    best = None
    for section, text, url in sections:
        if section not in RULE_SECTIONS:
            continue
        hit = len(q & (p4(stems(text)) - title))
        if hit >= 2 and (best is None or hit > best[0]):
            best = (hit, section, text, url)
    if best is None:
        return None
    return {"section": best[1], "text": best[2][:600], "url": best[3]}


def _get(h, key: str):
    return h.get(key) if isinstance(h, dict) else getattr(h, key, None)


def _page_chunks(path: Path) -> list[dict]:
    """Cut one page into chunks of about CHUNK_MIN..CHUNK_MAX chars, by headings and paragraphs."""
    raw = path.read_text(encoding="utf-8")
    meta = dict(re.findall(r"<!--\s*(\w+):\s*(.*?)\s*-->", raw))
    url, title = meta.get("url", ""), meta.get("title", path.stem)
    body = re.sub(r"<!--.*?-->", "", raw, flags=re.S)

    # Sections: (heading, [paragraph lines]).
    sections: list[tuple[str, list[str]]] = []
    heading, lines = title, []
    for line in body.splitlines():
        m = re.match(r"^(#{1,6})\s*(.*)$", line)
        if m:
            if lines:
                sections.append((heading, lines))
            heading = m.group(2).strip() or heading
            lines = []
            continue
        if line.strip():
            lines.append(line)
    if lines:
        sections.append((heading, lines))

    chunks: list[dict] = []

    def emit(head: str, parts: list[str]) -> None:
        text = " ".join(parts).strip()
        if len(text) < 40:
            return
        chunks.append({"heading": head, "text": text})

    for head, sec_lines in sections:
        # A list of short link lines (a table of contents) is noise: drop the section.
        short = [
            l for l in sec_lines
            if re.match(r"^\s*-\s", l) and len(l) < 90 and not l.rstrip().endswith((".", ";", ":"))
        ]
        if len(short) >= 5 and len(short) >= 0.7 * len(sec_lines):
            continue
        parts: list[str] = []
        size = 0
        for line in sec_lines:
            clean = _clean_line(line)
            if not clean or clean == ".":
                continue
            if size + len(clean) > CHUNK_MAX and size >= CHUNK_MIN:
                emit(head, parts)
                parts, size = [], 0
            if len(clean) > CHUNK_MAX:  # one very long paragraph: split by sentences
                for sent in _sentences(clean):
                    if size + len(sent) > CHUNK_MAX and parts:
                        emit(head, parts)
                        parts, size = [], 0
                    parts.append(sent)
                    size += len(sent) + 1
                continue
            parts.append(clean)
            size += len(clean) + 1
        emit(head, parts)

    # A short chunk joins its neighbour: a tail joins the chunk before it (same heading),
    # a short head section (often the page intro) joins the chunk after it.
    merged: list[dict] = []
    for c in chunks:
        prev = merged[-1] if merged else None
        if prev and len(c["text"]) + len(prev["text"]) <= CHUNK_MAX + CHUNK_MIN and (
            (prev["heading"] == c["heading"] and len(c["text"]) < CHUNK_MIN)
            or len(prev["text"]) < CHUNK_MIN
        ):
            if prev["heading"] != c["heading"]:
                prev["heading"] = f"{prev['heading']}. {c['heading']}"
            prev["text"] += " " + c["text"]
        else:
            merged.append(c)

    stem = re.sub(r"[^a-z0-9-]", "-", path.stem.lower())
    for n, c in enumerate(merged):
        c.update(id=f"page-{stem}-{n}", stem=path.stem, url=url, title=title)
    return merged


def _quote(text: str, terms: list[str]) -> str:
    """A short quote of the chunk: start at the sentence with the most query terms."""
    sents = _sentences(text)
    if not sents:
        return ""

    def hits(sent: str) -> int:
        ws = _words(sent)
        return sum(1 for t in terms if any(w.startswith(t) for w in ws))

    best = max(range(len(sents)), key=lambda i: (hits(sents[i]), -i))
    # One sentence before the best one often holds the context (a step list start).
    start = best - 1 if best > 0 and hits(sents[best - 1]) and len(sents[best - 1]) < 150 else best
    out = ""
    for sent in sents[start:]:
        nxt = f"{out} {sent}".strip()
        if len(nxt) > QUOTE_MAX:
            break
        out = nxt
    if not out:  # the first sentence alone is too long: cut at a word
        cut = sents[start][: QUOTE_MAX - 1]
        out = cut[: cut.rfind(" ")].rstrip(",;:—- ") + "…"
    return out


@dataclass
class KBHit:
    id: str
    question: str
    answer: str
    source_url: str
    source_title: str
    handoff: bool
    score: float
    kind: str = "entry"  # "entry" = curated answer, "page" = quote from a help page
    service: str = "store"  # store | subscriptions (another Softline service)
    part: int = 0  # 0 = a hit of the whole question; N = the best entry of part N of a two-part question


class KnowledgeBase:
    """Search over the knowledge base entries; log of questions with no answer."""

    def __init__(
        self,
        entries_path: str | Path = ENTRIES_PATH,
        db_path: str | Path = DEFAULT_DB,
        threshold: float = DEFAULT_THRESHOLD,
        pages_dir: str | Path | None = PAGES_DIR,
    ):
        self.entries = yaml.safe_load(Path(entries_path).read_text(encoding="utf-8"))
        self.db_path = Path(db_path)
        self.threshold = threshold
        self._fts = sqlite3.connect(":memory:", check_same_thread=False)
        self._fts.execute(
            "CREATE VIRTUAL TABLE kb USING fts5(id UNINDEXED, forms, answer, "
            "tokenize='unicode61 remove_diacritics 2')"
        )
        self._forms_words: dict[str, list[str]] = {}
        self._answer_words: dict[str, list[str]] = {}
        for e in self.entries:
            forms = " ".join(e["question_forms"]).replace("ё", "е")
            answer = e["answer"].replace("ё", "е")
            self._fts.execute("INSERT INTO kb VALUES (?, ?, ?)", (e["id"], forms, answer))
            self._forms_words[e["id"]] = _words(forms)
            self._answer_words[e["id"]] = _words(answer)
        self._by_id = {e["id"]: e for e in self.entries}
        self._index_pages(pages_dir)

    def _index_pages(self, pages_dir: str | Path | None) -> None:
        """Cut the help pages into chunks and index them in a second FTS5 table."""
        self.chunks: list[dict] = []
        if pages_dir and Path(pages_dir).is_dir():
            for path in sorted(Path(pages_dir).glob("*.md")):
                # A product card copy (<!-- index: no -->) is the source of an entry only: indexing its chunks
                # would answer product questions from the knowledge base instead of the catalog.
                if re.search(r"<!--\s*index:\s*no\s*-->", path.read_text(encoding="utf-8")[:400]):
                    continue
                self.chunks.extend(_page_chunks(path))
        self._fts.execute(
            "CREATE VIRTUAL TABLE pages USING fts5(id UNINDEXED, head, body, "
            "tokenize='unicode61 remove_diacritics 2')"
        )
        self._chunk_by_id = {c["id"]: c for c in self.chunks}
        self._head_words: dict[str, list[str]] = {}
        self._body_words: dict[str, list[str]] = {}
        for c in self.chunks:
            head = f"{c['title']} {c['heading']}".replace("ё", "е")
            body = c["text"].replace("ё", "е")
            self._fts.execute("INSERT INTO pages VALUES (?, ?, ?)", (c["id"], head, body))
            self._head_words[c["id"]] = _words(head)
            self._body_words[c["id"]] = _words(body)

    # --- search -------------------------------------------------------------

    def _df(self, term: str) -> int:
        return sum(
            1
            for i in self._by_id
            if any(w.startswith(term) for w in self._forms_words[i] + self._answer_words[i])
        )

    def _page_df(self, term: str) -> int:
        return sum(
            1
            for i in self._chunk_by_id
            if _hit(term, self._head_words[i] + self._body_words[i])
        )

    def entry(self, eid: str) -> dict | None:
        """One curated entry by id, for code that answers from it in the same turn (price_vat: the only source of a
        VAT statement). Keys: id, answer (one line), source_url, source_title, question_forms."""
        e = self._by_id.get(eid)
        if not e:
            return None
        return {**e, "answer": " ".join(e["answer"].split())}

    def simple_answer(self, question: str, page=None) -> dict:
        """A short licensing or delivery question about the page product («по ядрам или по серверам?», «за сколько
        приходит ключ?»), wave 12 item R. Order: the page's own «Правила лицензирования» / «Доставка» / «Кому доступно»
        paragraph that shares 2+ content stems with the question; else a curated entry with score >= PART_SCORE; else
        the honest line that the card lacks it, with the operator offer.
        Returns {kind: page|kb|none, text, section?, url?, source_id?}."""
        snip = page_rule_snippet(page, question) if page is not None else None
        if snip:
            return {"kind": "page", "text": snip["text"], "section": snip["section"], "url": snip["url"]}
        best = next((h for h in self.search(question, k=3) if h.kind == "entry" and not h.handoff), None)
        if best is not None and best.score >= PART_SCORE:
            sents = _sentences(best.answer)
            return {"kind": "kb", "text": " ".join(sents[:2]) if sents else best.answer[:400],
                    "source_id": f"kb:{best.id}", "url": best.source_url}
        return {"kind": "none", "text": NO_CARD_LINE}

    def search(self, query: str, k: int = 3) -> list[KBHit]:
        """Return up to k hits, best first: curated entries, then page chunks.

        A question of two or more parts («ключ не пришёл. И ещё нужны акт и счёт-фактура»): one search of the whole
        text ranks one topic only. Each part is searched alone; when 2+ parts each have their own strong entry
        (score >= PART_SCORE), those entries come first, in the order of the parts, with KBHit.part = 1, 2, …
        (wave 12, item 8)."""
        hits = self._search_one(query, query)
        parts = split_parts(query)
        if len(parts) < 2:
            return hits[:k]
        per: list[KBHit] = []
        for i, part in enumerate(parts, start=1):
            best = next((h for h in self._search_one(part, query) if h.kind == "entry"), None)
            if best is not None and best.score >= PART_SCORE and best.id not in {h.id for h in per}:
                best.part = i
                per.append(best)
        ids = {h.id for h in per}
        top = next((h for h in hits if h.kind == "entry"), None)
        if len(per) < 2 or (top is not None and top.id not in ids):
            # a context clause («счёт оплатили вчера, сколько ждать ключ?») is no ask of its own: the entry of the
            # whole question must be one of the parts
            for h in per:
                h.part = 0
            return hits[:k]
        return (per + [h for h in hits if h.id not in ids])[:max(k, len(per))]

    def _search_one(self, query: str, full: str) -> list[KBHit]:
        """All hits of one query text, best first. full = the whole client message (it names the service)."""
        terms = _terms(query or "")
        if not terms:
            return []
        match = " OR ".join(f'"{t}"*' for t in terms)
        entries = self._search_entries(terms, match)
        pages = self._search_pages(terms, match)
        named = {sv for sv, rx in SERVICE_NAMED.items() if rx.search(full or "")}
        for h in entries + pages:
            if h.service != "store" and h.service not in named:
                h.score = round(h.score * OTHER_SERVICE_WEIGHT, 4)
        entries = [h for h in entries if h.score >= self.threshold]
        pages = [h for h in pages if h.score >= PAGE_THRESHOLD * 0.5 or h.service == "store"]
        # Best score first; a page score already carries PAGE_WEIGHT, and an entry wins a tie.
        hits = sorted(entries + pages, key=lambda h: (-h.score, h.kind != "entry"))
        # When an entry passes, the top hit is always the best curated entry.
        if entries and hits[0].kind != "entry":
            best = max(entries, key=lambda h: h.score)
            hits.remove(best)
            hits.insert(0, best)
        return hits

    def _search_entries(self, terms: list[str], match: str) -> list[KBHit]:
        rows = self._fts.execute(
            "SELECT id FROM kb WHERE kb MATCH ? ORDER BY bm25(kb, 0, 10.0, 1.0) LIMIT 30",
            (match,),
        ).fetchall()
        if not rows:
            return []
        n = len(self.entries)
        # A term found in no entry (often a product name) counts less, so a
        # product name does not hide a known question; a query of only such
        # terms still scores 0.
        idf = {}
        for t in terms:
            df = self._df(t)
            idf[t] = math.log(1 + n / (1 + df)) if df else UNKNOWN_IDF
        total = sum(idf.values())
        hits: list[KBHit] = []
        for (eid,) in rows:
            got = 0.0
            for t in terms:
                if any(w.startswith(t) for w in self._forms_words[eid]):
                    got += idf[t]
                elif any(w.startswith(t) for w in self._answer_words[eid]):
                    got += ANSWER_WEIGHT * idf[t]
            score = got / total
            if score >= self.threshold:
                e = self._by_id[eid]
                hits.append(
                    KBHit(
                        id=eid,
                        question=e["question_forms"][0],
                        answer=" ".join(e["answer"].split()),
                        source_url=e["source_url"],
                        source_title=e["source_title"],
                        handoff=bool(e.get("handoff", False)),
                        score=round(score, 4),
                        service=e.get("service", "store"),
                    )
                )
        return hits

    def _search_pages(self, terms: list[str], match: str) -> list[KBHit]:
        if not self.chunks:
            return []
        rows = self._fts.execute(
            "SELECT id FROM pages WHERE pages MATCH ? ORDER BY bm25(pages, 0, 5.0, 1.0) LIMIT 30",
            (match,),
        ).fetchall()
        if not rows:
            return []
        terms = [t for t in terms if not t.startswith(PAGE_GENERIC)]
        if not terms:
            return []
        n = len(self.chunks)
        idf = {}
        for t in terms:
            df = self._page_df(t)
            idf[t] = math.log(1 + n / (1 + df)) if df else UNKNOWN_IDF
        total = sum(idf.values())
        hits: list[KBHit] = []
        scored = []
        for (cid,) in rows:
            got, matched, in_head = 0.0, 0, 0
            for t in terms:
                if _hit(t, self._head_words[cid]):
                    got += idf[t]
                    matched += 1
                    in_head += 1
                elif _hit(t, self._body_words[cid]):
                    got += PAGE_BODY_WEIGHT * idf[t]
                    matched += 1
            score = PAGE_WEIGHT * got / total
            # The query must touch the topic of the chunk (its title or heading),
            # or match more terms in the body.
            need = PAGE_MIN_TERMS if in_head else PAGE_MIN_TERMS_NO_HEAD
            if matched < need or score < PAGE_THRESHOLD:
                continue
            scored.append((round(score, 4), in_head, cid))
        # Equal scores: the chunk with more terms in its title or heading goes first.
        # The final sort in search() is stable, so this order stays.
        scored.sort(key=lambda x: (-x[0], -x[1]))
        for score, _, cid in scored:
            c = self._chunk_by_id[cid]
            head = c["heading"]
            if head.startswith(c["title"]):
                head = head[len(c["title"]):].lstrip(". ")
            question = f"{c['title']}: {head}" if head else c["title"]
            hits.append(
                KBHit(
                    id=cid,
                    question=question,
                    answer=_quote(c["text"], terms),
                    source_url=c["url"],
                    source_title=c["title"],
                    handoff=False,
                    score=score,
                    kind="page",
                    service="subscriptions" if "/subscriptions/" in c["url"] else "store",
                )
            )
        return hits

    # --- unanswered log -----------------------------------------------------

    def _db(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path)
        # One shape for the table that app/agent/memory.py also writes in the same database.
        con.execute(
            "CREATE TABLE IF NOT EXISTS unanswered ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, question TEXT NOT NULL, "
            "created_at TEXT, ts REAL)"
        )
        cols = {r[1] for r in con.execute("PRAGMA table_info(unanswered)").fetchall()}
        for col, typ in (("question", "TEXT"), ("created_at", "TEXT"), ("ts", "REAL")):
            if col not in cols:  # an older shape of the table: add the missing column
                con.execute(f"ALTER TABLE unanswered ADD COLUMN {col} {typ}")
        return con

    def log_unanswered(self, dialog_id: str | None, question: str) -> None:
        """Store a question that the knowledge base could not answer."""
        with self._db() as con:
            con.execute(
                "INSERT INTO unanswered (dialog_id, question, created_at, ts) VALUES (?, ?, ?, ?)",
                (dialog_id, question, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 datetime.now(timezone.utc).timestamp()),
            )
        con.close()

    def unanswered(self) -> list[dict]:
        """All logged questions, oldest first."""
        con = self._db()
        try:
            rows = con.execute(
                "SELECT id, dialog_id, question, created_at FROM unanswered ORDER BY id"
            ).fetchall()
        finally:
            con.close()
        return [dict(zip(("id", "dialog_id", "question", "created_at"), r)) for r in rows]
