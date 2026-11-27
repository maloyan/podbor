"""The shop owner's rules of behaviour (kick-off of 2026-11-26), as pure functions. No model, no I/O.

- Operator on request: a button or the words «оператор», «человека», «менеджера позовите».
- Hand-off reason codes: every hand-off carries one code of HANDOFF_CODES.
- Discounts: the agent may give one 5 % coupon. A bigger discount, a volume or partner price go to the
  operator. The site has no deferral and no post-payment.
- Hard cases go to a manager with the owner's wording «менеджер свяжется с вами и подготовит
  коммерческое предложение»: tender, extra documents, a product not in the catalog, no price.
- Confidence of a turn from signals the loop already has.
- The first reaction: a human line with the client's words, by code, before the first model call.
"""
from __future__ import annotations

import os
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable

HANDOFF_CODES = ("no_price", "not_in_catalog", "special_terms", "tender", "documents", "client_request",
                 "low_confidence", "checker_fallback", "model_unavailable", "not_in_feed")
HANDOFF_LABELS = {"no_price": "нет цены", "not_in_catalog": "нет в каталоге", "special_terms": "особые условия",
                  "tender": "тендер / госзакупка", "documents": "доп. документы",
                  "client_request": "клиент просит оператора", "low_confidence": "низкая уверенность",
                  "checker_fallback": "ответ не прошёл проверку", "model_unavailable": "модель недоступна",
                  "not_in_feed": "нет в фиде"}
CONFIDENCE_LEVELS = ("high", "medium", "low")

OPERATOR_BUTTON = "Позвать оператора"
OPERATOR_BUTTON_EN = "Call an operator"
OWNER_PHRASE = "менеджер свяжется с вами и подготовит коммерческое предложение"

# ---------------------------------------------------------------- operator on request

_PERSON = r"(?:человек\w*|менеджер\w*|оператор\w*|специалист\w*|живым)"
OPERATOR_RE = re.compile(
    r"позвать\s+оператора"
    r"|(?:позов|позв|соедин|переключ|подключ|поговор|свяжите|переда)\w*\s+(?:[^\W\d]+\s+){0,2}(?:с\s+|на\s+)?"
    + _PERSON +
    r"|(?:нужен|нужна|дайте|хочу)\s+(?:живо\w+\s+)?(?:человек[аеу]?|менеджер[ау]?|оператор[ау]?)\b"
    r"|" + _PERSON + r"\s+(?:[^\W\d]+\s+)?(?:позов|позв|пожалуйста|please)"
    r"|(?:жив\w+|реальн\w+|настоящ\w+)\s+(?:человек|менеджер|оператор)"
    r"|^\W*(?:оператор\w*|человек\w*|менеджер\w*)\W*$"
    r"|\b(?:operator|human|real person|live agent)\b",
    re.IGNORECASE)
# «оператор ЭДО», «оператор связи»: a thing, not a request for a person
OPERATOR_NOT_RE = re.compile(r"оператор\w*\s+(?:эдо|электронн|связи|фискальн|персональн|сотов|диадок|сбис)|"
                             r"эдо\s+оператор|менеджер\w*\s+(?:пакет|паролей|задач|файл)|"
                             r"(?:менеджер|сотрудник)\w*\s+(?:прислал|выставил|сказал|написал|обещал|звонил)",
                             re.IGNORECASE)


# wave 12, item B (record 101368): a КП request that names the manager only as its addressee is a КП request
KP_ASK_RE = re.compile(r"\bкп\b|коммерческ\w*\s+предложени\w*", re.IGNORECASE)
OPERATOR_DIRECT_RE = re.compile(r"позвать\s+оператора|(?:позов|позв|соедин|переключ|подключ|поговор|свяжите)\w*|"
                                r"(?:жив\w+|реальн\w+|настоящ\w+)\s+(?:человек|менеджер|оператор)|"
                                r"^\W*(?:оператор\w*|человек\w*|менеджер\w*)\W*$|\b(?:operator|human|live agent)\b",
                                re.IGNORECASE)


def wants_operator(text: str) -> bool:
    """True when the client asks for a person. Short and plain: no model, no arguing."""
    t = (text or "").strip()
    if not t or len(t) > 300:
        return False
    if OPERATOR_NOT_RE.search(t):
        return False
    if KP_ASK_RE.search(t) and not OPERATOR_DIRECT_RE.search(t):
        return False  # «подготовьте КП и передайте менеджеру»: a КП request, the manager checks the draft anyway
    return bool(OPERATOR_RE.search(t))


