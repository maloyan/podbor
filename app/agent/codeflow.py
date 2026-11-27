"""Dialog slots by code: what the client said, and short answers to the agent's own last question.

Both paths use it (app/agent/loop.py): the normal path writes these slots at the end of each turn (a model or tool
value of the same turn wins), the code-only (degraded) path reads and writes them to keep the dialog when no model
answers. Pure functions, no I/O.

- `client_facts(text)`: quantity, term_months, license_kind, org_type, platform that the client named in words.
- `asked_slots(text)`: the slots the agent's question asks about («Сколько пользователей?» → quantity).
- `slot_answer(text, asked)`: a short answer («Exchange», «50», «на год», «новая») to those slots. Such a message is
  never a product search by itself.
"""
from __future__ import annotations

import re

from app.agent.prefetch import client_quantity, client_slots

PLATFORM_Q_RE = re.compile(r"почтов\w*\s+сервер|exchange|инфраструктур|облак|операционн\w*\s+систем|\bОС\b|"
                           r"платформ|где\s+(?:работает|развёрнут|развернут|стоит)|linux|windows|на\s+чём\s+работает|"
                           r"на\s+ч[её]м\s+(?:у\s+вас\s+)?(?:почта|сервер)", re.IGNORECASE)
QTY_Q_RE = re.compile(r"сколько\s+(?:вам\s+)?(?:нужно\s+)?(?:лицензий|пользовател\w*|узл\w*|компьютер\w*|устройств\w*|"
                      r"мест\w*|сотрудник\w*|рабочих|ящик\w*)|количеств\w*|how\s+many", re.IGNORECASE)
TERM_Q_RE = re.compile(r"на\s+какой\s+срок|какой\s+срок|на\s+сколько\s+(?:лет|месяц|год)|на\s+какой\s+период|"
                       r"на\s+год\s+или|на\s+1\s+или", re.IGNORECASE)
KIND_Q_RE = re.compile(r"нов\w+\s+(?:лиценз|покупк)|продлени\w*|продлить", re.IGNORECASE)
NEW_WORD_RE = re.compile(r"^\W*(?:нов\w*|первая|впервые|покупк\w*|new)\b", re.IGNORECASE)
RENEW_WORD_RE = re.compile(r"продл|renew", re.IGNORECASE)
CLOUD_RE = re.compile(r"облак|cloud|яндекс\s*360|google|gmail|mail\.ru|vk\s*workspace", re.IGNORECASE)
OWN_SERVER_RE = re.compile(r"сво\w+\s+сервер|локальн|on-?prem", re.IGNORECASE)
BUDGET_RE = re.compile(r"(?:бюджет\w*|в\s+пределах|не\s+(?:более|больше|дороже)|максимум|до|budget|under|below|"
                       r"up\s+to|within|max(?:imum)?|less\s+than)\s*[:—-]?\s*"
                       r"(\d[\d\s]{0,9}(?:[.,]\d+)?)\s*(тыс\w*\.?|т\.?\s*р|к\b|k\b|млн\w*\.?)?\s*"
                       r"(?:руб\w*\.?|₽|р\.?\b)?", re.IGNORECASE)
SHORT_WORDS = 6
RANGE_RE = re.compile(r"(\d{1,5})\s*(?:-|–|—|до)\s*(\d{1,5})\s*(?:шт|мест|рабоч|компьютер|пк|пользовател|сотрудник|"
                      r"устройств|узл|ящик|человек|лиценз)", re.IGNORECASE)


def client_budget(text: str) -> int | None:
    """The client's budget in rubles: «бюджет 100 000 рублей», «в пределах 150 тыс. руб», «до 200к». A bare «до 50»
    without a money word or a thousand multiplier is not a budget («до 50 пользователей»)."""
    for m in BUDGET_RE.finditer(text or ""):
        raw, mult = m.group(1), (m.group(2) or "").lower()
        tail = (text or "")[m.end(1):m.end(1) + 12].lower()
        cur = bool(mult) or bool(re.match(r"\s*(?:руб|₽|р\b|р\.|rub)", tail))
        try:
            v = float(re.sub(r"\s", "", raw).replace(",", "."))
        except ValueError:
            continue
        # wave 17 (R06 item 4): «бюджет на 2027» is a year, never a budget: a bare number after a budget word counts
        # only from 10 000 up; below that it needs a currency word or «тыс / млн / к»
        money = cur or (m.group(0).lower().startswith(("бюджет", "budget")) and v >= 10000)
        if not money:
            continue
        if mult.startswith(("тыс", "т", "к", "k")):
            v *= 1000
        elif mult.startswith("млн"):
            v *= 1_000_000
        if v >= 100:
            return int(v)
    return None
