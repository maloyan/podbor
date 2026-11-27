"""Speculative retrieval before the first model call: code reads the client's message and runs the tools that the
model would call first, in parallel, with the same handlers (so every id lands in `Seen` exactly as a tool result).

The plan is pure (no I/O): `plan_first(...)` returns the tool calls; the loop runs them with `run_tool`, emits each
as a `step` event with `by: "code"`, and puts the calls and results into the first model request as an assistant
tool-call message and tool messages, followed by the note «Найдено кодом до ответа».

Rules (each mirrors the model's own first step in the eval logs, eval/runs/wave4_2026-11-26.jsonl):
- articles, wildcards or store links in the message → lookup_list with the client's quantity;
- a knowledge-base topic (payment, invoice, key, VAT, delivery, cabinet) → kb_search with the client's words;
- a product question about the page product (delivery, licensing, who may buy) → product_page (only when the page
  is already cached: the loop waits at most PREFETCH_PAGE_WAIT_S);
- a named product (a brand word of the catalog vendors or a Latin product word) → catalog_search with the product
  phrase and the quantity; when the top line is the named product and code priced its default pick, a second stage
  prices it (price_offer, or pick_offer with the slots the client named);
- the page product with a price ask and a quantity, and no other product named → price_offer / pick_offer;
- a later turn of a dialog with a known line and a short answer (quantity, term, kind) → pick_offer;
- a need with no product (the need map hits) → the need hits as a code note (no tool: need_variants needs one
  clarifying question first).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.agent.policy import KB_TOPICS, QTY_RE, TENDER_RE, discount_ask, wants_operator

URL_RE = re.compile(r"https?://\S+")
STORE_URL_RE = re.compile(r"https?://(?:www\.)?store\.softline\.ru/\S+", re.IGNORECASE)
PRICE_ASK_RE = re.compile(r"сколько\s+(?:\w+\s+){0,2}сто|стоимост|цен[аыу]\b|какая\s+цена|почём|почем|\bprice\b|"
                          r"how\s+much|\bcost\b|сколько\s+будет", re.IGNORECASE)
PAGE_Q_RE = re.compile(r"доставк|как\s+(?:быстро|скоро)|когда\s+прид|срок\w*\s+(?:постав|получ)|лицензир|"
                       r"по\s+узлам|по\s+пользоват|физ\w*\s*лиц|физическ(?!\w*\s+(?:сервер|машин|хост|узл|устройств|диск))|"
                       r"юр\w*\s*лиц|частн\w+\s+лиц|"
                       r"системн\w+\s+требован|для\s+домашн|можно\s+ли\s+купить\s+(?:эт|данн)", re.IGNORECASE)
KB_EXTRA_RE = re.compile(r"\bндс\b|сч[её]т\w*|оплат|ключ\w*\s|ссылк\w*\s+(?:для\s+)?(?:установк|скачив)|"
                         r"личн\w+\s+кабинет|закрывающ|возврат", re.IGNORECASE)
GREET_RE = re.compile(r"\b(?:здравствуйте|здравствуй|добрый\s+(?:день|вечер|утро)|доброе\s+утро|добрый|привет|"
                      r"hi|hello|hey|dear)\b[!,.]*", re.IGNORECASE)
FILLER_RE = re.compile(
    r"\b(?:подскажите|подскажи|пожалуйста|please|скажите|можно\s+ли|можно|могу\s+ли|могу|у\s+вас|вы|мне|нам|мы|"
    r"нужен|нужна|нужно|нужны|надо|хочу|хотим|хотели\s+бы|интересует|требуется|необходим\w*|"
    r"купить|купит|приобрести|приобретение|приобретения|заказать|закупить|возможно|возможность|"
    r"сколько\s+(?:будет\s+)?стои\w*|сколько\s+будет|сколько|стоимость|стоит|цена|цену|какая|какой|почём|почем|"
    r"лицензи\w*|новая|новую|новой|подписк\w*|бессрочн\w*|продлени\w*|i\s+need|i\s+want|need|want|"
    r"licen[cs]e|new|price|how\s+much|cost|for\s+\d+\s+\w+|year|years|nodes?|users?|"
    r"для\s+(?:юр\.?\s*лиц\w*|физ\.?\s*лиц\w*|организаци\w*|компании|школы|учреждения)|на\s+год|на\s+\d+\s+\w+|"
    r"запрос\w*|кп|коммерческ\w*|предложени\w*|сч[её]т\w*|пришлите|прислать|предостав\w*|не\s+могли|могли|"
    r"дайте|сделайте|сделай|поставь|скидк\w*|рубл\w*|оформ\w*|прошу|сроком|срок\w*|там|то|тот|как|быстро|придёт|"
    r"придет|после|оплат\w*|физическ\w*|частн\w*|лиц\w*|домашн\w*|компьютер\w*|юр\w*|физ\w*|программ\w*|"
    r"товарищи|интересно|вопрос|по\s+поводу|приобретаете|продаёте|продаете|"
    r"шт\w*|штук\w*|вас|ваш\w*|и|а|в|на|по|за|с|со|о|об|ли|же|бы|есть|ещё|еще|этот|эту|это)\b",
    re.IGNORECASE)
TERM_Y_RE = re.compile(r"\bна\s+(\d+)[- ]?(?:х\s+)?(?:год|года|лет)\b|\b(\d+)\s*(?:год|года|лет)\b|"
                       r"\b(\d+)\s*years?\b", re.IGNORECASE)
TERM_ONE_RE = re.compile(r"\bна\s+(?:один\s+)?год\b|\b(?:1|one)\s+year\b|\bгодов\w+", re.IGNORECASE)
TERM_M_RE = re.compile(r"\b(\d{1,3})\s*(?:мес\w*|months?)\b", re.IGNORECASE)
PERP_RE = re.compile(r"бессрочн|perpetual|bessrochn", re.IGNORECASE)
RENEW_RE = re.compile(r"продлени|продлить|renewal|prodlen", re.IGNORECASE)
NEW_RE = re.compile(r"\bнов\w+\s+лиценз|\bnew\s+licen", re.IGNORECASE)
ORG_RE = [("academic", re.compile(r"академ|образоват|учебн|школ|вуз\b|университет|колледж|студент", re.IGNORECASE)),
          ("government", re.compile(r"госуд|бюджетн|муницип", re.IGNORECASE)),
          ("nonprofit", re.compile(r"некоммерч|\bнко\b|благотвор", re.IGNORECASE))]
BARE_QTY_RE = re.compile(r"(?<![\w.,/-])(\d{1,5})\s*(?:шт\w*|штук\w*|лиценз\w*|копи\w*|pcs)?(?![\w.,/-])", re.IGNORECASE)
LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{2,}")


@dataclass
class Plan:
    calls: list[tuple[str, dict]] = field(default_factory=list)   # stage 1 (parallel)
    need_hits: list[dict] = field(default_factory=list)            # need map hits shown as a code note
    product_query: str | None = None
    quantity: int | None = None
    slots: dict = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    terms: list[int] = field(default_factory=list)                 # «на 1 и 2 года» → [12, 24]


LICENCE_ONE_RE = re.compile(r"(?<![\w])на\s+(?:1|одн\w*|один)\s+(?:рабоч\w+\s+)?(?:мест\w*|пк\b|устройств\w*|"
                            r"пользовател\w*|компьютер\w*|станц\w*|узел|узл\w*)", re.IGNORECASE)


def client_quantity(text: str) -> int | None:
    """The client's quantity: «на 50 сотрудников», «40 шт», «100шт», «30 nodes»; a bare number only in a short
    answer («50»). None when absent or when two different quantities are named."""
    t = URL_RE.sub(" ", text or "")
    if re.search(r"(?<![\w-])\d+\s*[-–]\s*\d+\s*[A-Za-zА-Яа-яЁё]", t):
        return None  # «100-149 node»: a band of the price list, the client did not say how many
    vals = [int(m.group(1)) for m in QTY_RE.finditer(t)]
    vals += [int(m.group(1)) for m in re.finditer(r"(?<![\w.,])(\d{1,5})\s*(?:шт|штук|pcs|копи)", t, re.I)]
    vals = [v for v in vals if 0 < v < 100000]
    if not vals:
        words = re.findall(r"\w+", t)
        m = re.fullmatch(r"\s*(?:нужно\s+)?(?:на\s+)?(\d{1,5})\s*\.?\s*", t, re.IGNORECASE)
        if m and len(words) <= 3:
            vals = [int(m.group(1))]
    vals = list(dict.fromkeys(vals))
    if len(vals) > 1 and 1 in vals and LICENCE_ONE_RE.search(t):
        vals.remove(1)  # wave 12 (item M): «на 1 место» is the licence's unit, «3 штуки» is the count
    return vals[0] if len(vals) == 1 else None


def client_slots(text: str) -> dict:
    """Slots the client named in words: term_months, license_kind, org_type (only what is plainly said)."""
    t = text or ""
    out: dict = {}
    terms = set()
    for m in TERM_Y_RE.finditer(t):
        n = int(next(g for g in m.groups() if g))
        if 0 < n <= 5:
            terms.add(n * 12)
    for m in TERM_M_RE.finditer(t):
        if 0 < int(m.group(1)) <= 60:
            terms.add(int(m.group(1)))
    if TERM_ONE_RE.search(t):
        terms.add(12)
    if re.search(r"\d+\s*(?:и|или|,)\s*\d+\s*(?:год|года|лет|years?)", t, re.IGNORECASE):
        terms.update({-1, -2})  # «на 1 и 2 года»: two terms, nothing is assumed
    if PERP_RE.search(t):
        terms.add(0)
    if len(terms) == 1:
        out["term_months"] = terms.pop()
    if RENEW_RE.search(t) and not NEW_RE.search(t):
        out["license_kind"] = "renewal"
    elif NEW_RE.search(t) and not RENEW_RE.search(t):
        out["license_kind"] = "new"
    orgs = [k for k, rx in ORG_RE if rx.search(t)]
    if len(orgs) == 1:
        out["org_type"] = orgs[0]
    return out


def client_terms(text: str) -> list[int]:
    """Two or more terms named together («на 1 и 2 года», «на 1, 2 или 3 года»): months, in order. [] otherwise."""
    m = re.search(r"(\d)\s*(?:(?:,|и|или)\s*(\d)\s*)+(?:(?:,|и|или)\s*(\d)\s*)?(?:год|года|лет|years?)", text or "",
                  re.IGNORECASE)
    if not m:
        return []
    nums = [int(x) for x in re.findall(r"\d", m.group(0))]
    out = [n * 12 for n in nums if 0 < n <= 5]
    return list(dict.fromkeys(out)) if len(set(out)) >= 2 else []


def product_queries(text: str, vendors: dict[str, str] | None, translit: Any = None) -> list[str]:
    """Several products in one message joined by «+», «;» or new lines («KES Adv 120 нод + KSC»): one product
    phrase per part (at most 3). [] when the message names one product or none."""
    t = URL_RE.sub(" ", text or "")
    parts = [p for p in re.split(r"\s\+\s|\+(?=\s*[A-Za-zА-Яа-я])|;|\n", t) if p.strip()]
    if len(parts) < 2:
        return []
    out = []
    for part in parts[:4]:
        q = product_query(part, vendors, translit)
        if q and q not in out:
            out.append(q)
    return out[:3] if len(out) >= 2 else []


def product_query(text: str, vendors: dict[str, str] | None, translit: Any = None) -> str | None:
    """The product phrase of the message: the clause with the most brand words, minus greetings, intent and
    quantity words. None when no clause names a brand (a need, a question, small talk)."""
    t = URL_RE.sub(" ", text or "")
    t = HTML_RE.sub(" ", t)  # markup is never a product word («<script>», «<img …>»)
    t = re.sub(r"\[[^\]]{1,20}\]", " ", t)  # masked personal data: [тел], [номер]
    best, best_score = None, 0
    t = re.sub(r"\S+@\S+", " ", t)
    t = re.sub(r"\d+(?:[.,]\d+)?\s*%", " ", t)
    for clause in re.split(r"[,;:!?()\n]|\.(?=\s|$)|\s[-–—]\s", t):
        c = GREET_RE.sub(" ", clause)
        words = re.findall(r"[A-Za-zА-Яа-яЁё0-9][\w+.-]*", c)
        score = 0
        for w in words:
            lw = w.lower().replace("ё", "е")
            if LATIN_WORD_RE.fullmatch(w) and len(lw) >= 3 and not re.fullmatch(r"(?:i|the|and|for|need|want|new|price|"
                                                                               r"how|much|year|years|nodes?|users?|"
                                                                               r"licen[cs]e|please|hi|hello|cost)", lw):
                score += 1
            elif vendors and _vendor_word(lw, vendors, translit):
                score += 2
            elif re.match(r"[А-ЯЁ][а-яё]+[А-ЯЁ]", w) or re.search(r"[А-Яа-яЁё]-[А-Яа-яЁё]", w):
                score += 1  # КриптоПро, Р7-Офис, Компас-Строитель
        if score > best_score:
            best, best_score = c, score
    if not best:
        return None
    q = TERM_Y_RE.sub(" ", best)
    q = re.sub(r"\d+\s*(?:и|или)\s*\d+\s*(?:год\w*|лет)|\b\d+\s*(?:год\w*|лет)\b", " ", q, flags=re.IGNORECASE)
    q = FILLER_RE.sub(" ", q)
    q = QTY_RE.sub(" ", q)
    q = re.sub(r"[«»\"'“”]", " ", q)
    q = re.sub(r"\s+", " ", q).strip(" .-")
    q = re.sub(r"(?:\s+(?:для|and|the|for|by))+$", "", q, flags=re.IGNORECASE).strip()
    return q if len(q) >= 3 else None


HTML_RE = re.compile(r"<[^<>]{0,300}>|<\s*/?\s*[A-Za-z][^\s<>]*")
SAFE_CHARS_RE = re.compile(r"[^0-9A-Za-zА-Яа-яЁё .+#-]+")


def safe_product_name(phrase: str | None, max_chars: int = 60, max_words: int = 6) -> str | None:
    """The product words of a client phrase that an answer may name in «…» (wave 10, items 1 and 10b): markup, quotes
    and other signs removed (letters, digits, spaces and «.-+#» only), filler and intent words removed; None when
    nothing of a product name stays or the rest is too long to be a name (then the answer says «такой позиции»)."""
    from app.catalog.search import FILLER, STOP  # noqa: PLC0415

    t = HTML_RE.sub(" ", URL_RE.sub(" ", phrase or ""))
    t = SAFE_CHARS_RE.sub(" ", t)
    words = []
    for w in t.split():
        lw = w.lower().replace("ё", "е").strip(".-+#")
        if not lw or lw in FILLER or lw in STOP or FILLER_RE.fullmatch(w) or GREET_RE.fullmatch(w):
            continue
        words.append(w.strip(".-") if not re.search(r"[+#]$", w) else w)
    words = [w for w in words if w]
    out = " ".join(words).strip()
    if not out or len(out) > max_chars or len(words) > max_words or not re.search(r"[A-Za-zА-Яа-яЁё]{2}", out):
        return None
    return out


def _vendor_word(w: str, vendors: dict[str, str], translit: Any = None) -> bool:
    forms = [w] + ([translit(w)] if translit and re.match(r"[а-я]", w) else [])
    for f in forms:
        if len(f) < 4:
            continue
        if f in vendors or any(f.startswith(k) for k in vendors if len(k) >= 5 and f[:4] == k[:4]):
            return True
    return False


def kb_topic(text: str) -> bool:
    t = text or ""
    return any(rx.search(t) for rx, _ in KB_TOPICS) or bool(KB_EXTRA_RE.search(t))


def page_ids(page_info: str | None, page_url: str | None = None) -> tuple[str | None, str | None]:
    """(offer_id, line_id) of the page product when the page resolved to exactly one of them. An offer counts only
    when its id is in the page URL («…-402267/»): a page resolved by name may be another product."""
    offers = re.findall(r"offer_id=([\w-]+)", page_info or "")
    lines = re.findall(r"line_id=([^:;]+):", page_info or "")
    oid = offers[0] if len(offers) == 1 else None
    if oid and page_url is not None and (not re.search(r"[-/]" + re.escape(oid) + r"/?(?:[?#]|$)", page_url)
                                         or re.fullmatch(r"(?:19|20)\d\d", oid)):  # «…-2024/» is a year
        oid = None
    return oid, None if offers or len(lines) != 1 else (lines[0].strip() if page_url is None else None)


def page_offer_id(url: str | None) -> str | None:
    """The offer id of a shop product page URL («/<vendor>/<slug>-<id>/», 4+ digits, not a year), else None."""
    path = re.sub(r"[?#].*$", "", re.sub(r"^https?://[^/]+", "", url or "")).strip("/")
    segs = [x for x in path.split("/") if x]
    if len(segs) < 2:
        return None
    m = re.search(r"(?:^|-)(\d{4,})$", segs[1])
    if not m or re.fullmatch(r"(?:19|20)\d\d", m.group(1)):
        return None
    return m.group(1)


def page_slug_name(url: str | None) -> str:
    """Words of a product page slug for the manager's summary («aquarius: monoblok aquarius mnb pro t904»)."""
    path = re.sub(r"[?#].*$", "", re.sub(r"^https?://[^/]+", "", url or "")).strip("/")
    segs = [x for x in path.split("/") if x]
    if not segs:
        return ""
    tail = re.sub(r"(?:^|-)\d{4,}$", "", segs[1]) if len(segs) > 1 else ""
    words = " ".join(w for w in tail.split("-") if w)
    return f"{segs[0]}: {words}" if words else segs[0]


LIST_RE = re.compile(r"(?:^|\s)(?:\d{1,2}[).]|[-•*])\s+\S.*(?:\n|;|\s)(?:\d{1,2}[).]|[-•*])\s+\S", re.DOTALL)


def plan_first(text: str, *, codes: list[str], page_info: str | None, slots: dict, turn_no: int,
               vendors: dict[str, str] | None = None, translit: Any = None, need_hits: list[dict] | None = None,
               page_cached: bool = False, page_url: str | None = None, no_product: bool = False) -> Plan:
    """Stage 1 of the prefetch: the calls the model would make first. Pure function.
    no_product = the message is a short answer to the agent's own question («Exchange»): never a product search."""
    p = Plan()
    t = text or ""
    if wants_operator(t) or TENDER_RE.search(t):
        return p  # the operator path has no model call; a tender is a hand-off by rule
    if LIST_RE.search(t) or t.count(";") >= 2:
        return p  # a list of positions: the model builds ONE lookup_list with every item and its slots
    qty = client_quantity(t)
    sl = client_slots(t)
    p.quantity, p.slots = qty, sl
    urls = STORE_URL_RE.findall(t)
    items = list(dict.fromkeys(list(codes) + urls))
    if items and len(items) <= 6:
        p.calls.append(("lookup_list", {"items": [{"code": c, **({"quantity": qty} if qty else {}),
                                                   **({"slots": dict(sl)} if sl else {})} for c in items]}))
        p.reasons.append("articles or links in the message")
    if kb_topic(t):
        topic = next((name for rx, name in KB_TOPICS if rx.search(t)), "")
        extra = " дистрибутив ключ личный кабинет" if topic == "дистрибутив и ключ" else ""
        p.calls.append(("kb_search", {"query": (" ".join(t.split())[:280] + extra).strip()}))
        p.reasons.append("a knowledge-base topic")
    offer_id, line_id = page_ids(page_info, page_url)
    if offer_id and page_cached and PAGE_Q_RE.search(t) and not PRICE_ASK_RE.search(t):
        p.calls.append(("product_page", {"offer_id": offer_id, "question": " ".join(t.split())[:300]}))
        p.reasons.append("a question about the page product")
    pq = None if items or no_product else product_query(t, vendors, translit)
    p.product_query = pq
    p.terms = client_terms(t)
    many = [] if items or no_product else product_queries(t, vendors, translit)
    if many:
        # several products in one message: one plan, one parallel stage (no model rounds per product)
        for q in many:
            p.calls.append(("catalog_search", {"query": q, **({"quantity": qty} if qty else {})}))
        p.reasons.append("several named products")
        p.product_query = many[0]
        pq = None
    if pq:
        args: dict = {"query": pq}
        if qty:
            args["quantity"] = qty
        p.calls.append(("catalog_search", args))
        p.reasons.append("a named product")
    elif not items and (offer_id or line_id) and qty and (PRICE_ASK_RE.search(t) or turn_no > 1):
        # the page product, priced for the client's quantity
        if offer_id:
            p.calls.append(("price_offer", {"offer_id": offer_id, "quantity": qty}))
        else:
            p.calls.append(("pick_offer", {"line_id": line_id, "quantity": qty, **({"slots": sl} if sl else {})}))
        p.reasons.append("the page product with a quantity")
    elif not items and not pq and turn_no > 1 and slots.get("line_id") and not slots.get("need") \
            and (qty or sl) and len(re.findall(r"\w+", t)) <= 12:
        # a short answer to the agent's question about a known line
        q2 = qty or slots.get("quantity")
        known = {k: slots[k] for k in ("term_months", "license_kind", "org_type", "edition") if slots.get(k) not in
                 (None, "")}
        args = {"line_id": str(slots["line_id"]), **({"quantity": int(q2)} if q2 else {})}
        merged = {**known, **sl}
        if merged:
            args["slots"] = merged
        p.calls.append(("pick_offer", args))
        p.reasons.append("a short answer about the known line")
    if not p.calls and need_hits and not discount_ask(t):
        p.need_hits = need_hits[:2]
        p.reasons.append("a need with no product")
    return p


def title_matches(title: str, query: str) -> bool:
    """True when every significant word of the query starts a word of the line title (the client named this line)."""
    from app.agent.checker import norm_tokens  # noqa: PLC0415
    try:
        from app.catalog.search import cyr2lat  # noqa: PLC0415
    except Exception:  # module A not importable
        cyr2lat = None
    tt = norm_tokens(title)
    forms = set(tt) | ({cyr2lat(x) for x in tt} if cyr2lat else set())
    qs = [w for w in norm_tokens(query) if len(w) >= 3 and not w.isdigit()]
    if not qs:
        return False

    def hit(w: str) -> bool:
        cands = [w] + ([cyr2lat(w)] if cyr2lat and re.match(r"[а-я]", w) else [])
        return any(f.startswith(c[:5]) or c.startswith(f[:5]) for c in cands for f in forms if len(f) >= 3)
    return sum(hit(w) for w in qs) == len(qs)


def plan_second(search_content: dict, plan: Plan) -> list[tuple[str, dict]]:
    """Stage 2: price the named product. The top line of catalog_search must be the client's product (every query
    word in its title) and have a default pick for the client's quantity."""
    lines = search_content.get("lines") or []
    if not lines or not plan.quantity or not plan.product_query:
        return []
    top = lines[0]
    if not title_matches(str(top.get("title") or ""), plan.product_query):
        return []
    if plan.terms:  # «на 1 и 2 года»: one pick per term, in one parallel stage
        return [("pick_offer", {"line_id": top["line_id"], "quantity": plan.quantity,
                                "slots": {**{k: v for k, v in plan.slots.items() if k != "term_months"},
                                          "term_months": t}}) for t in plan.terms[:3]]
    if plan.slots:
        return [("pick_offer", {"line_id": top["line_id"], "quantity": plan.quantity, "slots": dict(plan.slots)})]
    dp = top.get("default_pick") or {}
    if dp.get("offer_id"):
        return [("price_offer", {"offer_id": dp["offer_id"], "quantity": plan.quantity})]
    return [("pick_offer", {"line_id": top["line_id"], "quantity": plan.quantity})]