# ---------------------------------------------------------------- a complaint or a repeated follow-up (wave 8)

COMPLAINT_RE = re.compile(r"без\s+ответа|не\s+дозвон|не\s+могу\s+дозвон|никто\s+не\s+(?:отвеча|бер[её]т|перезвон)|"
                          r"не\s+получил\w*\s+(?:\w+\s+)?ответ|ответа\s+(?:так\s+и\s+)?нет|до\s+сих\s+пор\s+не|"
                          r"сколько\s+можно|уже\s+писал\w*|пишу\s+(?:уже\s+)?(?:повторно|второй\s+раз|снова)|"
                          r"повторно\s+(?:пишу|обраща)|никак\s+не\s+(?:ответ|свяж)|жалоб|"
                          # wave 11 (record 103017): «звоню, не берут трубку», «заказать обратную связь», «уже звонил»
                          r"не\s+бер[уеё]т\s+трубк|трубк\w*\s+(?:никто\s+)?не\s+бер|обратн\w+\s+(?:связ|звон)|"
                          r"перезвонит\w*|уже\s+звонил\w*|живо\w+\s+человек|не\s+дозван", re.IGNORECASE)
COMPLAINT_TOPIC_RE = re.compile(r"запрос|заявк|обращени|звон|ответ|писал|заказ|связ|трубк|человек", re.IGNORECASE)
REQUEST_NO_RE = re.compile(r"(?:запрос\w*|заявк\w*|обращени\w*|заказ\w*)?\s*(?:№|номер\s*)\s*(\d[\d-]{2,})", re.IGNORECASE)


def is_complaint(text: str) -> bool:
    """A complaint or a repeated follow-up («запрос №… без ответа, не дозвонился»): the operator at once."""
    t = text or ""
    return bool(COMPLAINT_RE.search(t)) and bool(COMPLAINT_TOPIC_RE.search(t))


def request_number(text: str) -> str | None:
    m = REQUEST_NO_RE.search(text or "")
    return m.group(1) if m else None


# ---------------------------------------------------------------- discounts, deferral, hard cases

DISCOUNT_RE = re.compile(r"скидк|скидоч|дешевле|подешевле|уступ|купон|промокод|discount|coupon|cheaper|"
                         # wave 12 (R04b item 5): price pressure with no percent gets the coupon and the operator too
                         r"(?<![а-яё])(?:дорог(?:о|овато|ая|ой\s+(?:цен|вариант)|ие)|дороговат\w*)(?![а-яё])|"
                         r"сниз\w*\s+(?:цен|стоимост)|скин\w*\s+(?:цен|немного|\d)|сбав\w*|"
                         r"у\s+конкурент\w*|в\s+друг\w+\s+(?:магазин|мест)\w*\s+дешевл|"
                         r"сделайте\s+(?:за\s+|по\s+)?\d[\d\s]{2,}|иначе\s+(?:уйд|ухож|пойд)\w*|"
                         r"price\s+match|too\s+expensive|lower\s+(?:the\s+)?price", re.IGNORECASE)
CHEAPER_RE = re.compile(r"(?<![а-яё])(?:по)?дешевле(?![а-яё])|\bcheaper\b", re.IGNORECASE)
BUDGET_WISH_RE = re.compile(r"(?<![а-яё])(?:хочу|хотим|хотел\w*|нуж[еа]н\w*|нужно|ищу|ищем|подбер\w*|посовет\w*|"
                            r"порекоменд\w*|вариант\w*|что-нибудь|что-то|недорог\w*)(?![а-яё])", re.IGNORECASE)
DEFER_RE = re.compile(r"отсрочк|постоплат|пост-оплат|рассрочк|оплат\w*\s+(?:потом|позже|после\s+(?:получ|постав))|"
                      r"по\s+факту\s+(?:постав|получ)|deferr|post-?payment|pay\s+later", re.IGNORECASE)