SLOT_ORDER = ("platform", "quantity", "license_kind", "term_months")


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text or "")


def platform_of(text: str) -> str | None:
    """«Exchange» → exchange, «у нас облако» → cloud, «свой сервер на Linux» → linux."""
    from app.agent.tools import client_platforms  # noqa: PLC0415  (tools imports loop helpers)
    plats = client_platforms(text or "")
    if plats:
        return plats[0]
    if CLOUD_RE.search(text or ""):
        return "cloud"
    if OWN_SERVER_RE.search(text or ""):
        return "own_server"
    return None


# wave 12 (R04b item 10): an explicit correction «не 10, а 25», «не 50, а 30 тысяч»: the new value replaces the old
CORRECTION_RE = re.compile(r"(?<![\w])не\s+(\d[\d\s]{0,8})\s*(тыс\w*\.?|т\.?\s*р\.?|к\b|k\b|млн\w*)?\s*,?\s*а\s+"
                           r"(\d[\d\s]{0,8}(?:[.,]\d+)?)\s*(тыс\w*\.?|т\.?\s*р\.?|к\b|k\b|млн\w*)?\s*(руб\w*|₽)?",
                           re.IGNORECASE)


def correction(text: str) -> dict:
    """{budget: N} or {quantity: N} of an explicit correction, else {}."""
    m = CORRECTION_RE.search(text or "")
    if not m:
        return {}
    mult = (m.group(4) or m.group(2) or "").lower()
    try:
        v = float(re.sub(r"\s", "", m.group(3)).replace(",", "."))
    except ValueError:
        return {}
    if mult.startswith(("тыс", "т", "к", "k")):
        return {"budget": int(v * 1000)}
    if mult.startswith("млн"):
        return {"budget": int(v * 1_000_000)}
    if m.group(5) or v >= 1000:
        return {"budget": int(v)}
    return {"quantity": int(v)} if 0 < v < 100000 else {}


def client_facts(text: str) -> dict:
    """Slots the client named in this message (only what is plainly said)."""
    out: dict = dict(client_slots(text))
    q = client_quantity(text)
    rng = RANGE_RE.search(text or "")
    if not q and rng and int(rng.group(1)) < int(rng.group(2)):
        q = int(rng.group(2))  # «130-150 рабочих мест»: priced at the upper bound (the catalog does the same)
    if q:
        out["quantity"] = q
    plat = platform_of(text)
    if plat and plat not in ("cloud", "own_server"):  # a platform word, not a guess from «облако»
        out["platform"] = plat
    b = client_budget(text)
    if b:
        out["budget"] = b
    out.update(correction(text))
    return out


def asked_slots(agent_text: str) -> list[str]:
    """The slots that the question sentences of the agent's message ask about, in SLOT_ORDER."""
    qs = " ".join(s for s in re.split(r"(?<=[.!?])\s+", agent_text or "") if "?" in s)
    if not qs:
        return []
    found = {"platform": bool(PLATFORM_Q_RE.search(qs)), "quantity": bool(QTY_Q_RE.search(qs)),
             "license_kind": bool(KIND_Q_RE.search(qs)), "term_months": bool(TERM_Q_RE.search(qs))}
    return [k for k in SLOT_ORDER if found[k]]


def slot_answer(text: str, asked: list[str]) -> dict:
    """The slots that a SHORT client message fills, for the slots the agent asked. {} when it is not such an answer."""
    t = (text or "").strip()
    if not asked or not t or len(_words(t)) > SHORT_WORDS or "?" in t:
        return {}
    out: dict = {}
    cs = client_slots(t)
    for slot in asked:
        if slot == "quantity":
            q = client_quantity(t)
            m = re.match(r"\s*(?:на\s+)?(\d{1,5})\b(?!\s*[-–]\s*\d)", t)
            if not q and m:  # «50, я же писал»: the number that opens the short answer
                q = int(m.group(1))
            if q:
                out["quantity"] = q
        elif slot == "term_months":
            if cs.get("term_months") is not None:
                out["term_months"] = cs["term_months"]
        elif slot == "license_kind":
            if cs.get("license_kind"):
                out["license_kind"] = cs["license_kind"]
            elif RENEW_WORD_RE.search(t):
                out["license_kind"] = "renewal"
            elif NEW_WORD_RE.search(t):
                out["license_kind"] = "new"
        elif slot == "platform":
            plat = platform_of(t)
            if plat:
                out["platform"] = plat
            elif len(asked) == 1 and not re.search(r"\d", t) and len(_words(t)) <= 3:
                out["platform"] = " ".join(t.split())[:40].lower()  # the client's own word for it
    return out