PERCENT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|процент\w*|percent)", re.IGNORECASE)
BIG_TERMS_RE = re.compile(r"оптов|цен\w*\s+за\s+объ[её]м|объ[её]мн\w+\s+(?:цен|скид)|партн[её]рск\w+\s+(?:цен|скид|услов)|"
                          r"спец\w*\s*цен|специальн\w+\s+(?:цен|услов|предлож)|индивидуальн\w+\s+(?:цен|услов|скид)|"
                          r"контрактн\w+\s+цен|volume\s+(?:price|discount)|partner\s+price|special\s+price|"
                          r"скидк\w*\s+(?:больше|побольше|выше|покрупнее)|(?:больш|максимальн|хорош)\w+\s+скидк",
                          re.IGNORECASE)
TENDER_RE = re.compile(r"(?<![а-яёa-z])иогв(?![а-яёa-z])|(?<![а-яёa-z])еат(?![а-яёa-z])|(?<![а-яёa-z])бер[её]зк[аеиуо]\w*|госзакуп|гос\.\s*закуп|(?<![а-яёa-z])тендер|\btenders?\b|аукцион|котиров|44[-\s]?фз|223[-\s]?фз|\bфз[-\s]?(?:44|223)\b|"
                       r"\bеис\b|zakupki|\bнмцк\b|начальн\w+\s+(?:\(?максимальн\w+\)?\s+)?цен\w+\s+контракт|"
                       r"электронн\w+\s+(?:торгов\w+\s+)?площадк|конкурсн\w+\s+(?:процедур|документац|заявк)|"
                       r"конкурентн\w+\s+(?:закупк|процедур|отбор)|закупк\w*\s+(?:\w+\s+){0,2}конкурентн|"
                       r"(?<![\w])конкурс(?:\w*)?(?![\w])|"
                       r"закупк\w*\s+у\s+единственн\w+\s+поставщик|единственн\w+\s+поставщик|"
                       r"запрос\w*\s+(?:котировок|предложений)\s+(?:в|на)\s+(?:электронн|еис|площадк)",
                       re.IGNORECASE)
# Wave 12 (R04b batch 3, item Q): words of a state buyer or a procurement. They are signals for the MODEL's own tender
# hand-off (the guard never blocks it when the client wrote them), not code triggers by themselves: «прямая закупка
# малого объёма через сайт» stays a normal purchase for the code paths.
PROCUREMENT_RE = re.compile(
    r"(?<![а-яёa-z])(?:госучрежден\w*|гос\.?\s*учрежден\w*|государственн\w+\s+учрежден\w*|бюджетн\w+\s+учрежден\w*|"
    r"казённ\w+\s+учрежден\w*|казенн\w+\s+учрежден\w*|иогв|нмцк|закупк\w*|закупочн\w*|электронн\w+\s+аукцион\w*|"
    r"госзаказчик\w*|госорган\w*)(?![а-яёa-z])", re.IGNORECASE)
# Priority of hand-off reasons: a later rule of the dialog may change the code only to a stronger one (wave 12, batch
# 2 item C: «тендер» wins over «нет в каталоге» on the next turn).
CODE_RANK = {"tender": 9, "documents": 8, "special_terms": 7, "client_request": 6, "no_price": 5, "not_in_feed": 4,
             "not_in_catalog": 3, "model_unavailable": 2, "checker_fallback": 1, "low_confidence": 0}


def code_wins(new: str | None, old: str | None) -> bool:
    """True when the hand-off code `new` should replace `old` (strictly stronger)."""
    if not new or new not in CODE_RANK:
        return False
    return CODE_RANK[new] > CODE_RANK.get(old or "", -1)


DOCS_RE = re.compile(r"(?:наш\w*|сво\w*|их)\s+(?:форм\w+\s+|бланк\w*\s+)?договор|договор\w*\s+(?:с\s+печат|на\s+бумаг|"
                     r"в\s+двух|поставки)|подпис\w*\s+(?:наш\w*\s+|сво\w*\s+)?договор|(?:типов\w+|рамочн\w+)\s+договор|"
                     r"протокол\w*\s+разноглас|гарантийн\w*\s+письм|спецификаци\w*\s+к\s+договор|"
                     r"без\s+договора\s+не\s+(?:можем|сможем)|только\s+по\s+договору", re.IGNORECASE)
COUPON_PERCENT = Decimal(5)


def coupon_code() -> str:
    """The 5 % coupon code. COUPON_5_CODE in the env; STORE5 is a demo code."""
    return (os.getenv("COUPON_5_CODE") or "STORE5").strip() or "STORE5"


def apply_coupon(amount: Any) -> Decimal:
    """Amount after the 5 % coupon, rounded half-up to kopecks. Decimal only."""
    v = Decimal(str(amount))
    return (v - discount_of(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def discount_of(amount: Any) -> Decimal:
    """The 5 % of an amount, rounded half-up to kopecks."""
    v = Decimal(str(amount))
    return (v * COUPON_PERCENT / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def discount_ask(text: str) -> dict | None:
    """What the client asks about the price terms: {discount, defer, big, percent} or None."""
    t = text or ""
    disc, defer = bool(DISCOUNT_RE.search(t)), bool(DEFER_RE.search(t))
    # wave 16 (R06 R11): «хочу офис для дома подешевле» is a budget wish for the pick, not a discount ask: when the
    # only discount word is «(по)дешевле» and the client wishes or asks to choose, the turn goes to the selection
    if disc and BUDGET_WISH_RE.search(t) and not DISCOUNT_RE.search(CHEAPER_RE.sub(" ", t)):
        disc = False
    pct = [Decimal(m.group(1).replace(",", ".")) for m in PERCENT_RE.finditer(t)]
    # wave 17 (R06 item 6): «5 % мало, нам нужно минимум 15 %» is a discount ask too
    ctx_pct = disc or re.search(r"скид|discount|дайте|сделайте|минус|уступ|off\b|мало\b|минимум|хотя\s+бы|"
                                r"не\s+меньше|нужн\w*\s+(?:не\s+менее\s+)?\d", t, re.I)
    big_pct = [p for p in pct if p > COUPON_PERCENT] if ctx_pct else []
    disc = disc or bool(big_pct)
    big = bool(BIG_TERMS_RE.search(t)) or bool(big_pct)
    if not (disc or defer or big):
        return None
    return {"discount": disc or big, "defer": defer, "big": big, "percent": max(big_pct) if big_pct else None}


# ---------------------------------------------------------------- reason codes

_CODE_RULES: list[tuple[str, re.Pattern]] = [
    ("client_request", re.compile(r"клиент\w*\s+(?:прос\w+|хоч\w+)\s+(?:\w+\s+)?(?:человек|менеджер|оператор)|"
                                  r"по\s+просьбе\s+клиента|позвать\s+оператора|client_request", re.I)),
    ("tender", TENDER_RE),
    ("documents", re.compile(DOCS_RE.pattern + r"|доп\w*\s+документ|документ\w*\s+для\s+(?:закупк|тендер|оформлен)|"
                             r"documents", re.I)),
    ("special_terms", re.compile(r"скидк|отсрочк|постоплат|рассрочк|особ\w+\s+услов|спец\w*\s*(?:цен|услов)|"
                                 r"объ[её]м|оптов|партн[её]р|индивидуальн|больше\s+(?:самого\s+)?(?:больш\w+\s+)?диапазон|"
                                 r"special_terms|discount", re.I)),
    ("no_price", re.compile(r"цен\w*\s+по\s+запросу|нет\s+цен|без\s+цен|цены\s+нет|не\s+указан\w*\s+цен|no_price|"
                            r"запросить\s+цену", re.I)),
    ("not_in_catalog", re.compile(r"нет\s+в\s+каталоге|в\s+каталоге\s+(?:\w+\s+)?нет|не\s+найд|не\s+нашл|отсутству|"
                                  r"вне\s+каталога|не\s+продаётся|не\s+продается|not_in_catalog|not\s+in\s+(?:the\s+)?catalog",
                                  re.I)),
    ("checker_fallback", re.compile(r"не\s+прош\w+\s+проверк|checker", re.I)),
    ("model_unavailable", re.compile(r"модель\s+недоступн|model_unavailable", re.I)),
]
KB_MISS_RE = re.compile(r"баз\w*\s+знани|нет\s+(?:точного\s+)?ответа|вне\s+баз|не\s+знаю|нет\s+информац|"
                        r"нет\s+данных", re.IGNORECASE)


PROCEDURE_RE = re.compile(r"оплат\w*|оплачив\w*|сч[её]т\w*|р/с|расч[её]тн\w+\s+сч|доставк\w*|документ\w*|закрывающ\w*|"
                          r"возврат\w*|договор\w*|реквизит\w*|упд\b|акт\w*\s+выполн", re.IGNORECASE)
_PRODUCT_ASK_RE = re.compile(r"сколько\s+стоит|цен[аыу]\s+(?:на\s+)?[a-zа-яё]|лицензи\w*\s+(?:на\s+)?[a-z]|"
                             r"[A-Za-z]{3,}\s+\d|нуж[еаны]+\s+[a-zA-Z]", re.IGNORECASE)


def reason_code(reason: str | None, client_text: str = "") -> str:
    """Map a hand-off reason (free text) to one code. The reason text first, then the client's words."""
    r = reason or ""
    if r in HANDOFF_CODES:
        return r
    for code, rx in _CODE_RULES:
        if rx.search(r):
            # wave 16 (R06 R7): «client_request» only when the client asked for a person; else the next rule decides
            if code == "client_request" and client_text and not wants_operator(client_text):
                continue
            # wave 16 (R06 L1): a question about the shop's procedure (payment, invoice, delivery, documents) with no
            # answer is a knowledge gap, never «нет в каталоге»
            if code == "not_in_catalog" and PROCEDURE_RE.search(client_text or "") and not _PRODUCT_ASK_RE.search(
                    client_text or ""):
                return "low_confidence"
            return code
    if wants_operator(client_text):
        return "client_request"
    if TENDER_RE.search(client_text or ""):
        return "tender"
    if DOCS_RE.search(client_text or ""):
        return "documents"
    return "low_confidence"


# ---------------------------------------------------------------- confidence

def confidence(signals: Iterable[str], model_level: str | None, *, has_cards: bool, is_question: bool,
               handoff: bool, has_kb_source: bool) -> str:
    """high | medium | low from the turn's signals.

    Signals: checker_retry, search_empty, kb_miss, page_miss, bad_picks (2+ ambiguous / no_match).
    One signal = medium. Two signals, the model's own «low», or a search or knowledge-base miss that left
    the answer with no card and no source = low."""
    sig = set(signals)
    m = (model_level or "").strip().lower()
    if m == "low":
        return "low"
    if len(sig) >= 2:
        return "low"
    if (sig & {"kb_miss", "search_empty", "page_miss"}) and not has_cards and not has_kb_source and not is_question and not handoff:
        return "low"
    if sig or m == "medium":
        return "medium"
    return "high"


# ---------------------------------------------------------------- first reaction

QTY_RE = re.compile(r"(?<![\w.,])(\d{1,6})\s*(?:-?х\s+)?(мест\w*|пользоват\w*|пк\b|компьютер\w*|узл\w*|узел|"
                    r"сотрудник\w*|ящик\w*|лиценз\w*|рабоч\w+\s+мест\w*|устройств\w*|сервер\w*|чел\w*|шт\w*|"
                    r"users?|seats?|nodes?|pcs?|devices?)", re.IGNORECASE)
KB_TOPICS = [
    (re.compile(r"закрывающ|упд\b|\bакт\w*\b|сч[её]т[\s-]*фактур|бухгалтерск\w+\s+документ", re.I), "закрывающие документы"),
    (re.compile(r"статус\w*\s+заказ|где\s+(?:мой\s+)?заказ|заказ\w*\s+(?:не\s+)?(?:пришёл|пришел|оформлен|обработ)", re.I),
     "статус заказа"),
    (re.compile(r"ключ\w*\s+(?:не\s+)?(?:приш|пришёл|пришел|получ)|не\s+приш\w+\s+ключ|где\s+ключ|дистрибутив|"
                r"скачать\s+программ", re.I), "получение ключа"),
    (re.compile(r"сч[её]т\w*\s+(?:на\s+оплат|выстав|получ|сформир|на\s+предоплат)|выставит\w*\s+сч[её]т|"
                r"(?:получить|сформировать|скачать)\s+сч[её]т", re.I), "счёт на оплату"),
    (re.compile(r"как\s+(?:\w+\s+)?оплат|способ\w*\s+оплат|оплат\w*\s+картой|сбп\b", re.I), "способы оплаты"),
    (re.compile(r"(?:когда|где|откуда|как)\s+(?:\w+\s+){0,3}(?:устанавлива|установить|скача|взять\s+дистрибутив)|"
                r"откуда\s+(?:\w+\s+)?скача", re.I), "дистрибутив и ключ"),
    (re.compile(r"личн\w+\s+кабинет|войти|пароль|логин|регистрац", re.I), "личный кабинет"),
    (re.compile(r"доставк|срок\w*\s+постав", re.I), "доставка"),
    (re.compile(r"\bндс\b", re.I), "цены и НДС"),
    (re.compile(r"возврат|вернуть\s+деньг|отказ\w*\s+от\s+заказ", re.I), "возврат"),
]


def _page_words(page_url: str | None) -> str | None:
    if not page_url:
        return None
    parts = [p for p in re.sub(r"https?://[^/]+", "", page_url).split("/") if p]
    if len(parts) < 2:
        return None
    slug = re.sub(r"[-_]+", " ", parts[-1])
    slug = re.sub(r"\b\d{4,}\b", "", slug).strip()
    return slug[:60] or None


def first_reaction(text: str, *, vendors: dict[str, str] | None = None, need: str | None = None,
                   page_url: str | None = None, codes: list[str] | None = None,
                   translit: Any = None) -> str | None:
    """A human line about what the agent does now, with the client's words. None when no cheap rule fits."""
    t = text or ""
    if wants_operator(t):
        return "Передаю диалог оператору"
    if TENDER_RE.search(t):
        return "Смотрю условия: закупка по тендеру"
    ask = discount_ask(t)
    if ask:
        return "Смотрю условия: " + ("отсрочка оплаты" if ask["defer"] and not ask["discount"] else "скидка")
    for rx, topic in KB_TOPICS:
        if rx.search(t):
            return f"Ищу в базе знаний: {topic}"
    parts: list[str] = []
    if codes:
        return "Проверяю артикулы в каталоге: " + ", ".join(codes[:3])
    low = t.lower().replace("ё", "е")
    found: list[str] = []
    if vendors:
        for m in re.finditer(r"[a-zа-я][a-zа-я0-9.+-]{3,}", low):  # the client's own words that start with a brand key
            w = m.group(0).strip(".-")
            for form in dict.fromkeys([w] + ([translit(w)] if translit and re.match(r"[а-я]", w) else [])):
                key = form if form in vendors else next((form[:n] for n in range(len(form), 3, -1)
                                                         if form[:n] in vendors), None)
                if key is None and form != w and len(form) >= 7:  # a transliterated word: compare the stems
                    stem = form[:max(6, len(form) - 3)]
                    key = next((k for k in vendors if k.startswith(stem)), None)
                if key and w not in found and (form == w or len(key) >= 5):
                    found.append(w)
                    break
    parts += found[:2]
    if need and not found and _need_in_words(need, low):
        parts.append(need.lower())  # only a need the client's own words name: a label never says a guess
    m = QTY_RE.search(t)
    if m:
        parts.append(f"{m.group(1)} {m.group(2).lower()}")
    if parts:
        return "Ищу в каталоге: " + ", ".join(parts)
    page = _page_words(page_url)
    if page:
        return f"Смотрю товар со страницы: {page}"
    return None


def _need_in_words(need: str, low: str) -> bool:
    words = [w for w in re.findall(r"[а-яa-z]{4,}", need.lower().replace("ё", "е"))
             if w not in ("защита", "защиты", "решение", "система", "программа", "лицензия")]
    stems = {w[:5] for w in re.findall(r"[а-яa-z]{4,}", low)}
    return bool(words) and all(w[:5] in stems for w in words)


# ---------------------------------------------------------------- sub-questions of one client message (wave 6, G)

_Q_WORD_RE = re.compile(r"(?:^|\s)(?:сколько|какой|какая|какие|каков\w*|как|можно\s+ли|можно|есть\s+ли|есть|будет\s+ли|"
                        r"нужен\s+ли|нужна\s+ли|входит\s+ли|подойд[её]т\s+ли|подходит\s+ли|когда|где|почему|зачем|"
                        r"чем|что|ли)\b", re.IGNORECASE)
_SQ_STOP = {"сколько", "какой", "какая", "какие", "можно", "есть", "будет", "нужен", "нужна", "нужно", "входит",
            "подойдет", "подойдёт", "подходит", "когда", "почему", "зачем", "через", "также", "тоже", "вообще",
            "пожалуйста", "подскажите", "скажите", "стоит", "стоимость", "цена", "добрый", "день", "здравствуйте",
            "спасибо", "хотим", "хочу", "нужны", "надо", "этот", "этого", "такой", "такая", "который", "лицензия",
            "лицензии", "вопрос", "вопросы", "пару", "несколько"}


def sub_questions(text: str) -> list[str]:
    """The separate questions of one client message: clauses that end with «?», plus a question clause with no «?»
    in front of them («ключ сразу?» counts; «нужен антивирус на 30» does not). [] when the message holds one ask."""
    t = " ".join((text or "").split())
    if t.count("?") < 1:
        return []
    out: list[str] = []
    for chunk in re.split(r"(?<=\?)", t):
        chunk = chunk.strip()
        if not chunk:
            continue
        if not chunk.endswith("?"):
            continue
        # only the last sentence of the chunk asks («…, желательно российский. в какую стоимость?» = one question)
        chunk = re.split(r"(?<=[.!])\s+", chunk)[-1].strip()
        # «офис 2021 для дома, ключ сразу?»: a short clause after the last comma is its own question, and the
        # part before it is the first ask
        m = re.match(r"^(.*\S)\s*[,;]\s*([^,;]{3,40}\?)$", chunk)
        if m and q_keywords(m.group(1)) and len(out) == 0:
            out += [m.group(1).strip(" ,;"), m.group(2).strip()]
        elif m:
            out.append(m.group(2).strip())
        else:
            out.append(chunk.strip(" ,;"))
    out = [q for q in out if q_keywords(q) and not _COURTESY_Q.match(q)]
    return out if len(out) >= 2 else []


# a polite tail is no question of its own («хочу купить касперский, поможете?», wave 9 r-102160)
_COURTESY_Q = re.compile(r"^(?:а\s+|и\s+)?(?:вы\s+)?(?:поможете|подскажете|поможешь|подскажешь|помогите|подскажите|"
                         r"(?:с|)можете\s+помочь|(?:с|)можете\s+подсказать|можно\s+помощь|ok|ок|как\w*\s+(?:из\s+них\s+)?выбрать|"
                         r"что\s+выбрать|что\s+посоветуете|как\w*\s+посоветуете|что\s+подойд[её]т|как\w*\s+подойд[её]т)"
                         r"(?:\s+пожалуйста)?\s*\??$",
                         re.IGNORECASE)


def q_keywords(q: str) -> list[str]:
    """Content words of a sub-question (5-letter stems; Latin abbreviations like EDR, KSC, НДС as they are)."""
    out = []
    for w in re.findall(r"[A-Za-zА-Яа-яЁё0-9]{3,}", q or ""):
        lw = w.lower().replace("ё", "е")
        if lw in _SQ_STOP or lw.isdigit():
            continue
        if len(lw) == 3 and not (w.isupper() or re.match(r"[a-z]", lw)):
            continue
        out.append(lw[:5])
    return list(dict.fromkeys(out))


def uncovered(subqs: list[str], answer_text: str, card_names: list[str] | None = None) -> list[str]:
    """Sub-questions whose keywords appear nowhere in the answer (text and card names). Loose by design."""
    hay = " ".join([answer_text or ""] + list(card_names or [])).lower().replace("ё", "е")
    hay = re.sub(r"карточк\w*", "ктчк", hay)  # «в карточке» does not answer «можно картой?»
    stems = {w[:5] for w in re.findall(r"[a-zа-я0-9]{3,}", hay)}
    return [q for q in subqs if not any(k in stems for k in q_keywords(q))]


# Every label template, by tool. A label is built AFTER the step from what it really did: the tool, its real
# arguments and the real result counts (wave 6, H). Fields: {q} query, {qty} quantity, {n} count, {name} offer name.
STEP_LABELS: dict[str, dict[str, str]] = {
    "catalog_search": {"ok": "Каталог по запросу «{q}»: найдено линеек {n}", "empty": "В каталоге по запросу «{q}» ничего нет"},
    "lookup_list": {"ok": "Проверил позиции: найдено {n} из {total}", "empty": "Проверил позиции: в каталоге не найдены"},
    "line_variants": {"ok": "Проверил редакции и сроки: вариантов {n}", "empty": "Проверил редакции и сроки: такого варианта нет"},
    "pick_offer": {"ok": "Подобрал позицию: {name}", "empty": "Точной позиции нет: {why}"},
    "price_offer": {"ok": "Посчитал цену: {name}", "empty": "Цену не посчитать: {why}"},
    "need_variants": {"ok": "Подобрал варианты под задачу: {n}", "empty": "Вариантов с ценой под задачу нет"},
    "find_analogs": {"ok": "Нашёл аналоги: {n}", "empty": "Аналогов в каталоге нет"},
    "kb_search": {"ok": "База знаний: найдено записей {n}", "empty": "В базе знаний ответа нет"},
    "kp_draft": {"ok": "Собрал черновик КП: позиций {n}", "empty": "КП не собран: {why}"},
    "handoff": {"ok": "Передал диалог менеджеру", "empty": "Диалог не передан: {why}"},
    "product_page": {"ok": "Прочитал карточку товара: фрагментов {n}", "empty": "Отвечаю по каталогу"},
    "need_categories": {"ok": "Определил задачу: {name}", "empty": "Задача не определена"},
    "checker": {"ok": "Проверил ответ: исправляю", "empty": "Проверил ответ: исправляю"},
    "guard": {"ok": "Проверил ответ по правилам магазина", "empty": "Проверил ответ по правилам магазина"},
}
_WHY = {"no_match": "такого значения нет", "no_price": "цена по запросу", "quantity_out_of_band": "другое количество",
        "ambiguous": "нужно уточнение"}


def _short(x: object, n: int = 50) -> str:
    t = " ".join(str(x or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def step_label(tool: str, args: dict, data: dict | None = None, ok: bool = True) -> str:
    """A human line for a tool step, from the real arguments and the real result (data = the tool's JSON for the
    model). Without data (a call not run yet) only a neutral line of the tool."""
    a = args or {}
    t = STEP_LABELS.get(tool)
    if t is None:
        return "Работаю над ответом"
    if data is None:
        return {"catalog_search": "Ищу в каталоге", "lookup_list": "Проверяю позиции", "kb_search": "Ищу в базе знаний",
                "kp_draft": "Проверяю данные для КП", "handoff": "Проверяю, нужен ли менеджер"}.get(
            tool, t["ok"].split(":")[0].split(" {")[0])
    d = data or {}
    if not ok or d.get("error"):
        why = _short(str(d.get("error") or "ошибка").split(":")[0], 60)
        return t["empty"].format(q=_short(a.get("query")), n=0, why=why, name="", total=0)
    fields: dict = {"q": _short(a.get("query")), "qty": a.get("quantity") or ""}
    if tool == "catalog_search":
        fields["n"] = len(d.get("lines") or [])
    elif tool == "lookup_list":
        items = d.get("items") or []
        fields["total"] = len(items)
        fields["n"] = sum(1 for i in items if i.get("status") not in ("not_found", None))
    elif tool == "line_variants":
        fields["n"] = d.get("n_offers") or len(d.get("offers") or [])
        if d.get("status") == "no_match":
            return t["empty"]
    elif tool in ("pick_offer", "price_offer"):
        st = d.get("status")
        if st != "exact":
            return t["empty"].format(why=_WHY.get(st, st or "нет данных"))
        fields["name"] = _short((d.get("offer") or {}).get("name"), 60)
    elif tool == "need_variants":
        fields["n"] = len(d.get("variants") or [])
    elif tool == "find_analogs":
        fields["n"] = len(d.get("lines") or [])
    elif tool == "kb_search":
        fields["n"] = len(d.get("entries") or [])
    elif tool == "kp_draft":
        if d.get("status") != "draft":
            return t["empty"].format(why="нет данных")
        fields["n"] = d.get("positions") or 0
    elif tool == "handoff":
        if d.get("status") != "queued":
            return t["empty"].format(why="нет причины")
    elif tool == "product_page":
        if d.get("status") != "ok":
            return t["empty"]
        fields["n"] = len(d.get("facts") or []) + len(d.get("snippets") or [])
    elif tool == "need_categories":
        fields["name"] = _short(d.get("need"), 60)
    if fields.get("n", 1) == 0 and "{n}" in t["ok"]:
        return t["empty"].format(**{"q": fields["q"], "why": "", "name": "", "total": fields.get("total", 0), "n": 0})
    return t["ok"].format(**{"q": "", "n": 0, "name": "", "total": 0, **fields})
