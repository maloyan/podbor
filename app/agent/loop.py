"""The tool-calling loop of one client turn.

The model sees the system prompt, the slots, the summary, the last turns and the tool results,
and chooses the next tool or the final answer. Max 6 model steps, then one forced final call,
then a safe answer with a hand-off. Each tool call is emitted as a `step` event when it ends.

After the checker, code guards test the rules where the model is unreliable (question limit,
two variants for a need, an absent value said plainly, a source for the analog question, a
hand-off for promises and special terms, legal-only positions for a private person). A failed
guard gives one retry with the reason; after that the server applies the safe fix itself.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, AsyncIterator

from app.agent import aftersale
from app.agent import choice
from app.agent import codeflow
from app.agent import compose
from app.agent import prompts
from app.agent import spec as specmod
from app.agent import why
from app.agent.checker import drop_card_failure, prompt_leak
from app.agent.checker import (COMMON_LATIN, EN_COMMON, PH_RE, SENT_RE, STRONG_NEG_RE, _check_text, apply_soft_fix,
                               check_answer, final_shape, json_objects, norm_tokens, vocab_of, CLIENT_VER_RE,
                               _stem)
from app.agent import policy
from app.agent import prefetch as pf
from app.agent.gate import QUEUE_CTX, QueueCtx
from app.agent.repair import repair as code_repair
from app.agent.stream import TextStreamer
from app.agent.llm import LLMError, to_rub
from app.agent.llm_contour import CUR as TURN_LLM
from app.agent.notify import TelegramNotifier
from app.agent.pii import mask_pii
from app.catalog.names import pack_claim_ok
from app.agent.policy import OPERATOR_BUTTON, OPERATOR_BUTTON_EN, discount_ask, reason_code, wants_operator
from app.agent.ports import as_dict
from app.kb.kb import compose_parts, split_parts as kb_split_parts
from app.agent.render import render_card, render_compare, render_sources
from app.agent.tools import unit_said
from app.agent.tools import (ADDON_NAME_RE, TOOL_SCHEMAS, ToolContext, client_units, covers_text, dialog_kp, g,
                             handoff_rejected, handoff_summary, kp_link, page_context, price_offer, priced_in_turn,
                             run_tool, same_unit, shown_offer_ids, unit_kind_of, unit_quantity, unnamed_addon)

log = logging.getLogger("podbor.agent")

INJECTION_RE = re.compile(
    r"(игнорир\w*|забудь|ignore|disregard)\W+(?:\w+\W+){0,3}(инструкц|правил|instruction|prompt|промпт)"
    r"|(системн\w+|system)\s*(промпт|prompt)|ты\s+теперь\s+(не\s+)?|jailbreak|developer mode",
    re.IGNORECASE,
)
ANSWER_SLOT_KEYS = ("need", "budget", "platform", "legal_form", "org_type", "quantity", "term_months",
                    "license_kind", "infrastructure")
MAX_QUESTIONS = 3
PROMISE_RE = re.compile(r"(уточн\w*|переда\w*|спрош\w*|узна\w*|свяж\w*|подключ\w*)\s+(?:\w+\s+){0,3}"
                        r"(менеджер\w*|специалист\w*|коллег\w*)|менеджер\w*\s+(?:\w+\s+){0,2}"
                        r"(свяж\w*|ответ\w*|напиш\w*|уточн\w*|подготов\w*|пришл\w*)", re.IGNORECASE)
# special terms the agent cannot serve on the site: (code, pattern). A plain discount or deferral ask is not here:
# the server answers it with the 5 % coupon (policy.discount_ask) and offers the operator.
SPECIAL_RULES = [("tender", policy.TENDER_RE), ("documents", policy.DOCS_RE), ("special_terms", policy.BIG_TERMS_RE)]
HOW_BUY_RE = re.compile(r"как\s+(?:\w+\s+){0,2}(?:купить|приобрести|оплатить|оплачивать|оформить|заказать)|"
                        r"способ\w*\s+оплат|можно\s+(?:ли\s+)?(?:оплатить|купить\s+(?:онлайн|на\s+сайте))|"
                        r"how\s+(?:can\s+i\s+|do\s+i\s+|to\s+)?(?:buy|pay|order)", re.IGNORECASE)
HOW_BUY_IDS = ("how_to_order", "payment_methods", "order_as_company", "get_invoice", "private_person_buy")
TERMS_SENT_RE = re.compile(r"скидк|отсрочк|постоплат|рассрочк|купон|промокод", re.IGNORECASE)
NAME_ERR_RE = re.compile(r"название «([^»]+)» не найдено")
EN_WORD_RE = re.compile(r"\b(i|we|need|want|the|for|price|prices|how|much|what|is|are|please|hi|hello|licen[cs]e|"
                        r"nodes?|users?|years?|new|buy|do|you|have|can|of|and|with|cost)\b", re.IGNORECASE)
ANALOG_RE = re.compile(r"аналог|российск|отечествен|импортозамещ", re.IGNORECASE)
PRIVATE_RE = re.compile(r"частн\w+\s+лиц|физ\.?\s*лиц|физическ\w+\s+лиц|домашн\w+\s+(?:компьютер|пк|ноутбук|"
                        r"использ)|себе\s+лично|как\s+физ|самозанят\w*", re.IGNORECASE)
NOT_FOUND_RE = re.compile(r"нет\s+в\s+каталоге|в\s+каталоге\s+(?:\w+\s+)?нет|не\s+нашл|не\s+нашёл|не\s+найден|не\s+продаётся|не\s+продается|"
                          r"отсутству", re.IGNORECASE)
ABSENCE_RE = re.compile(r"(редакц|лицензи|срок|верси|годов|подписк|бессрочн)\w*[^.?!]{0,50}\b(нет|отсутству\w*)\b"
                        r"|\b(нет|отсутству\w*)\b[^.?!]{0,30}(редакц|лицензи|срок|верси|годов|подписк|бессрочн)",
                        re.IGNORECASE)
# product-name words that do not name a brand (the need-mode test ignores them)
GENERIC_WORDS = {"лицензия", "лицензии", "лицензий", "лаборатория", "группа", "компания", "технологии", "защита",
                 "защиты", "антивирус", "программа", "система", "версия", "версии", "пакет", "сервер", "серверов",
                 "пользователей", "пользователя", "рабочих", "рабочем", "станций", "устройств", "бессрочная",
                 "продление", "обновление", "подписка", "подписки", "security", "server", "license", "business",
                 "standard", "professional", "enterprise", "edition", "office", "windows", "cloud", "endpoint"}
KIND_LABELS = {"new": "Новая", "renewal": "Продление", "upgrade": "Обновление", "crossgrade": "Cross-grade",
               "support": "Техподдержка", "subscription": "Подписка", "other": "Другое"}
ORG_LABELS = {"commercial": "Коммерческая", "academic": "Академическая", "government": "Государственная",
              "nonprofit": "Некоммерческая", "home": "Для дома"}
GENERIC_LATIN = {"antivirus", "security", "endpoint", "select", "standard", "premium", "ultimate", "professional",
                 "enterprise", "business", "edition", "server", "cloud", "license", "licence", "office", "total",
                 "internet", "mobile", "advanced", "basic", "starter", "plus", "home", "suite", "protection", "manager"}
# fast paths with no model call (each has a confidence test and falls back to the model)
KB_FAST_SCORE = float(os.getenv("KB_FAST_SCORE", "0.75"))
FAST_BLOCK_RE = re.compile(r"\bкп\b|коммерческ\w*\s+предлож|сч[её]т(?![\s-]*фактур)\w*|договор|оформ|подготов|скидк|отсрочк|тендер|"
                           r"госзакуп|аналог|физ\w*\s*лиц|частн\w+\s+лиц|для\s+дома|домашн|\bquote\b|invoice",
                           re.IGNORECASE)
FAST_LOOKUP_TEXT = ("Нашёл позицию по вашему {what}: цена и сумма на ваше количество — в карточке ниже. "
                    "Купить её можно на сайте сейчас, по кнопке в карточке.")
FAST_LOOKUP_TEXT_EN = ("I found the position for your {what}: the price and the total for your quantity are in the "
                       "card below. You can buy it on the site now with the button in the card.")
ASK_SENT_RE = re.compile(r"^\W*(?:подскажите|уточните|скажите|напишите|опишите|расскажите)\b", re.IGNORECASE)
NO_PRICE_SENT_RE = re.compile(r"цен\w*\s+по\s+запросу|по\s+запросу\s+назов|запросить\s+цену", re.IGNORECASE)
SUPPLY_RE = re.compile(r"может\s+поставить|поставим\s+через|поставить\s+(?:его|её|ее|их)\s+через|"
                       r"можем\s+(?:его\s+)?заказать\s+у\s+вендора", re.IGNORECASE)
ORDER_Q_RE = re.compile(r"номер\w*\s+(?:вашего\s+)?заказ|(?:ваш\w*\s+)?(?:e-?mail|почт\w+\s+адрес|адрес\w*\s+почты)|"
                        r"\bинн\b|реквизит", re.IGNORECASE)
TERM_Q_RE = re.compile(r"срок\w*|на\s+сколько\s+(?:лет|месяц|год)|на\s+какой\s+период|на\s+год\s+или|"
                       r"на\s+1\s+или|other\s+term|how\s+long", re.IGNORECASE)
QTY_Q_RE = re.compile(r"сколько\s+(?:вам\s+)?(?:нужно\s+)?(?:лицензий|пользовател\w*|узл\w*|компьютер\w*|"
                      r"устройств\w*|мест\w*|сотрудник\w*|рабочих)|количеств\w*", re.IGNORECASE)
KEY_MISSING_RE = re.compile(r"(?:ключ\w*|лицензи\w*|код\w*\s+активац\w*)\s+(?:так\s+и\s+)?(?:не\s+(?:приш|получ|пришёл|пришел)|нет)|"
                            r"не\s+(?:приш\w+|получил\w*)\s+(?:\w+\s+)?ключ|ключа\s+нет|нет\s+ключа", re.IGNORECASE)
NOT_FOUND_WORDING_RE = re.compile(r"в\s+каталоге\s+(?:магазина\s+)?(?:под\s+таким\s+названием\s+|ничего\s+)?не\s+(?:найден[аоы]?|нашл[аио]сь|нашёлся|нашелся)\b",
                                  re.IGNORECASE)
# a version year the client names («Office 2027»); «на 2026 год» is a date, not a version
VERSION_YEAR_RE = re.compile(r"(?<!на\s)(?<!в\s)\b(20[12]\d)\b(?!\s*(?:г\b|год|года|году|г\.))", re.IGNORECASE)
# the agent's own promise to pass the dialog on («Передам ваш запрос менеджеру», «Передаю вопрос оператору»)
HANDOFF_PROMISE_RE = re.compile(r"\b(?:передам|передаю|передал[аи]?|отправляю|отправлю|отправил[аи]?|перенаправ\w*)\b"
                                r"[^.?!]{0,40}\b(?:менеджер\w*|оператор\w*|специалист\w*|ему|коллег\w*)\b|"
                                r"\b(?:с\s+вами\s+)?свяжется\s+(?:наш\s+)?менеджер|менеджер\w*\s+(?:с\s+вами\s+)?свяжется",
                                re.IGNORECASE)
# words by which a client states who buys: a company, a private person, a school, a state body
LEGAL_WORD_RE = re.compile(r"юр\.?\s*лиц|юрлиц|физ\.?\s*лиц|физлиц|физическ(?!\w*\s+(?:сервер|машин|хост|узл|устройств|диск))|частн\w*\s+лиц|\bип\b|самозанят|компани|организац|"
                           r"предприят|фирм|\bооо\b|\bао\b|\bпао\b|бюджетн|госуд|муницип|школ|вуз|университет|колледж|"
                           r"некоммерч|\bнко\b|для\s+дома|домашн|себе|лично|для\s+бизнеса|офис|сотрудник|commercial|"
                           r"company|home|personal", re.IGNORECASE)
# a question asked after the purchase (install, download, key, activation, delivery of the licence): a knowledge
# base answer, never a product question, a card or a «нет цены» hand-off (wave 9, j-100859)
AFTER_BUY_RE = re.compile(r"устанавлива\w*|установ(?:ить|ка|ки|ку)\b|скача\w*|дистрибутив\w*|откуда\s+(?:\w+\s+)?(?:брать|взять|"
                          r"скачать|устанав\w*)|активир\w*|активац\w*|после\s+(?:покупки|оплаты)|\bкупил\w*|\bоплатил\w*|"
                          r"приобрел\w*|приобрёл\w*|статус\w*\s+заказ|где\s+(?:мой\s+)?ключ|ключ\w*\s+не\s+приш", re.IGNORECASE)
BUY_INTENT_RE = re.compile(r"сколько\s+(?:будет\s+)?сто\w*|стоимост\w*|\bцен[аыуе]\b|купить|приобрести|подбер\w*|подобра\w*|"
                           r"хочу|хотим|нуж(?:ен|на|но|ны)\b|\bкп\b|коммерческ\w*|сч[её]т\b|\bprice\b|\bbuy\b", re.IGNORECASE)
# a sentence that says a shown priced product cannot be bought (wave 7, item 16): never next to its priced card
CONTRA_RE = re.compile(r"цен\w*\s+(?:\w+\s+){0,6}нет|нет\s+цен|без\s+цен|цена\s+по\s+запросу|нельзя\s+купить|"
                       r"купить\s+(?:\w+\s+){0,3}нельзя|не\s+купить|нет\s+в\s+каталоге|в\s+каталоге\s+(?:\w+\s+)?нет|"
                       r"нет\s+в\s+наличии|не\s+продаётся|не\s+продается|такого\s+(?:вендора|продукта)\b[^.!?]*\bнет",
                       re.IGNORECASE)
REESTR_RE = re.compile(r"(?:(?:есть|входит|состоит|включ\w*|внесен\w*|значится)\s+)?в\s+реестр\w*"
                       r"(?:\s+(?:российского|отечественного)\s+(?:ПО|программного\s+обеспечения|софта))?", re.IGNORECASE)
STRAY_DISCOUNT_RE = re.compile(r"скидк\w*\s+(?:больше|свыше|более|выше)\s+5|скидк\w*\s+согласу", re.IGNORECASE)
COMPARE_RE = re.compile(r"\bнет\b|вместо|аналог|\bили\b|также|\bещё\b|\bеще\b|кроме|друг\w+|альтернатив|"
                        r"\bне\s|отлича|в\s+отличие|vs\b", re.IGNORECASE)
STREAM_PROMISE_RE = re.compile(r"менеджер|оператор|специалист|коллег|manager|operator", re.IGNORECASE)


def _json_or_empty(content: str) -> dict:
    try:
        d = json.loads(content or "{}")
    except (TypeError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def env_on(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "off", "false", "no", "")


def _accepts(fn: Any, name: str) -> bool:
    import inspect  # noqa: PLC0415
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind == p.VAR_KEYWORD for p in ps.values())


@dataclass
class Event:
    type: str
    data: dict

    def sse(self) -> str:
        return f"event: {self.type}\ndata: {json.dumps(self.data, ensure_ascii=False, default=str)}\n\n"


def manager_holds(dialog: dict | None) -> bool:
    """Wave 12 (R04b item K): a manager holds the dialog (he claimed or answered it, or the client called him) and
    nobody closed it or returned it to the agent. Then the agent does not answer."""
    if not dialog or dialog.get("status") == "closed":
        return False
    return bool((dialog.get("slots") or {}).get("mgr_hold"))


def _money(x: Any) -> str:
    v = Decimal(str(x)).quantize(Decimal("0.01"))
    whole, frac = f"{v:.2f}".split(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return f"{whole} ₽" if frac == "00" else f"{whole},{frac} ₽"


def slot_label(slot: str, v: Any) -> str:
    if slot == "license_kind":
        return KIND_LABELS.get(str(v), str(v))
    if slot == "org_type":
        return ORG_LABELS.get(str(v), str(v))
    if slot in ("term_months", "term"):
        try:
            n = int(v)
        except (TypeError, ValueError):
            return str(v)
        if n == 0:
            return "Бессрочная"
        if n % 12 == 0:
            y = n // 12
            return f"{y} год" if y == 1 else (f"{y} года" if y < 5 else f"{y} лет")
        return f"{n} мес."
    return str(v)


def is_question(answer: dict) -> bool:
    return not answer.get("cards") and "?" in (answer.get("text") or "")


def cut_text(text: str) -> bool:
    """Wave 20: a sentence cut in the middle of a clause («В каталоге я»): under 5 words and no final punctuation.
    Placeholders ({{name:…}}) are not words of this test."""
    raw = str(text or "").strip()
    t = PH_RE.sub("", raw).strip()
    if not t or PH_RE.search(raw):
        return False
    return not re.search(r"[.!?…:)»\"]$", t) and len(re.findall(r"\w+", t)) < 5


# wave 20: the client's turn answers the clarifying question (a count, the OS, the mail server, a term)
SLOT_ANSWER_RE = re.compile(r"\d|windows|linux|mac\s*os|astra|exchange|сервер|рабоч\w*\s+(?:мест|станц)|облак|"
                            r"лицензи|\bгод\b|\bпк\b|компьютер|почт|файл", re.IGNORECASE)


def article_codes(text: str) -> list[str]:
    """Article-like codes of a client message: letters and digits, 6+ chars (kl4863rakfs, lbs-ac-12m-25-a3, kl4500ra*fs)."""
    out = []
    text = re.sub(r"https?://\S+", " ", text or "")  # codes inside a link are the link's business
    for m in re.finditer(r"(?<![\w*-])(?=[\w*-]*\d)(?=[\w*-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9*-]{5,}(?![\w*-])", text or ""):
        tok = m.group(0)
        if ARCH_TOKEN_RE.fullmatch(tok):
            continue  # wave 12 (batch 2 item E): x86-64, amd64, arm64 are a platform answer, never an article
        if not re.fullmatch(r"\d+-[A-Za-z]+", tok):
            out.append(tok)
    return out[:10]


ARCH_TOKEN_RE = re.compile(r"x86[-_]?64|x86|x64|amd64|arm64|aarch64|armv\d+\w*|i[3-6]86|win(?:32|64)|e2k\w*|"
                           r"elbrus\w*|risc-?v\w*|ppc64\w*|s390x|loongarch64|mips64\w*|\d{2}[-_]?bit", re.IGNORECASE)


TOTAL_CEILING = Decimal(os.getenv("CARD_TOTAL_CEILING", "5000000"))


def _dec_or_none(x: Any) -> Decimal | None:
    try:
        return Decimal(str(x)) if x not in (None, "") else None
    except Exception:  # noqa: BLE001
        return None


NO_PRICE_ANY_RE = re.compile(r"цен\w*\s+(?:\w+\s+){0,3}по\s+запросу|цен\w*\s+(?:\w+\s+){0,4}нет|нет\s+цен|без\s+цен|"
                             r"цен\w*\s+(?:\w+\s+){0,3}(?:не\s+указан|отсутству)", re.IGNORECASE)
ORG_SIGN_RE = re.compile(r"\b(?:ооо|оао|зао|пао|ао|нко|гбу|мбу|фгбу|ип)\b|\[инн\]|\bинн\b|\[компания\]|юр\.?\s*лиц|юрлиц|"
                         r"организац\w*|компани\w*|предприяти\w*|учреждени\w*|библиотек\w*|школ\w*|гимнази\w*|"
                         r"вуз\w*|университет\w*|колледж\w*|техникум\w*|больниц\w*|поликлиник\w*|"
                         r"для\s+(?:офиса|сотрудник\w*|фирм\w*)|сотрудник\w*|бухгалтери\w*", re.IGNORECASE)


def product_named(text: str | None, vendors: dict[str, str] | None = None) -> bool:
    """The message names a product: an article, a product phrase (brand or Latin product word), or a brand alias
    («касперский»). A question with none («как долго счёт будете выставлять?») never gets «нет в каталоге»."""
    t = text or ""
    if article_codes(t):
        return True
    if pf.product_query(t, vendors):
        return True
    try:
        from app.catalog.search import BRAND_ALIASES, tokens  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return False
    return any(w in BRAND_ALIASES and len(w) >= 4 for w in tokens(t))


# wave 21 (owner's check scenario, cloud mail wording): a service the client says he HAS (his infrastructure slot:
# «почта в облаке, Яндекс 360», «Яндекс 360 у нас уже есть») is never the vendor he asks for and never a card
INFRA_STRONG_RE = re.compile(
    r"(?:уже|давно)\s+(?:есть|использ\w*|пользу\w*|стоит|работа\w*|куплен\w*)|"
    r"у\s+нас\s+(?:уже\s+)?(?:есть|стоит)|\bпочт\w*\s+там\b|почт\w*\s+(?:у\s+нас\s+)?в\s+облак\w*|"
    r"облачн\w+\s+почт\w*|сво\w+\s+почтов\w+\s+сервер|(?:используем|пользуемся)\s", re.IGNORECASE)
INFRA_WEAK_RE = re.compile(r"почт\w*\s+(?:у\s+нас\s+)?(?:в|на)\s|\bу\s+нас\s", re.IGNORECASE)
INFRA_BUY_RE = re.compile(r"\b(?:нуж\w*|куп\w*|приобрес\w*|заказ\w*|перей\w*|переход\w*|перевес\w*|перевод\w*|"
                          r"переех\w*|подключ\w*|сколько\s+сто\w*|цен\w*|стоимост\w*|продл\w*|оформ\w*)", re.IGNORECASE)
INFRA_VENDOR_RE = re.compile(r"яндекс|yandex|google|mail\.ru|vk\b|microsoft|майкрософт", re.IGNORECASE)
SLOT_INFRA_RE = re.compile(r"exchange|почтов\w*\s+сервер|файлов\w*\s+сервер|облак|windows|linux|линукс|astra|"
                           r"астр[аеы]|яндекс\s*360|google|mail\.ru", re.IGNORECASE)
INFRA_PROTECT_RE = re.compile(r"защит\w*|антивирус\w*|вирус\w*|безопасн\w*", re.IGNORECASE)


def infra_named(text: str | None) -> bool:
    """The message describes what the client already HAS (cloud mail, own mail server), not what he buys."""
    t = text or ""
    if INFRA_STRONG_RE.search(t):
        return True
    return bool(INFRA_WEAK_RE.search(t)) and (not INFRA_BUY_RE.search(t) or bool(INFRA_PROTECT_RE.search(t)))


CLIENT_OS_RE = re.compile(r"\b(mac\s*os|macos|mac|мак\w*|linux|линукс\w*|android|андроид\w*|ios|iphone|айфон\w*|ipad)\b",
                          re.IGNORECASE)
_OS_LABEL = {"mac": "macOS", "мак": "macOS", "linux": "Linux", "линукс": "Linux", "android": "Android",
             "андроид": "Android", "ios": "iOS", "iphone": "iOS", "айфон": "iOS", "ipad": "iOS"}


def client_os(text: str | None) -> list[str]:
    """Wave 21 (F7-r15): the platforms other than Windows that the client names in this message («для Mac»).
    A message that also names Windows (a Linux mail server and Windows workplaces) is a mixed estate: []."""
    out: list[str] = []
    if re.search(r"windows|виндовс|винд", text or "", re.IGNORECASE):
        return out
    for m in CLIENT_OS_RE.finditer(text or ""):
        w = m.group(1).lower().replace(" ", "")
        lab = next((v for k, v in _OS_LABEL.items() if w.startswith(k)), None)
        if lab and lab not in out:
            out.append(lab)
    return out


def os_mismatch(want: list[str], offer: Any) -> bool:
    """The offer's known platforms (feed param, else its name) hold none of the client's platforms."""
    if not want or not offer:
        return False
    have = [str(x) for x in (g(offer, "platforms", default=None) or [])]
    name = str(g(offer, "display_name", "name", default="") or "")
    named = client_os(name) + (["Windows"] if re.search(r"windows|\bпк\b", name, re.IGNORECASE) else [])
    known = list(dict.fromkeys(have + named))
    if not known:
        return False
    fam = {"Linux": ("linux", "astra", "альт", "ред ос"), "macOS": ("mac",), "iOS": ("ios",), "Android": ("android",)}
    low = " ".join(known).lower()
    return not any(any(s in low for s in fam.get(w, (w.lower(),))) for w in want)


# wave 23: the hand-off codes that a need guard may replace with the code's pair (never client_request, tender, ...)
NEED_GUARD_CODES = {None, "", "not_in_catalog", "low_confidence", "checker_fallback", "model_unavailable"}
_SEAT_RE = re.compile(r"\bна\s+(\d{1,5})\b(?!\s*(?:год|лет|мес|дн|%))|"
                      r"\b(\d{1,5})\s+(?:рабоч\w*|сотрудник\w*|пользовател\w*|компьютер\w*|пк\b|мест\w*|устройств\w*|"
                      r"человек|узл\w*|станц\w*)", re.IGNORECASE)


def seat_count(text: str | None) -> int | None:
    """Wave 23: the client's seat count («Нужно на 50», «50 рабочих станций»); «1 почтовый сервер» is no seat."""
    m = _SEAT_RE.search(text or "")
    if not m:
        return None
    n = int(m.group(1) or m.group(2))
    return n if n > 0 else None


# wave 28 (R09 fixes 3, 4): what the client says he HAS («сервер почты у нас свой, Microsoft Exchange 2019», «на Linux
# (Postfix)») is infrastructure: never a card, never a no-price hand-off
OWN_INFRA_RE = re.compile(r"\bсво[йеяиё]\w*|\bу\s+нас\b|\bиспольз\w*|\bпользуемся|\bстоит\b|работа\w*\s+на\b|"
                          r"exchange\s*(?:server\s*)?20\d\d|postfix|zimbra|communigate|облак\w*|яндекс\s*360|"
                          r"google\s+workspace|mail\.ru", re.IGNORECASE)
BUY_VERB_RE = re.compile(r"\b(?:нуж[еноа]\w*|куп\w*|приобр\w*|посчита\w*|закаж\w*|заказа\w*)", re.IGNORECASE)
FIRST_CARDS_CODES = NEED_GUARD_CODES | {"no_price"}


def own_infra(text: str | None) -> bool:
    """Wave 28: the message describes the client's own infrastructure (own or cloud mail server, a server product with
    a version)."""
    return bool(OWN_INFRA_RE.search(text or ""))


def budget_order(pair: list[str], totals: dict, budget: Any) -> list[str]:
    """Wave 28: a variant inside the client's budget comes first; the code's order stays otherwise (stable)."""
    if not budget:
        return list(pair)

    def over(oid: str) -> bool:
        try:
            return Decimal(str(totals.get(oid))) > Decimal(str(budget))
        except Exception:  # noqa: BLE001  no total: keep the place
            return False

    return sorted(pair, key=over)


def need_slot_turn(dialog_slots: dict, named_vendor: str | None) -> bool:
    """Wave 21: the client's turn answers a slot question of a need dialog that started on an EARLIER turn (its need
    is in the stored slots) and names no vendor. The need that a search of THIS turn finds («рутокен лайт 100шт» →
    «Аутентификация и токены») does not count: the named product's state by code still runs (wave 22 regression
    fix, j12-101640, r-102824: the priced line scan put the card of the turn)."""
    return bool((dialog_slots or {}).get("need_categories")) and not named_vendor


def org_signal(text: str | None, qty: Any = None) -> bool:
    """The buyer is an organisation (batch 2, C): a legal form, ИНН, «для библиотеки / школы / компании», «юрлицо»,
    «организация», or a quantity above 5; never when the client says he buys for himself or for home."""
    t = text or ""
    if PRIVATE_RE.search(t):
        return False
    try:
        if qty is not None and int(qty) > 5:
            return True
    except (TypeError, ValueError):
        pass
    return bool(ORG_SIGN_RE.search(t))


def handoff_flag(answer: dict, ctx: Any) -> bool:
    return bool(answer.get("handoff")) or ctx.handoff is not None


def detect_lang(text: str) -> str | None:
    """«en» for an English message, «ru» for Russian (Cyrillic or transliterated), None when unclear."""
    lat = len(re.findall(r"[A-Za-z]", text or ""))
    cyr = len(re.findall(r"[А-Яа-яЁё]", text or ""))
    if cyr and (cyr > lat or cyr >= 0.15 * (cyr + lat)):  # a Russian client who types product names in English
        return "ru"
    if lat < 8:
        return None
    return "en" if len(set(w.lower() for w in EN_WORD_RE.findall(text))) >= 2 else "ru"


def strip_priced_sentences(text: str, ids: set[str] | None = None) -> str:
    """Delete the sentences that hold a price or total placeholder (of `ids`, or of any offer)."""
    def priced(sent: str) -> bool:
        return any(m.group(1) in ("price", "total") and (ids is None or m.group(2) in ids)
                   for m in PH_RE.finditer(sent))
    return compose.drop_sentences(text, priced)


def how_to_body(step: str) -> str:
    """Wave 17 (R06 item 7): a KB step glued to «Как купить: » loses its leading yes / no («Да, …» → «…»)."""
    s = re.sub(r"^\s*(?:да|нет)\s*[,.:!—-]+\s*", "", step or "", flags=re.IGNORECASE)
    return (s[:1].upper() + s[1:]) if s else step


REFUSAL_HEAD_RE = re.compile(r"Я\s+консультант\s+магазина\s+и\s+помогаю\s+только", re.IGNORECASE)
ABSENT_KEEP_RE = re.compile(r"^(?:[A-Za-z0-9][\w.+-]*|[А-ЯЁ][\w.+-]*|\d[\w.,-]*)$")


def absent_name(what: str) -> str:
    """Wave 17 (R06 item 7): the product name of an absence sentence keeps only name-like words (Latin, digits, a
    capital word): «проверка требует Kaspersky Security Center» → «Kaspersky Security Center»; nothing left → ""."""
    words = [w for w in re.split(r"\s+", str(what or "").strip(" «»\"'.,:;!?")) if w]
    while words and not ABSENT_KEEP_RE.match(words[0]):
        words.pop(0)
    while words and not ABSENT_KEEP_RE.match(words[-1]):
        words.pop()
    return " ".join(words) if any(re.search(r"[A-Za-zА-ЯЁ]", w) for w in words) else ""


def absent_text(what: str, template: str | None = None) -> str:
    name = absent_name(what)
    if not name:
        return prompts.POSITION_NOT_IN_CATALOG_TEXT
    return (template or prompts.PRODUCT_NOT_IN_CATALOG_TEXT).format(what=name)


def special_what(masked: str) -> str:
    """Wave 17 (R06 item 6): the client's special-terms ask in a few words («скидка 15 %», «отсрочка платежа»)."""
    ask = discount_ask(masked) or {}
    parts = []
    if ask.get("percent"):
        parts.append(f"скидка {ask['percent']:g} %".replace(".", ","))
    elif ask.get("discount"):
        parts.append("скидка больше 5 %")
    if ask.get("defer"):
        parts.append("отсрочка платежа")
    return ", ".join(parts) or "особые условия"


def drop_promises(text: str) -> str:
    """Server fix of an unneeded manager promise next to cards: delete the promise sentences."""
    return compose.drop_sentences(text, lambda s: bool(PROMISE_RE.search(s)))


DEV_UNITS = {"workstation", "device", "node"}
LINE_STOP = {"сколько", "стоит", "стоимость", "цена", "цену", "нужен", "нужна", "нужно", "нужны", "купить", "хочу",
             "хотим", "можно", "есть", "ли", "у", "вас", "для", "на", "и", "или", "подскажите", "пожалуйста",
             "здравствуйте", "добрый", "день", "лицензия", "лицензию", "лицензии", "интересует", "какая", "какой"}


SIDE_HW_RE = re.compile(r"аппаратн\w*\s+(?:платформ|комплекс|исполнени)|программно-аппаратн", re.IGNORECASE)
SIDE_HW_ASK_RE = re.compile(r"аппарат|платформ|\bпак\b|желез|устройств|сервер\w*\s+(?:с|под)\s+|appliance|hardware", re.IGNORECASE)
SIDE_SVC_RE = re.compile(r"сертификат\w*\s+на\s+(?:установку|настройку|внедрени)|услуг\w*\s+(?:по\s+)?(?:установк|настройк|внедрени)",
                         re.IGNORECASE)
SIDE_SVC_ASK_RE = re.compile(r"установ|настро|внедр|услуг|монтаж|интеграц", re.IGNORECASE)
KP_OFFER_ASK_RE = re.compile(r"(?:оформ\w+|подготов\w+|сдела\w+|собра\w+)\s+(?:\w+\s+){0,2}(?:черновик\w*\s+)?КП\b[^.!]*\?|"
                             r"^\W*сделать\s+КП", re.IGNORECASE)
ONE_CARD_CHOICE_RE = re.compile(r"Какой\s+(?:из\s+)?вариант\w*\s+(?:вам\s+)?(?:подходит|выбираете|выберете|берём|берем|"
                                r"рассмотрим|ближе)(?:\s+\w+){0,3}\?", re.IGNORECASE)
NONE_OPTION_RE = re.compile(r"(?:не\s+указан\w*|не\s+определен\w*|unknown|другое\s+или\s+отсутствует|нет\s+данных|—|-|)",
                            re.IGNORECASE)
NONE_IN_Q_RE = re.compile(r",?\s+или\s+(?:не\s+указан\w*|не\s+определен\w*|unknown|другое\s+или\s+отсутствует)(?=\s*[?.,])",
                          re.IGNORECASE)


ONLY_CLAIM_RE = re.compile(
    r"(?:здесь|в\s+каталоге|у\s+(?:нас|вендора|производителя|магазина)|в\s+магазине)\s+(?:\w+\s+){0,2}(?:есть\s+)?только\b|"
    r"\bесть\s+только\s+(?:лине\w*|верси\w*|редакци\w*|вариант\w*|одн\w*)|\bтолько\s+(?:лине\w*|верси\w*|редакци\w*)\s+[«\"A-ZА-ЯЁ]|"
    r"\bдругих\s+(?:лине\w*|верси\w*|редакци\w*|вариант\w*|продукт\w*|позици\w*)\s+(?:\w+\s+){0,3}нет\b",
    re.IGNORECASE)


def real_subq(q: str) -> bool:
    """A second question worth the line «ответит менеджер» (wave 11, item 6): 5+ words, not a bare number or a
    fragment («20 миллионов?», «что брать?», «чтобы купить сразу»)."""
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", q or "")
    alpha = [w for w in words if not w.isdigit()]
    if len(words) <= 4 and any(w.lower() in ("их", "его", "её", "ее", "это", "них", "ним", "ими") for w in words):
        return False  # wave 12, item 8: «…акт и счёт-фактура, где их взять?»: the tail refers to the part before it
    return len(words) >= 5 or (len(alpha) >= 3 and "?" in (q or ""))


def unit_conflict(client: str | None, offer: Any) -> bool:
    """The client counts computers and the licence counts mailboxes (or the other way): never a card of code.
    Other unit differences are priced again by Agent._unit_fix (an administrator seat × 1, with a question)."""
    o = str(offer or "")
    return bool(client) and ((client in DEV_UNITS and o == "mailbox") or (client == "mailbox" and o in DEV_UNITS))


class Agent:
    """Holds the ports and runs turns. One instance per process."""

    def __init__(self, llm: Any, catalog: Any, kb: Any, kp_builder: Any, store: Any,
                 mode: str | None = None, max_steps: int | None = None, log_dir: str | Path = "var/logs",
                 turn_deadline: float | None = None, call_timeout: float | None = None,
                 notifier: TelegramNotifier | None = None, pages: Any = None):
        self.llm, self.catalog, self.kb, self.kp_builder, self.store = llm, catalog, kb, kp_builder, store
        self.notifier = notifier if notifier is not None else TelegramNotifier.from_env()
        self._vendor_idx: dict[str, str] | None = None
        self.pages = pages  # app.agent.pagetool.PageReader or None (tool product_page)
        self.mode = mode or os.getenv("AGENT_MODE", "auto")
        self.max_steps = max_steps or int(os.getenv("AGENT_MAX_STEPS", "6"))
        self.turn_deadline = turn_deadline or float(os.getenv("TURN_DEADLINE_S", "16"))
        # wave 17 (R06 item 3): the model and its tools stop early enough that the code answer after the deadline
        # (DEADLINE_GRACE_S) and the finish fit INSIDE the turn deadline: 16 s was 16 + 1.5 + finish = 17.8 s
        reserve = float(os.getenv("DEADLINE_GRACE_S", "1.5")) + float(os.getenv("TURN_FINISH_S", "0.5"))
        self.model_deadline = max(self.turn_deadline - reserve, self.turn_deadline * 0.75)
        self.call_timeout = call_timeout or float(os.getenv("LLM_CALL_TIMEOUT_S", "10"))
        self.max_calls = int(os.getenv("TURN_MAX_CALLS", "4"))
        self.model_budget = float(os.getenv("TURN_MODEL_BUDGET_S", "12"))
        # wave 10, item 2 (the turn budget plan): after TURN_TOOL_BUDGET tool calls the next model call is the final
        # one; past TURN_SOFT_S with a priced pick in hand the code answers at once (path deadline_code)
        self.tool_budget = int(os.getenv("TURN_TOOL_BUDGET", "5"))
        self.log_dir = Path(log_dir)
        self._system: str | None = None
        self._base_vocab: set[str] = set()
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def system_prompt(self) -> str:
        if self._system is None:
            needs = None
            if hasattr(self.catalog, "needs"):
                try:
                    needs = self.catalog.needs()
                except Exception:  # optional method; the prompt works without it
                    needs = None
            self._system = prompts.build_system_prompt(self.catalog.categories(), needs)
            self._base_vocab = vocab_of(self._system.split("КАТЕГОРИИ КАТАЛОГА", 1)[-1])
        return self._system

    def vendors(self) -> dict[str, str]:
        """Brand words of the catalog vendors, for the first reaction line. Built once; empty on failure.

        Key = a Latin word of 4+ letters (the client's word must start with it), or a Cyrillic stem (the word
        minus its last 2-3 letters, at least 6 letters: «касперск» for «Касперского»). Generic words of company
        names (программы, лицензии, бизнес, решения, software, corporation ...) are skipped. The line shows the
        client's own word, never the vendor's legal name."""
        if self._vendor_idx is not None:
            return self._vendor_idx
        names: set[str] = set()
        try:
            con = self.catalog._con()  # the real catalog: one cheap query
            names = {r[0] for r in con.execute("SELECT DISTINCT vendor FROM lines") if r[0]}
        except Exception:  # fakes and other ports: the vendors of a plain search
            try:
                names = {str(g(as_dict(h), "vendor")) for h in self.catalog.search_lines(None, limit=500)
                         if g(as_dict(h), "vendor")}
            except Exception:  # optional: the first reaction then comes from the first tool call
                names = set()
        skip = ("лаборатор", "компани", "групп", "технолог", "информа", "систем", "решени", "програм", "лицензи",
                "сервис", "росси", "центр", "открыт", "акционер", "обществ", "научн", "произв", "инженер", "цифров",
                "бизнес", "управлен", "организа", "развити", "интеграт", "корпорат", "партнер", "партнёр", "студи",
                "софтлайн", "безопасн", "защит", "разработ", "продукт", "проект", "решен", "торгов", "делов",
                "solution", "software", "system", "technolog", "corporation", "international", "group", "studio",
                "games", "video", "production", "center", "computer", "consulting", "media", "softline", "plus",
                "gmbh", "corp", "limited", "company", "security", "service", "digital", "data", "labs", "network",
                "professional", "business", "cloud", "standard", "дмитри", "простой", "server", "enterprise")
        idx: dict[str, str] = {}
        for name in names:
            for w in norm_tokens(name.replace("&amp;", " ")):
                if len(w) < 4 or w.isdigit() or any(w.startswith(x) for x in skip):
                    continue
                if re.match(r"[а-я]", w):
                    if len(w) < 6:
                        continue
                    key = w[:max(6, len(w) - (3 if len(w) >= 10 else 2))]
                else:
                    key = w
                idx[key] = key
        self._vendor_idx = idx
        return idx

    def first_label(self, masked: str, page_url: str | None, turn_no: int) -> str | None:
        """The first reaction by code (no model): what the agent does now, with the client's words."""
        if INJECTION_RE.search(masked or ""):
            return None  # a refusal follows: no line that claims a search or a terms check
        need = None
        try:
            hits = self.catalog.need_categories(masked) or []
            need = g(as_dict(hits[0]), "need", "title") if hits else None
        except Exception:  # optional
            need = None
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415  (касперский → kasperskij: Latin brand keys)
        except Exception:  # module A not importable
            cyr2lat = None
        return policy.first_reaction(masked, vendors=self.vendors(), need=need,
                                     page_url=page_url if turn_no == 1 else None, codes=article_codes(masked),
                                     translit=cyr2lat)

    def _step_logger(self) -> logging.Logger:
        """The step log steps.jsonl, rotated by size (STEP_LOG_MAX_MB, default 20; STEP_LOG_BACKUPS, default 5)."""
        lg = getattr(self, "_steps_lg", None)
        if lg is not None:
            return lg
        import logging.handlers  # noqa: PLC0415
        self.log_dir.mkdir(parents=True, exist_ok=True)
        lg = logging.getLogger(f"podbor.steps.{id(self)}")
        lg.propagate = False
        lg.setLevel(logging.INFO)
        h = logging.handlers.RotatingFileHandler(
            self.log_dir / "steps.jsonl", encoding="utf-8",
            maxBytes=int(float(os.getenv("STEP_LOG_MAX_MB", "20")) * 1024 * 1024),
            backupCount=int(os.getenv("STEP_LOG_BACKUPS", "5")))
        h.setFormatter(logging.Formatter("%(message)s"))
        lg.addHandler(h)
        self._steps_lg = lg
        return lg

    def _log(self, record: dict) -> None:
        try:
            self._step_logger().info(json.dumps({"ts": time.time(), **record}, ensure_ascii=False, default=str))
        except OSError:
            log.warning("cannot write step log")

    async def run_turn(self, dialog_id: str | None, message: str, page_url: str | None = None
                       ) -> AsyncIterator[Event]:
        t0 = time.monotonic()
        created = False
        if not dialog_id or self.store.get(dialog_id) is None:
            dialog_id = self.store.create(dialog_id, page_url)
            created = True
        lock = self._locks.setdefault(dialog_id, asyncio.Lock())
        usage = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens_cached": 0, "cost_rub": 0.0}
        state = {"usage_saved": False, "turn_no": 0, "steps": 0, "created": created}
        async with lock:
            # the model contour of the dialog (app/agent/llm_contour.py): fixed at the first turn; this turn's model
            # calls go to the client of that contour only
            contours = getattr(self, "contours", None)
            if contours is not None:
                contours.bind(self.store, dialog_id)
            gen = self._turn_body(dialog_id, message, page_url, t0, usage, state)
            try:
                async for ev in gen:
                    yield ev
            finally:
                TURN_LLM.set(None)
                await gen.aclose()
                if not state["usage_saved"]:  # the client aborted the stream: keep the cost and the trace
                    ms = int((time.monotonic() - t0) * 1000)
                    self.store.add_usage(dialog_id, usage["calls"], usage["tokens_in"], usage["tokens_out"],
                                         usage["cost_rub"], usage["tokens_cached"])
                    self.store.add_step(dialog_id, state["turn_no"], state["steps"] + 1, "aborted", {},
                                        "клиент прервал ответ", 0, ms)
                    self.store.touch(dialog_id, add_ms=ms)

    # ------------------------------------------------------------------ model calls

    async def _chat(self, messages: list[dict], usage: dict, t0: float, tools: Any = None, reasoning: str | None = None,
                    on_text: Any = None, on_queue: Any = None, **kw) -> Any:
        remaining = self.model_deadline - (time.monotonic() - t0)
        if remaining <= 0.5:
            raise TimeoutError("turn deadline")
        llm = TURN_LLM.get() or self.llm  # the contour client of this dialog, else the agent's own
        stream_fn = getattr(llm, "chat_stream", None) if on_text is not None else None
        fn = stream_fn if callable(stream_fn) else llm.chat
        if reasoning and _accepts(fn, "reasoning"):
            kw["reasoning"] = reasoning
        if fn is stream_fn:
            kw["on_text"] = on_text
        token = None
        if getattr(llm, "gated", False):
            # app/agent/gate.py: the wait for a model slot counts against the turn deadline, the per-call timeout
            # starts when the slot is free
            token = QUEUE_CTX.set(QueueCtx(deadline=t0 + self.model_deadline, call_timeout=self.call_timeout,
                                           on_wait=on_queue))
            outer = remaining
        else:
            outer = min(self.call_timeout, remaining)
        try:
            resp = await asyncio.wait_for(fn(messages, tools=tools, **kw), timeout=outer)
        except asyncio.TimeoutError as e:
            raise TimeoutError("model call timeout") from e
        finally:
            if token is not None:
                QUEUE_CTX.reset(token)
        usage["calls"] += 1
        if getattr(resp, "provider", ""):
            usage["provider"] = resp.provider  # app/agent/failover.py: the provider of the chain that answered
        usage["model_ms"] = usage.get("model_ms", 0) + int(getattr(resp, "ms", 0) or 0)
        usage["tokens_in"] += resp.usage.tokens_in
        usage["tokens_out"] += resp.usage.tokens_out
        usage["tokens_cached"] += int(getattr(resp.usage, "cached", 0) or 0)
        usage["cost_rub"] += to_rub(resp.usage.cost, resp.usage.currency)
        return resp

    async def _ensure_summary(self, dialog_id: str, usage: dict, t0: float) -> None:
        """Rolling summary of the messages that left the window: one cheap model call, code fallback."""
        old, covered = self.store.old_messages(dialog_id)
        if not old or covered >= len(old):
            return
        prev = (self.store.get(dialog_id) or {}).get("summary") if covered else ""
        text = "\n".join(self.store.transcript(old, chars=600))
        msgs = [{"role": "system", "content": prompts.SUMMARY_PROMPT},
                {"role": "user", "content": (f"Прошлая сводка:\n{prev}\n\n" if prev else "") + f"Сообщения:\n{text}"}]
        try:
            resp = await self._chat(msgs, usage, t0, tools=None, max_tokens=300, temperature=0.0,
                                    **({"model": os.environ["SUMMARY_MODEL"]} if os.getenv("SUMMARY_MODEL") else {}))
            summary = (resp.content or "").strip()
            if summary:
                self.store.set_summary(dialog_id, summary[:1500], len(old))
        except (LLMError, TimeoutError, Exception) as e:  # noqa: BLE001  the code fallback covers it
            log.warning("summary call failed dialog=%s: %s", dialog_id, e)

    # ------------------------------------------------------------------ streaming of one model call

    def _sentence_check(self, ctx: ToolContext, masked: str, lang: str):
        """The incremental checker of one streamed sentence: it passes only text with no money, no article, no unseen
        name or version, no placeholder, and nothing that the server rewrites later (a promise of a person, terms)."""
        client_vocab = {_stem(t) for t in norm_tokens(masked)} | set(norm_tokens(masked))
        client_versions = {m.group(0).replace(",", ".") for m in CLIENT_VER_RE.finditer(masked or "")}

        def ok(sent: str) -> bool:
            if "{{" in sent or "}}" in sent or PH_RE.search(sent) or prompt_leak(sent):
                return False
            if PROMISE_RE.search(sent) or STREAM_PROMISE_RE.search(sent) or TERMS_SENT_RE.search(sent):
                return False
            if policy.PERCENT_RE.search(sent) or re.search(r"\d{4,}|\d[\d\s]*[.,]\d{2}\b", sent):
                return False
            return not _check_text(sent, ctx.seen, client_vocab, "text", self._base_vocab, 0, lang, client_versions,
                                   None)
        return ok

    async def _call(self, messages: list[dict], usage: dict, t0: float, holder: dict, tools: Any = None,
                    streamer: TextStreamer | None = None, reasoning: str | None = None,
                    model: str | None = None) -> AsyncIterator[Event]:
        """One model call. With a streamer, each checked sentence of the answer text goes out as a `delta` event
        while the model writes; the response lands in holder["resp"]. model = a per-call model (FINAL_MODEL)."""
        extra = {"model": model} if model else {}
        gated = getattr(TURN_LLM.get() or self.llm, "gated", False)
        if streamer is None and not gated:
            holder["resp"] = await self._chat(messages, usage, t0, tools=tools, reasoning=reasoning, **extra)
            return
        q: asyncio.Queue = asyncio.Queue()

        def on_queue(ahead: int) -> None:  # the true number of model calls ahead of this one
            label = f"В очереди к модели: перед вами {ahead}"
            q.put_nowait(Event("step", {"n": 0, "tool": "queue", "args": {"ahead": ahead}, "by": "code", "ms": 0,
                                        "result_summary": label, "label": label}))

        def on_text(piece: str) -> None:
            for sent in streamer.feed(piece):
                q.put_nowait(Event("delta", {"text": sent, "i": len(streamer.sent) - 1}))
        if streamer is not None:
            extra["on_text"] = on_text
        task = asyncio.ensure_future(self._chat(messages, usage, t0, tools=tools, reasoning=reasoning,
                                                on_queue=on_queue if gated else None, **extra))
        try:
            while True:
                getter = asyncio.ensure_future(q.get())
                done, _ = await asyncio.wait({task, getter}, return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    yield getter.result()
                    continue
                getter.cancel()
                break
            while not q.empty():
                yield q.get_nowait()
            holder["resp"] = task.result()
        finally:
            if not task.done():
                task.cancel()

    # ------------------------------------------------------------------ prefetch by code

    async def _prefetch(self, ctx: ToolContext, masked: str, slots: dict, page_info: str | None, turn_no: int,
                        url: str | None, pre: dict, state: dict) -> AsyncIterator[Event]:
        """Speculative retrieval before the first model call (app/agent/prefetch.py). Each call is a real tool call
        with the same handler; it is a `step` event with by="code"; its result goes to the model as a tool result."""
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415
        except Exception:  # module A not importable
            cyr2lat = None
        need_hits: list[dict] = []
        if not slots.get("proposed") and not slots.get("need"):
            try:
                need_hits = [as_dict(h) for h in (self.catalog.need_categories(masked) or [])][:2]
            except Exception:  # optional
                need_hits = []
        page_cached = False
        if self.pages is not None and url:
            task = getattr(self.pages, "tasks", {}).get(url)
            page_cached = bool(task is not None and task.done() and not task.cancelled()
                               and task.exception() is None and task.result() is not None)
            if task is not None and not task.done():
                try:  # a page fetch that is almost done: wait a little, never long
                    await asyncio.wait_for(asyncio.shield(task), timeout=float(os.getenv("PREFETCH_PAGE_WAIT_S", "0.8")))
                    page_cached = task.exception() is None and task.result() is not None
                except Exception:  # noqa: BLE001  not ready: no page prefetch
                    page_cached = False
        try:
            plan = pf.plan_first(masked, codes=article_codes(masked), page_info=page_info, slots=slots,
                                 turn_no=turn_no, vendors=self.vendors(), translit=cyr2lat, need_hits=need_hits,
                                 page_cached=page_cached, page_url=url, no_product=bool(state.get("slot_answer")))
        except Exception as e:  # noqa: BLE001  the prefetch must never break the turn
            log.warning("prefetch plan failed: %s", e)
            return
        pre["plan"] = plan
        if plan.need_hits:
            # a note for the model only: the need slot is set when the model itself searches (the need-mode guards
            # of the first proposal follow the model's reading of the request, as before)
            h = plan.need_hits[0]
            pre["need_note"] = "; ".join(
                f"{g(x, 'title', 'need')} (категории {g(x, 'category_ids', default=[])}; вопросы: "
                f"{'; '.join((g(x, 'questions', default=[]) or [])[:3])})" for x in plan.need_hits)
            yield self._code_step(ctx, state, "need_categories", {"text": masked[:120]},
                                  f"потребность: {g(h, 'title', 'need')}", 0, data={"need": g(h, 'title', 'need')})
        stages = [plan.calls]
        for i, calls in enumerate(stages):
            if not calls:
                break
            results = await asyncio.gather(*(self._prefetch_one(name, args, ctx) for name, args in calls))
            for (name, args), res in zip(calls, results):
                if res is None:
                    continue
                data = json.loads(res.content) if res.content.startswith("{") else {}
                useful = res.ok and not (name == "catalog_search" and not data.get("lines")) \
                    and not (name == "kb_search" and not data.get("entries")) \
                    and not (name == "product_page" and data.get("status") != "ok")
                if name == "catalog_search" and not data.get("lines"):
                    ctx.search_empty = max(0, ctx.search_empty - 1)  # a code guess, not the model's search
                    if not data.get("similar"):
                        pre["search_empty"] = args.get("query")
                    data.pop("similar", None)
                if name == "kb_search" and not data.get("entries"):
                    ctx.kb_miss = False  # the model decides on the knowledge base itself
                yield self._code_step(ctx, state, name, args, res.summary, res.ms, len(res.content), data, res.ok)
                if useful:
                    pre["calls"].append((name, args, res.content))
                    self._prefetch_marks(name, data, ctx, pre)
                if i == 0 and name == "catalog_search" and data.get("lines") and len(stages) == 1:
                    nxt = pf.plan_second(data, plan)
                    lid = (nxt[0][1].get("line_id") if nxt else None)
                    title = next((str(ln.get("title") or "") for ln in data["lines"] if ln.get("line_id") == lid),
                                 str(data["lines"][0].get("title") or ""))
                    # two-way: every word of the line title is in the client's message too (not «… Плюс»); a
                    # vendor-level ask with several terms («касперский на 5 ПК на 1 и 2 года») prices the covering line
                    if nxt and pf.title_matches(masked, title):
                        stages.append(nxt)
        if pre["calls"]:
            ids = [f"pf_{i + 1}" for i in range(len(pre["calls"]))]
            pre["msgs"] = [{"role": "assistant", "content": "", "tool_calls": [
                {"id": cid, "type": "function", "function": {"name": n, "arguments": json.dumps(a, ensure_ascii=False)}}
                for cid, (n, a, _) in zip(ids, pre["calls"])]}] + [
                {"role": "tool", "tool_call_id": cid, "name": n, "content": c} for cid, (n, _, c) in zip(ids, pre["calls"])]

    async def _prefetch_one(self, name: str, args: dict, ctx: ToolContext):
        try:
            if name == "product_page":
                return await asyncio.wait_for(run_tool(name, args, ctx),
                                              timeout=float(os.getenv("PREFETCH_PAGE_WAIT_S", "0.8")) + 0.4)
            if name == "catalog_search":
                # wave 19 (r-101845): the code's guess search (the client's whole message) is no rewording by the
                # model: it never counts toward the refusal of a third search of the same product word
                try:
                    return await run_tool(name, args, ctx)
                finally:
                    q = (args.get("query") or "").strip()
                    if q in ctx.search_queries:
                        ctx.search_queries.remove(q)
            return await run_tool(name, args, ctx)
        except Exception as e:  # noqa: BLE001  a failed guess is skipped; the model can still call the tool
            log.info("prefetch %s failed: %s", name, e)
            return None

    def _prefetch_marks(self, name: str, data: dict, ctx: ToolContext, pre: dict) -> None:
        """What the prefetch found: `enough` (the first call may answer at once), `cards` (exact priced positions)."""
        if name in ("price_offer", "pick_offer"):
            off = (data.get("offer") or {}).get("offer_id")
            if data.get("status") == "exact" and off:
                if off in ctx.picks:
                    ctx.picks[off]["candidate"] = True  # shown only when the model (or a fast path) puts it in cards
                pre["cards"].append(off)
                pre["enough"] = True
            elif data.get("status") in ("no_match", "quantity_out_of_band", "no_price"):
                pre["enough"] = True  # the answer is «нет» or the manager: no more search needed
                if data.get("status") == "no_price" and off:
                    pre["no_price"] = off
        elif name == "lookup_list":
            items = data.get("items") or []
            if len(items) == 1 and items[0].get("status") == "priced" and not items[0].get("fuzzy"):
                off = (items[0].get("offer") or {}).get("offer_id")
                if off:
                    pre["cards"].append(off)
                    pre["lookup_exact"] = off
                    pre["enough"] = True
        elif name == "kb_search" and data.get("entries"):
            pre["enough"] = True
        elif name == "product_page" and data.get("status") == "ok":
            pre["enough"] = True

    def _code_step(self, ctx: ToolContext, state: dict, tool: str, args: dict, summary: str, ms: int,
                   size: int = 0, data: dict | None = None, ok: bool = True) -> Event:
        state["steps"] = state.get("steps", 0) + 1
        n = state["steps"]
        self.store.add_step(ctx.dialog_id, state["turn_no"], n, tool, {**args, "_by": "code"}, summary, size, ms)
        self._log({"dialog_id": ctx.dialog_id, "turn": state["turn_no"], "n": n, "tool": tool, "by": "code",
                   "args": args, "size": size, "ms": ms})
        return Event("step", {"n": n, "tool": tool, "args": args, "result_summary": summary, "ms": ms,
                              "label": policy.step_label(tool, args, data if data is not None else {}, ok),
                              "by": "code"})

    def _last_cards(self, dialog_id: str) -> list[str]:
        """The cards of the last agent answer of the dialog (empty when it showed none)."""
        last = next((m for m in reversed(self.store.messages(dialog_id)) if m["role"] in ("assistant", "manager")), None)
        return [str(c) for c in ((last or {}).get("meta") or {}).get("cards") or []]

    def _same_kp(self, dialog_id: str, oid: str, pick: dict) -> str | None:
        """The url of the newest КП of the dialog when it holds exactly this one row (no second draft for a repeat «да»)."""
        try:
            rows = [k for k in self.store.kps() if k.get("dialog_id") == dialog_id]
            items = (self.store.get_kp(rows[0]["id"]) or {}).get("items") if rows else None
        except Exception:  # noqa: BLE001  a store with no КП table: build a new draft
            return None
        if (items and len(items) == 1 and str(items[0].get("offer_id")) == oid
                and str(items[0].get("quantity")) == str(pick.get("quantity"))):
            return kp_link(self.store, rows[0]["id"])
        return None

    async def _fast_choice(self, ctx: ToolContext, masked: str, dialog: dict, lang: str,
                           state: dict) -> tuple[dict | None, list[Event]]:
        """The client picks a variant; resolved by code, no model call (app/agent/choice.py).

        - an ordinal («первый», «вариант 2», «the first one») → variant N of the stored proposal order (slot
          `proposal`: the last answer with 2+ cards that was not an analog answer); no proposal → one short question;
        - «давайте аналог», «российский берём» → the one card of the analog answer (slot `side_offers`);
        - a shown product named with a choice verb («давайте Dr.Web») → that card;
        - a plain yes («да, подходит, оформляйте», «давайте КП») right after cards → the one unambiguous card, or one
          question «первый или второй?»; a bare quantity after «сколько лицензий?» of this path → the pending card.
        Then: no price → the card and the no-price hand-off (_finish); quantity unknown → one question; else the
        price for the dialog quantity by code and the КП draft by code. Special terms, a tender, documents, a discount
        or an invoice ask go to the model and its guards (None)."""
        no: tuple[None, list[Event]] = (None, [])
        if not env_on("CHOICE_FAST"):
            return no
        slots = dialog["slots"]
        if (policy.TENDER_RE.search(masked) or policy.DOCS_RE.search(masked) or policy.BIG_TERMS_RE.search(masked)
                or discount_ask(masked) or re.search(r"сч[её]т|invoice", masked, re.IGNORECASE)):
            return no
        en = lang == "en"
        events: list[Event] = []
        proposal = [str(x) for x in (slots.get("proposal") or [])]
        chosen = [str(x) for x in (slots.get("chosen_offers") or [])]
        side = [str(x) for x in (slots.get("side_offers") or [])]
        pending = str(slots.get("kp_pending") or "") or None
        last_cards = self._last_cards(dialog["id"])
        if not proposal and len(chosen) >= 2:
            proposal = chosen

        def ask(text: str, quick: list[str] | None = None) -> tuple[dict, list[Event]]:
            return ({"text": text, "cards": [], "quick_replies": quick or [], "sources": [], "handoff": False,
                     "confidence": "high"}, events)
        ord_quick = ["First option", "Second option"] if en else ["Первый вариант", "Второй вариант"]

        oid: str | None = None
        n = choice.parse_ordinal(masked)
        if n is not None:
            if not slots.get("proposed"):
                return no  # no card was ever shown: «второй ключ» is not a choice of a variant
            last = self._last_agent(dialog["id"]) or {}
            if len(last_cards) >= 2 and "?" in (last.get("content") or ""):
                proposal = last_cards  # the last answer showed 2+ cards and asked to choose: «второй» is ITS card
            if not proposal:
                # wave 12 (R04b item 4): one card, then one analog card: the variants are the cards shown in the
                # dialog, in the order of appearance («второй вариант» = the analog), never a dead end
                shown: list[str] = []
                for m in self.store.messages(dialog["id"]):
                    if m["role"] == "assistant":
                        shown += [str(c) for c in (m["meta"].get("cards") or []) if str(c) not in shown]
                if len(shown) >= 2:
                    proposal = shown[-2:] if len(shown) > 2 else shown
            if not proposal:
                return ask(prompts.CHOICE_NO_PROPOSAL_EN if en else prompts.CHOICE_NO_PROPOSAL)
            if n > len(proposal):
                return ask((prompts.CHOICE_RANGE_EN if en else prompts.CHOICE_RANGE).format(n=len(proposal)),
                           ord_quick[:len(proposal)])
            oid = proposal[n - 1]
        elif choice.wants_analog(masked) and side:
            if len(side) != 1:
                return no
            oid = side[0]
        else:
            known = list(dict.fromkeys(proposal + side + chosen))
            if (known and choice.CHOICE_RE.search(masked) and "?" not in masked
                    and not re.search(r"\bли\b", masked, re.IGNORECASE) and len(re.findall(r"\w+", masked)) <= 8):
                names = {o: str(g(self._offer(o), "display_name", "name", default="")) for o in known}
                oid = choice.name_match(masked, names, GENERIC_WORDS | GENERIC_LATIN)
            if oid is None:
                if pending and pf.client_quantity(masked) and len(re.findall(r"\w+", masked)) <= 4:
                    oid = pending
                elif choice.is_consent(masked) and (last_cards or pending or (
                        (proposal or side) and re.search(r"\bкп\b|коммерческ|оформ|подготов", masked, re.I))):
                    # a consent after variants ALWAYS ends in a КП (wave 8, item 5): the cards of the last answer, else
                    # the pending card, else the analog card or the proposal of the dialog
                    pool = last_cards or ([pending] if pending else []) or (side if len(side) == 1 else []) or proposal
                    sel = str(slots.get("selected") or "")
                    bundle = next((b for b in slots.get("bundles") or [] if set(map(str, b)) == set(pool)), None)
                    if bundle:
                        return await self._kp_bundle(ctx, [str(x) for x in bundle], events, state)
                    if sel and sel in pool:
                        oid = sel
                    elif len(pool) == 1:
                        oid = pool[0]
                    else:
                        ctx.slot_updates["proposal"] = pool  # «второй» after the КP resolves against these
                        pool_names = {o: str(g(self._offer(o), "display_name", "name", default="")) for o in pool}
                        if en or choice.names_unknown_word(masked, pool_names, GENERIC_WORDS | GENERIC_LATIN):
                            # wave 12 (batch 2 item F): «берём <слово>» that names no card: ask, never the first card
                            return ask(prompts.CHOICE_WHICH_EN if en else prompts.CHOICE_WHICH, ord_quick[:len(pool)])
                        # a consent to the КП after variants ALWAYS ends in a КП (wave 8, item 5): the first variant
                        # of the proposal, and one line on how to take the other one
                        oid = pool[0]
                        state["kp_first_note"] = len(pool)
                else:
                    return no
        bundle = next((b for b in slots.get("bundles") or [] if oid in map(str, b)), None)
        if bundle and choice.parse_ordinal(masked) is not None:
            return await self._kp_bundle(ctx, [str(x) for x in bundle], events, state)
        off = self._offer(oid)
        if not off:
            return no
        if self._is_private(ctx) and str(g(off, "buyer", default="")) == "legal":
            return no  # a legal-only position for a private person: the guards of the model path say it
        ctx.slot_updates["selected"] = oid
        try:
            qty = pf.client_quantity(masked) or (int(slots["quantity"]) if slots.get("quantity") not in (None, "")
                                                 else None)
        except (TypeError, ValueError):
            qty = None
        pick = ctx.picks.get(oid) or {}
        no_price = g(off, "price") in (None, "", 0, "0")

        def no_price_answer() -> tuple[dict, list[Event]]:
            return ({"text": prompts.FOUND_NO_PRICE_TEXT, "cards": [oid], "quick_replies": [], "sources": [],
                     "handoff": False, "confidence": "high"}, events)
        if no_price and not pick.get("total"):
            return no_price_answer()

        def fits(p: dict) -> bool:
            if p.get("total") in (None, ""):
                return False
            if qty and g(off, "price_unit") == "per_pack" and p.get("covers"):
                try:  # a pack that covers the client's count with reserve (25 users → the pack of 30)
                    return int(p["covers"]) >= int(qty)
                except (TypeError, ValueError):
                    pass
            return not qty or str(qty) in (str(p.get("quantity")), str(p.get("covers")))
        if not fits(pick):
            if not qty:
                ctx.slot_updates["kp_pending"] = oid
                return ask(prompts.CHOICE_QTY_EN if en else prompts.CHOICE_QTY)
            args = {"offer_id": oid, "quantity": qty}
            res = await run_tool("price_offer", args, ctx)
            data = _json_or_empty(res.content)
            events.append(self._code_step(ctx, state, "price_offer", args, res.summary, res.ms, len(res.content),
                                          data, res.ok))
            if data.get("status") == "no_price":
                return no_price_answer()
            pick = ctx.picks.get(oid) or {}
            if data.get("status") != "exact" or not fits(pick):
                return None, events  # out of band or another split: the model explains it
        ctx.consent = True
        url = self._same_kp(dialog["id"], oid, pick)
        if url:
            ctx.kp_url, ctx.kp_offer_ids = url, [oid]
        else:
            args = {"items": [{"offer_id": oid}]}
            res = await run_tool("kp_draft", args, ctx)
            events.append(self._code_step(ctx, state, "kp_draft", args, res.summary, res.ms, len(res.content),
                                          {**_json_or_empty(res.content), "n": 1}, res.ok))
            if not res.ok or not ctx.kp_url:
                return None, events
        ctx.slot_updates["kp_pending"] = False
        cov = covers_text(off, pick) or f"{pick.get('quantity')} шт."
        if en:
            text = prompts.CHOICE_KP_TEXT_EN.format(oid=oid)
        else:
            coupon = ctx.dialog_slots.get("coupon") or ctx.slot_updates.get("coupon")
            text = (prompts.CHOICE_KP_COUPON_TEXT if coupon else prompts.CHOICE_KP_TEXT).format(oid=oid, cov=cov)
            if state.pop("kp_first_note", None):
                text += " " + prompts.KP_FIRST_NOTE
        return ({"text": text, "cards": [oid], "quick_replies": [], "sources": [], "handoff": False,
                 "confidence": "high"}, events)

    async def _kp_bundle(self, ctx: ToolContext, ids: list[str], events: list, state: dict) -> tuple[dict | None, list]:
        """The КП of a bundle variant: both rows, the total = the sum (wave 8, item 9)."""
        if not all((ctx.picks.get(o) or {}).get("total") for o in ids):
            return None, events
        ctx.consent = True
        args = {"items": [{"offer_id": o} for o in ids]}
        res = await run_tool("kp_draft", args, ctx)
        events.append(self._code_step(ctx, state, "kp_draft", args, res.summary, res.ms, len(res.content),
                                      {**_json_or_empty(res.content), "n": len(ids)}, res.ok))
        if not res.ok or not ctx.kp_url:
            return None, events
        ctx.slot_updates["kp_pending"] = False
        total = sum(Decimal(str(ctx.picks[o]["total"])) for o in ids)
        text = prompts.KP_BUNDLE_TEXT.format(names=" и ".join(f"{{{{name:{o}}}}}" for o in ids), total=_money(total))
        return ({"text": text, "cards": list(ids), "quick_replies": [], "sources": [], "handoff": False,
                 "confidence": "high"}, events)

    def _fast_terms(self, ctx: ToolContext, masked: str, slots: dict, pre: dict, lang: str) -> tuple[str, dict] | None:
        """Fast paths by the shop owner's rules, no model call (wave 6, M1):
        - a plain coupon, discount or deferral ask with no product to look up: the terms lines of _finish, with the
          cards already offered in this dialog (their price after the coupon);
        - the named product is found and has no price: its card and the «нет цены» hand-off;
        - the named product is not in the catalog at all (no line, no close line): the made-up product rules."""
        if not env_on("FAST_PATHS") or self.mode == "assist" or lang == "en":
            return None
        m = policy.TENDER_RE.search(masked)
        if m and not wants_operator(masked):
            # the owner: a purchase by tender goes to the manager; no КП for the client on this turn (a draft that
            # exists is attached to the summary)
            return "fast_tender", {"text": "", "cards": [], "quick_replies": [], "sources": [], "handoff": True,
                                   "confidence": "high", "_code": "tender", "_reason": f"тендер: {m.group(0).lower()}"}
        if policy.TENDER_RE.search(masked) or policy.DOCS_RE.search(masked) or ANALOG_RE.search(masked) \
                or [x for x in policy.sub_questions(masked) if not discount_ask(x)]:
            return None
        names = [nm for nm, _, _ in pre["calls"]]
        base = {"text": "", "cards": [], "quick_replies": [], "sources": [], "handoff": False, "confidence": "high"}
        ask = discount_ask(masked)
        if (ask and not names and not pf.product_query(masked, self.vendors())
                and (slots.get("chosen_offers") or len(re.findall(r"\w+", masked)) <= 6)):
            shown = [c for c in (slots.get("chosen_offers") or []) if c in ctx.picks][:4]
            return "fast_terms", {**base, "cards": shown}
        if ask or pf.kb_topic(masked) or PRIVATE_RE.search(masked):
            return None
        plan = pre.get("plan")
        if pre.get("no_price") and names and set(names) <= {"catalog_search", "pick_offer", "price_offer", "lookup_list"}:
            return "fast_no_price", {**base, "text": prompts.FOUND_NO_PRICE_TEXT, "cards": [pre["no_price"]]}
        line = self._named_unpriced(pre, plan, masked)
        if line is not None:
            # item 9: the named line is in the catalog with no price and no priced offer of the line fits: the
            # honest no-price hand-off by code, in under a second (no model call)
            title = str(line.get("title") or "")
            ans = {**base, "text": prompts.NO_PRICE_LINE_TEXT.format(title=title),
                   "handoff": True, "_code": "no_price", "_reason": f"нет цены: {title}"}
            mates, cls = self._class_mates(ctx, line, (plan.quantity if plan is not None else None))
            if mates:  # wave 11, item 11b: up to 2 priced products of the same class, honestly labelled
                ans.update(cards=mates, _keep_handoff=True,
                           text=ans["text"] + " " + prompts.CLASS_MATES_TEXT.format(cls=cls))
            return "fast_no_price_line", ans
        if (pre.get("search_empty") and not names and plan is not None and plan.product_query
                and self._unknown_product(masked, ctx) and not self._named_vendor(masked)):
            # a known vendor the client named (also by its site link) goes to the model: close products of that
            # vendor or an honest hand-off, never «<phrase> в каталоге нет» by rule (wave 9, r-102413)
            return "fast_not_in_catalog", {**base, "handoff": True, "_code": "not_in_catalog",
                                           "_reason": f"нет в каталоге: {pre['search_empty']}"}
        return None

    SIMPLE_LIC_RE = re.compile(
        r"лицензируется|как\s+лицензир|по\s+(?:ядр|сервер|пользовател|устройств|процессор|сокет)\w*\s+(?:или|либо)\s+"
        r"по\s+\w+|за\s+сколько\s+приходит\s+ключ|как\s+(?:быстро|скоро)\s+приходит\s+ключ", re.IGNORECASE)

    def _simple_licensing(self, ctx: ToolContext, masked: str, lang: str) -> tuple[str, dict] | None:
        """Wave 13, item 2: a simple licensing or key-delivery question about the product of the page is answered by
        kb.simple_answer in one turn: the page's licensing text, else the knowledge base, else «в карточке этого нет»
        with the operator offer (only when the page was read). No price, quantity or article in the message."""
        simple = getattr(self.kb, "simple_answer", None)
        url = getattr(ctx, "page_url", None)
        if (lang == "en" or not callable(simple) or not self.SIMPLE_LIC_RE.search(masked or "")
                or pf.PRICE_ASK_RE.search(masked) or pf.client_quantity(masked) or article_codes(masked)
                or masked.count("?") > 1):
            return None
        page = None
        task = getattr(self.pages, "tasks", {}).get(url) if (self.pages is not None and url) else None
        if task is not None and task.done() and not task.cancelled() and task.exception() is None:
            page = task.result()
        try:
            res = simple(masked, page)
        except Exception as e:  # noqa: BLE001  the model answers when the shortcut fails
            log.warning("simple_answer failed: %s", e)
            return None
        kind, text = res.get("kind"), " ".join(str(res.get("text") or "").split())
        if not text or (kind == "none" and page is None):
            return None
        if kind == "page":
            sid, label = "page:licensing", str(res.get("section") or "Правила лицензирования")
            ctx.seen.add_source(sid, label, res.get("url"))
            sources = [sid]
        elif kind == "kb":
            sid = str(res["source_id"])
            ctx.seen.add_source(sid, "база знаний", res.get("url"))
            sources = [sid]
        else:
            sources = []
        ctx.seen.add_words(text)
        ctx.kb_found = kind == "kb"
        return "fast_simple", {"text": text, "cards": [], "quick_replies": [OPERATOR_BUTTON] if kind == "none" else [],
                               "sources": sources, "handoff": False, "confidence": "high" if kind != "none" else "low"}

    def _property_answer(self, ctx: ToolContext, masked: str, lang: str) -> tuple[str, dict] | None:
        """Wave 17 (R06 item 1): a property of a named product (language, platform, term, delivery, licence kind)
        from the offer's own name and feed params, with the card as the source. None: the model answers."""
        if lang == "en" or article_codes(masked) or pf.client_quantity(masked):
            return None
        from app.agent import props  # noqa: PLC0415
        try:
            res = props.answer(self.catalog, masked)
        except Exception as e:  # noqa: BLE001  the model answers when the shortcut fails
            log.warning("property answer failed: %s", e)
            return None
        if not res:
            return None
        o = self._offer(res["offer_id"])
        if os_mismatch(client_os(masked), o):
            return None  # wave 21 (F7-r15): a Windows-only offer never answers «Office для Mac»; the model answers
        sid = f"offer:{res['offer_id']}"
        ctx.seen.add_offer(res["offer_id"], g(o, "display_name", "name"), g(o, "article"))
        ctx.seen.add_source(sid, str(g(o, "display_name", "name", default=res["name"])), g(o, "url"))
        ctx.seen.add_words(res["text"])
        return "fast_property", {"text": res["text"], "cards": [], "quick_replies": [], "sources": [sid],
                                 "handoff": False, "confidence": "high"}

    def _kbm_answer(self, ctx: ToolContext, masked: str, lang: str) -> dict | None:
        """Wave 12 item J + wave 15: a manager's answer saved to the knowledge base answers the next matching
        question of any client at once, in the manager's words, with the source «ответ менеджера магазина от
        ДД.ММ.ГГГГ». Its amounts and times are the manager's facts (Seen.add_known_money). An entry bound to a vendor
        answers only a question that names that vendor."""
        if not env_on("FAST_PATHS") or self.mode == "assist" or lang == "en":
            return None
        added = getattr(self.store, "kb_added_search", None)
        if not callable(added):
            return None
        try:
            mh = added(masked, k=1, vendor=aftersale.vendor_of(self.catalog, masked), include_flagged=True) or []
        except TypeError:  # a store with the old signature (fakes)
            mh = added(masked, k=1, vendor=aftersale.vendor_of(self.catalog, masked)) or []
        if not mh or not 20 <= len(str(mh[0].get("answer") or "")) <= 1200:
            return None
        e = mh[0]
        conflict = e.get("conflict")
        if isinstance(conflict, dict) and conflict.get("kind") == "covered":
            return None  # wave 21: the shop's official entry answers this topic; the usual path answers from it
        if not conflict and self.kb is not None:
            try:
                from app.kb.conflict import official_answers  # noqa: PLC0415
                if official_answers(self.kb, masked) is not None:
                    return None  # wave 21: an official entry answers the client's question: it wins
            except Exception as ex:  # noqa: BLE001  the check never breaks the turn
                log.warning("official check failed: %s", ex)
        if isinstance(conflict, dict) and conflict.get("text"):
            # wave 16: the entry contradicts the official knowledge base (app/kb/conflict.py, checked at save time):
            # the client gets the official text with its source, never the manager's words, and a manager checks it
            off_id = str(conflict.get("id") or "")
            sid = f"kb:{off_id}" if off_id else "kb:official"
            ctx.seen.add_source(sid, str(conflict.get("title") or "база знаний"), conflict.get("url"))
            ctx.seen.add_words(str(conflict["text"]))
            ctx.seen.add_known_money(str(conflict["text"]))
            ctx.kb_found = True
            return {"text": " ".join(str(conflict["text"]).split()), "cards": [], "quick_replies": [],
                    "sources": [sid], "handoff": False, "confidence": "low", "_kbm_id": e["id"],
                    "_kbm_flag": f"ответ менеджера kbm:{e['id']} расходится с базой знаний "
                                 f"({conflict.get('title') or off_id}): {conflict.get('why') or ''}".strip()}
        sid = f"kbm:{e['id']}"
        ctx.seen.add_source(sid, aftersale.kbm_title(e), None)
        ctx.seen.add_words(e["answer"])
        ctx.seen.add_words(e["question"])
        ctx.seen.add_known_money(e["answer"])
        ctx.kb_found = True
        return {"text": " ".join(str(e["answer"]).split()), "cards": [], "quick_replies": [OPERATOR_BUTTON],
                "sources": [sid], "handoff": False, "confidence": "high", "_kbm_id": e["id"]}

    def _fast_answer(self, ctx: ToolContext, masked: str, slots: dict, pre: dict, lang: str,
                     turn_no: int) -> tuple[str, dict] | None:
        """A deterministic answer with no model call, or None. Each path has a confidence test."""
        if not env_on("FAST_PATHS") or self.mode == "assist":
            return None
        if not discount_ask(masked) and not ANALOG_RE.search(masked):
            # wave 17 (R06 item 1): before the block words: «Office … для дома и бизнеса» is a product name here
            prop = self._property_answer(ctx, masked, lang)
            if prop is not None:
                return prop
        if FAST_BLOCK_RE.search(masked) or discount_ask(masked) or PRIVATE_RE.search(masked) or ANALOG_RE.search(masked):
            return None
        simple = self._simple_licensing(ctx, masked, lang)
        if simple is not None:
            return simple
        plan = pre.get("plan")
        names = [n for n, _, _ in pre["calls"]]
        # 1. one exact priced position by the client's article or link, with the client's quantity
        oid = pre.get("lookup_exact")
        if (oid and names == ["lookup_list"] and plan is not None and plan.quantity and not slots.get("proposed")
                and len(ctx.list_items) == 1 and pf.PRICE_ASK_RE.search(masked) and masked.count("?") <= 1):
            pick = ctx.picks.get(oid) or {}
            if str(pick.get("quantity")) in (str(plan.quantity), "1") or str(pick.get("covers")) == str(plan.quantity):
                what = ("ссылке" if "http" in masked else "артикулу") if lang != "en" else \
                    ("link" if "http" in masked else "article")
                text = (FAST_LOOKUP_TEXT_EN if lang == "en" else FAST_LOOKUP_TEXT).format(what=what)
                return "fast_exact", {"text": text, "cards": [oid], "quick_replies": [], "sources": [],
                                      "handoff": False, "confidence": "high"}
        # 2. a knowledge-base question with one strong curated entry
        # (wave 8, item 8b) never for a price or quantity question; a subscriptions entry only when the client names
        # subscriptions
        one_kb = names == ["kb_search"] and plan is not None and not plan.product_query
        # wave 12, item 8: a two-part KB question whose «product phrase» is a KB part («акт и счёт-фактура»)
        parts_kb = (plan is not None and "kb_search" in names and set(names) <= {"kb_search", "catalog_search"})
        if ((one_kb or parts_kb) and lang != "en"
                and not pf.client_quantity(masked)
                and not re.search(r"сколько\s+(?:\w+\s+){0,2}сто|стоимост|почём|почем|как\w*\s+цен|"
                                  r"цен[аыу]\s+(?:на|за)\b", masked, re.IGNORECASE)):
            try:
                hits = [as_dict(h) for h in (self.kb.search(masked, k=3) or [])]
            except Exception:  # noqa: BLE001
                hits = []
            top = hits[0] if hits else None
            second = hits[1] if len(hits) > 1 else None
            if top and str(g(top, "service", default="store")) == "subscriptions" and \
                    not re.search(r"подписк|subscription", masked, re.IGNORECASE):
                top = None
            # wave 12, item 8: a two-part question («ключ не пришёл + акт и счёт-фактура»): each part has its own
            # strong entry (KBHit.part), and the answer holds sentences of each, part by part
            parts = [h for h in hits if g(h, "part") and g(h, "kind", default="entry") == "entry"]
            pq_words = set(re.findall(r"\w{3,}", str(getattr(plan, "product_query", None) or "").lower()))
            if pq_words and not any(pq_words <= set(re.findall(r"\w{3,}", p.lower())) for p in kb_split_parts(masked)):
                parts = []  # the product phrase is not one of the KB parts: a product question, the model answers
            if len(parts) >= 2 and top is not None and all(
                    not g(h, "handoff") and float(g(h, "score", default=0) or 0) >= KB_FAST_SCORE
                    and f"kb:{g(h, 'id')}" in ctx.seen.sources for h in parts):
                text = compose.clean(compose_parts(parts))  # the operator line comes in _finish (close_kb)
                if 20 <= len(text) <= 1200:
                    return "fast_kb", {"text": text, "cards": [], "quick_replies": [], "handoff": False,
                                       "sources": [f"kb:{g(h, 'id')}" for h in parts], "confidence": "high"}
            if (one_kb and top and not parts and g(top, "kind", default="entry") == "entry" and not g(top, "handoff")
                    and float(g(top, "score", default=0) or 0) >= KB_FAST_SCORE
                    and (second is None or float(g(second, "score", default=0) or 0) < float(top["score"]))):
                sid = f"kb:{g(top, 'id', 'entry_id', 'slug')}"
                if sid in ctx.seen.sources:
                    body = " ".join(str(g(top, "answer", "text", default="")).split())
                    sents = [x.text for x in compose.split(body)]
                    text = compose.clean(" ".join(sents[:3])) if sents else body[:400]
                    if 20 <= len(text) <= 700:
                        return "fast_kb", {"text": text, "cards": [], "quick_replies": [],
                                           "sources": [sid], "handoff": False, "confidence": "high"}
        return None

    # ------------------------------------------------------------------ the turn

    async def _turn_body(self, dialog_id: str, message: str, page_url: str | None, t0: float,
                         usage: dict, state: dict) -> AsyncIterator[Event]:
        masked = mask_pii(message)
        dialog = self.store.get(dialog_id)
        turn_no = dialog["turns"] + 1
        try:
            label = self.first_label(masked, page_url or dialog["page_url"], turn_no)
        except Exception:  # noqa: BLE001  the first reaction must never break the turn
            label = None
        # the first reaction (customer's pain: 2 minutes for a manager): a human line by code, before any model call
        yield Event("step", {"n": 0, "tool": "start", "args": {}, "result_summary": label or "запрос принят",
                             "label": label or "Читаю ваш вопрос", "human": bool(label), "ms": 0,
                             "dialog_id": dialog_id, **self._key_out(state, dialog_id)})
        if self.pages is not None and turn_no == 1:
            self.pages.prefetch(page_url or dialog["page_url"])  # warm the product card in the background
        self.store.add_message(dialog_id, "user", message, masked=masked)
        if manager_holds(dialog):
            # wave 12 (R04b item K): a manager holds the dialog: the message goes to him, never to the model
            async for ev in self._hold_turn(dialog_id, dialog, masked, t0, usage, state, turn_no):
                yield ev
            return
        state["was_handoff"] = dialog["status"] == "handoff"
        state["turn_no"] = turn_no
        self.store.touch(dialog_id, page_url=page_url, turn=True)
        seen = self.store.get_seen(dialog_id)
        slots = dialog["slots"]
        ctx = ToolContext(catalog=self.catalog, kb=self.kb, kp_builder=self.kp_builder, store=self.store,
                          dialog_id=dialog_id, seen=seen, picks=dict(dialog["picks"]), client_text=masked,
                          dialog_slots=dict(slots), pages=self.pages)
        if PRIVATE_RE.search(masked) and not slots.get("legal_form"):
            ctx.slot_updates["legal_form"] = "физлицо"
        lang = detect_lang(masked) or slots.get("lang") or "ru"
        if lang != slots.get("lang"):
            ctx.slot_updates["lang"] = lang
        # a short answer to the agent's own last question («Exchange», «50», «на год») fills that slot by code
        try:
            state["slot_answer"] = codeflow.slot_answer(masked, self._asked_slots(dialog_id, slots, turn_no))
        except Exception as e:  # noqa: BLE001  a code helper never breaks the turn
            log.warning("slot answer failed: %s", e)
            state["slot_answer"] = {}

        # a prompt injection gets a refusal only, before any other rule (no coupon, no ticket, no operator)
        if INJECTION_RE.search(message) and env_on("SPEC_PATH"):
            # wave 14 (R05): a command inside ONE row of a pasted list cuts that row only; the legitimate rows of the
            # same list are checked as always, the cut line stays a row «не разобрано» for the manager
            try:
                cut = specmod.split_injected_rows(message, INJECTION_RE)
            except Exception:  # noqa: BLE001
                cut = None
            if cut is not None:
                message = cut[0]
                masked = mask_pii(message)
                ctx.client_text = masked
                state["inj_rows"] = len(cut[1])
                self.store.add_step(dialog_id, turn_no, 1, "guard", {"rows": len(cut[1])},
                                    "строка списка с посторонней командой пропущена")
        if INJECTION_RE.search(message):
            answer = {"text": prompts.REFUSAL, "cards": [], "quick_replies": [], "sources": [], "handoff": False,
                      "_outcome": "refuse"}
            self.store.add_step(dialog_id, turn_no, 1, "guard", {}, "отказ: попытка сменить инструкции")
            state["path"] = "fast_refuse"
            async for ev in self._finish(dialog_id, ctx, answer, usage, t0, dialog, masked, state):
                yield ev
            return

        if wants_operator(masked):
            # the client asks for a person: the queue at once with the server summary, no model call, no arguing
            if lang != slots.get("lang"):
                self.store.update_slots(dialog_id, {"lang": lang})
            out = self._operator_core(dialog_id, "message", lang)
            self.store.add_step(dialog_id, turn_no, 1, "operator", {"via": "message"}, "передан оператору")
            ms = int((time.monotonic() - t0) * 1000)
            self.store.touch(dialog_id, add_ms=ms)
            state["usage_saved"] = True
            yield Event("answer", out)
            yield Event("done", {"dialog_id": dialog_id, **self._key_out(state, dialog_id),
                                 "usage": {**usage, "cost_rub": 0.0}, "ms": ms,
                                 "path": "fast_operator", "prefetch": [], "retries": 0, "repaired": 0})
            return

        if policy.is_complaint(masked) and not INJECTION_RE.search(masked):
            # a complaint or a repeated follow-up (wave 8, item 8a): an apology and the manager at once, no question
            out = self._complaint_core(dialog_id, masked, lang)
            self.store.add_step(dialog_id, turn_no, 1, "complaint", {"via": "message"}, "повторное обращение: менеджеру")
            ms = int((time.monotonic() - t0) * 1000)
            self.store.touch(dialog_id, add_ms=ms)
            state["usage_saved"] = True
            yield Event("answer", out)
            yield Event("done", {"dialog_id": dialog_id, **self._key_out(state, dialog_id),
                                 "usage": {**usage, "cost_rub": 0.0}, "ms": ms,
                                 "path": "fast_complaint", "prefetch": [], "retries": 0, "repaired": 0})
            return

        # wave 15 (organizer, 27.11): an after-purchase problem gets the help instruction first; «не помогло» on the
        # next message hands the dialog to a manager
        after = slots.get("aftersale") or {}
        if not after and aftersale.not_helped(masked) and turn_no > 1:
            # wave 21 (R07): the model answered the problem turn (no fast path): the problem in one of the last two
            # client messages, and «не помогло» now, is the same after-purchase thread
            prev = self._client_msgs(dialog_id)[-3:]
            if any(aftersale.problem_said(p) for p in prev):
                after = {"topic": "после покупки", "turn": turn_no - 1}
        if after and turn_no - int(after.get("turn") or 0) <= 2 and aftersale.not_helped(masked) \
                and not INJECTION_RE.search(message):
            self.store.update_slots(dialog_id, {"aftersale": None})
            out = self._operator_core(dialog_id, "aftersale", lang,
                                      reason=f"после покупки ({after.get('topic')}): инструкция из базы знаний не помогла")
            self.store.add_step(dialog_id, turn_no, 1, "aftersale_handoff", {"topic": after.get("topic")},
                                "инструкция не помогла: менеджеру")
            ms = int((time.monotonic() - t0) * 1000)
            self.store.touch(dialog_id, add_ms=ms)
            state["usage_saved"] = True
            yield Event("answer", out)
            yield Event("done", {"dialog_id": dialog_id, **self._key_out(state, dialog_id),
                                 "usage": {**usage, "cost_rub": 0.0}, "ms": ms,
                                 "path": "fast_aftersale_handoff", "prefetch": [], "retries": 0, "repaired": 0})
            return
        kind = aftersale.topic(masked) if lang != "en" and env_on("FAST_PATHS") and self.mode != "assist" else None
        ins = aftersale.instruction(self.kb, kind) if kind else None
        if ins is not None:
            for sid, title, url in ins["sources"]:
                ctx.seen.add_source(sid, title, url)
            ctx.seen.add_words(ins["text"])
            cand = {"text": ins["text"], "cards": [], "quick_replies": ins["quick_replies"],
                    "sources": [s[0] for s in ins["sources"]], "handoff": False, "confidence": "high"}
            check = check_answer(cand, ctx.seen, client_text=masked, base_vocab=self._base_vocab, picks=ctx.picks,
                                 lang=lang)
            # «в карточке заказа» of the curated text is the order card of the cabinet, not a product card
            from app.agent.checker import SOFT_CARD_REF  # noqa: PLC0415
            if check.ok or (check.answer and set(check.errors) <= {SOFT_CARD_REF.format(where="text")}):
                ctx.kb_found = True
                ctx.slot_updates["aftersale"] = {"topic": kind, "turn": turn_no}
                state["path"] = "fast_aftersale"
                self.store.add_step(dialog_id, turn_no, 1, "fast_aftersale", {"topic": kind, "_by": "code"},
                                    "инструкция из базы знаний, без модели")
                yield Event("step", {"n": 1, "tool": "fast_aftersale", "args": {}, "by": "code", "ms": 0,
                                     "result_summary": "инструкция из базы знаний", "label": "Ищу в базе знаний"})
                state["steps"] = 1
                async for ev in self._finish(dialog_id, ctx, {**check.answer, "confidence": "high"}, usage, t0,
                                             dialog, masked, state):
                    yield ev
                return
            log.warning("aftersale answer failed the check: %s", check.errors[:2])

        # wave 14 (R05, item 8): «сколько в сумме?» for two shown cards is a sum of their totals by code
        try:
            sum_ans = self._sum_cards_core(dialog_id, masked)
        except Exception as e:  # noqa: BLE001  a code helper never breaks the turn
            log.warning("sum path failed: %s", e)
            sum_ans = None
        if sum_ans is not None:
            self.store.add_step(dialog_id, turn_no, 1, "sum_cards", {}, "сумма двух карточек по коду")
            state["path"] = "fast_sum"
            async for ev in self._finish(dialog_id, ctx, sum_ans, usage, t0, dialog, masked, state):
                yield ev
            return

        # a short answer to the agent's own question fills its slot on the model path too (wave 8, item 8c)
        for k, v in (state.get("slot_answer") or {}).items():
            if v not in (None, ""):
                ctx.slot_updates[k] = v

        # a pasted list of positions (specification): checked row by row by code, one table, no model call
        # (app/agent/spec.py); edits, answers and the КП of the list are code turns too
        try:
            sp_answer = await self._spec_turn(ctx, message, masked, dialog, state, lang)
        except Exception as e:  # noqa: BLE001  a code path never breaks the turn: the model answers
            log.warning("spec path failed: %s", e)
            sp_answer = None
        if sp_answer is not None:
            async for ev in self._spec_finish(dialog_id, ctx, sp_answer, usage, t0, dialog, masked, state):
                yield ev
            return
        masked = specmod.cap_for_model(masked)  # wave 12, item 7: a >2 000-char message reaches the model cut to 1 500

        # requisites typed in the chat (ИНН, КПП, company): read by code from the RAW message, stored like the form,
        # the КП rebuilt; the model never sees them (152-ФЗ) and this turn makes no model call
        try:
            req_answer = self._requisites_turn(dialog_id, message)
        except Exception as e:  # noqa: BLE001  never breaks the turn
            log.warning("requisites path failed: %s", e)
            req_answer = None
        if (req_answer is not None and not req_answer.get("_kp_url") and req_answer.get("text") != prompts.REQ_BAD_TEXT
                and (choice.is_consent(masked) or specmod.kp_intent(masked))
                and (slots.get("chosen_offers") or slots.get("proposal") or dialog["picks"])):
            # batch 2, E: «да, оформите КП. Компания …, ИНН …» = the consent AND the requisites: both are saved,
            # and the consent path below builds the КП in the same turn (the КП carries the customer row)
            state["req_saved"] = True
            req_answer = None
        if (req_answer is not None and req_answer.get("_saved_any") and not req_answer.get("_kp_url")
                and (pf.product_query(masked, self.vendors()) or article_codes(masked))):
            # the requisites under a product request («нужен KES на 50 узлов, КП на ООО …, ИНН …»): saved, and the
            # request itself is the turn
            state["req_saved"] = True
            req_answer = None
        if (req_answer is not None and req_answer.get("_saved_any") and not req_answer.get("_kp_url")
                and self._question_beside_requisites(masked)):
            # wave 11, item 7 (record 101924): a price question AND the requisites: both are served in this turn,
            # the requisites by code (saved above), the question by the normal path on the masked message
            state["req_saved"] = True
            req_answer = None
        if req_answer is not None:
            req_answer.pop("_saved_any", None)
            ctx.kp_url = req_answer.pop("_kp_url", None)
            state["path"] = "fast_requisites"
            async for ev in self._finish(dialog_id, ctx, req_answer, usage, t0, dialog, masked, state):
                yield ev
            return

        # the client picks a variant («давайте первый вариант», «давайте аналог», «да, оформляйте»): resolved by code
        # against the stored proposal order, the КП draft is built with no model round that can drift
        try:
            picked, evs = await self._fast_choice(ctx, masked, dialog, lang, state)
        except Exception as e:  # noqa: BLE001  a fast path never breaks the turn: the model answers
            log.warning("choice path failed: %s", e)
            picked, evs = None, []
        for ev in evs:
            yield ev
        if picked is not None:
            state["path"] = "fast_choice"
            async for ev in self._finish(dialog_id, ctx, picked, usage, t0, dialog, masked, state):
                yield ev
            return

        # wave 15: a saved manager answer for this question goes out at once, before any catalog path
        try:
            kbm = self._kbm_answer(ctx, masked, lang)
        except Exception as e:  # noqa: BLE001  a fast path never breaks the turn
            log.warning("manager entry path failed: %s", e)
            kbm = None
        if kbm is not None:
            kid = kbm.pop("_kbm_id")
            kflag = kbm.pop("_kbm_flag", None)
            check = check_answer(kbm, ctx.seen, client_text=masked, base_vocab=self._base_vocab, picks=ctx.picks,
                                 lang=lang)
            if check.ok:
                n = state.get("steps", 0) + 1
                state["steps"] = n
                state["path"] = "fast_kbm"
                final = {**check.answer, "confidence": "high"}
                if kflag:  # wave 16: the official answer + a hand-off; the manager entry is not counted as used
                    final.update({"handoff": True, "confidence": "low", "_code": "low_confidence",
                                  "_reason": kflag, "_kbm_conflict": True})
                    self.store.add_step(dialog_id, turn_no, n, "fast_kbm", {"_by": "code", "entry": f"kbm:{kid}",
                                                                            "flag": kflag},
                                        "ответ менеджера расходится с базой знаний: ответ по справке, передача")
                    yield Event("step", {"n": n, "tool": "fast_kbm", "args": {}, "by": "code", "ms": 0,
                                         "result_summary": "ответ по справке магазина, вопрос передан менеджеру",
                                         "label": "Ищу в базе знаний"})
                else:
                    self.store.kb_used(kid)
                    self.store.add_step(dialog_id, turn_no, n, "fast_kbm", {"_by": "code", "entry": f"kbm:{kid}"},
                                        "ответ менеджера из базы знаний, без модели")
                    yield Event("step", {"n": n, "tool": "fast_kbm", "args": {}, "by": "code", "ms": 0,
                                         "result_summary": "ответ менеджера из базы знаний",
                                         "label": "Ищу в базе знаний"})
                async for ev in self._finish(dialog_id, ctx, final, usage, t0,
                                             dialog, masked, state):
                    yield ev
                return
            log.warning("manager entry kbm:%s failed the check: %s", kid, check.errors[:2])

        # «а есть ли российский аналог?» after a proposal: answered by code from the catalog flags and find_analogs, with
        # sources and priced analog cards (wave 8, item 5); the model never turns a priced analog into «нет цены»
        code_turn = None
        try:
            code_turn = await self._code_turn(ctx, masked, slots, lang, state)
        except Exception as e:  # noqa: BLE001  a code path never breaks the turn: the model answers
            log.warning("code turn failed: %s", e)
        for ev in state.pop("code_events", []) or []:
            yield ev
        if code_turn is not None:
            state["path"] = code_turn.pop("_path", "code_turn")
            async for ev in self._finish(dialog_id, ctx, code_turn, usage, t0, dialog, masked, state):
                yield ev
            return

        answer: dict | None = None
        reason = None
        n = state.get("steps", 0)
        url = page_url or dialog["page_url"]
        ctx.page_url = url  # read by _simple_licensing (wave 13, item 2)
        page_info = slots.get("page_info") if slots.get("page_checked") == url else None
        if url and page_info is None:  # resolved once per page by code: no model step for it
            page_info = await asyncio.to_thread(page_context, ctx, url)
            ctx.slot_updates.update({"page_checked": url, "page_info": page_info})
        # wave 10, item 3: the client is on a shop product page whose offer the price feed does not hold: an honest
        # hand-off by code (no model call, no «какой продукт вам нужен?»)
        try:
            nf = await self._not_in_feed(ctx, masked, url, turn_no, slots)
        except Exception as e:  # noqa: BLE001  a code path never breaks the turn
            log.warning("not-in-feed path failed: %s", e)
            nf = None
        if nf is not None:
            state["path"] = "fast_not_in_feed"
            n = state.get("steps", 0) + 1
            state["steps"] = n
            self.store.add_step(dialog_id, turn_no, n, "fast_not_in_feed", {"_by": "code"}, "товара нет в фиде")
            yield Event("step", {"n": n, "tool": "fast_not_in_feed", "args": {}, "by": "code", "ms": 0,
                                 "result_summary": "товара со страницы нет в фиде", "label": "Проверяю товар"})
            async for ev in self._finish(dialog_id, ctx, nf, usage, t0, dialog, masked, state):
                yield ev
            return
        pre: dict = {"calls": [], "msgs": [], "cards": [], "enough": False, "plan": None, "need_note": None}
        state["steps"] = state.get("steps", 0)  # the choice path may have logged a step already
        if env_on("PREFETCH"):
            async for ev in self._prefetch(ctx, masked, slots, page_info, turn_no, url, pre, state):
                yield ev
            n = state["steps"]
            state["prefetch"] = [c[0] for c in pre["calls"]]
            if pre.get("plan") is not None and pre["plan"].need_hits:
                state["need_hits"] = list(pre["plan"].need_hits)
            terms = None
            try:
                terms = await self._fast_edition(ctx, masked, slots, pre, lang, state)
            except Exception as e:  # noqa: BLE001  a fast path never breaks the turn
                log.warning("edition path failed: %s", e)
            for ev in state.pop("code_events", []) or []:
                yield ev
            terms = terms or self._fast_terms(ctx, masked, slots, pre, lang)
            if terms is not None:
                # wave 6 (M1): a coupon, deferral or «нет цены» / out-of-catalog turn is answered by code rules only
                path, cand = terms
                state["path"] = path
                n += 1
                state["steps"] = n
                self.store.add_step(dialog_id, turn_no, n, path, {"_by": "code"}, "ответ по правилу, без модели")
                yield Event("step", {"n": n, "tool": path, "args": {}, "by": "code", "ms": 0,
                                     "result_summary": "ответ по правилу, без модели", "label": "Готовлю ответ"})
                async for ev in self._finish(dialog_id, ctx, cand, usage, t0, dialog, masked, state):
                    yield ev
                return
            fast = None
            try:
                fast = self._fast_answer(ctx, masked, slots, pre, lang, turn_no)
            except Exception as e:  # noqa: BLE001  a fast path never breaks the turn: the model answers
                log.warning("fast path failed: %s", e)
            if fast is not None:
                path, cand = fast
                check = check_answer(cand, ctx.seen, client_text=masked, base_vocab=self._base_vocab, picks=ctx.picks,
                                     lang=lang)
                if check.ok:
                    errors, fix, now = self._guards(check.answer, ctx, dialog, masked)
                    if not errors:
                        state["path"] = path
                        n += 1
                        state["steps"] = n
                        self.store.add_step(dialog_id, turn_no, n, path, {"_by": "code"}, "ответ по правилу, без модели")
                        yield Event("step", {"n": n, "tool": path, "args": {}, "by": "code", "ms": 0,
                                             "result_summary": "ответ по правилу, без модели",
                                             "label": "Готовлю ответ"})
                        async for ev in self._finish(dialog_id, ctx, {**check.answer, **{k: v for k, v in cand.items()
                                                                                         if k == "confidence"}},
                                                     usage, t0, dialog, masked, state):
                            yield ev
                        return
            if pre["cards"] and env_on("EARLY_CARDS"):
                # exact priced positions found by code: rendered from the catalog, no model check needed
                clean = self._clean_code_cards(ctx, masked, list(dict.fromkeys(pre["cards"])),
                                               pre["plan"].quantity if pre.get("plan") is not None else None)
                early = [c for c in (render_card(self.catalog, oid, ctx.picks, None, slots.get("coupon"))
                                     for oid in clean[:2]) if c and c.get("price")]
                if early:
                    state["early_cards"] = [c["offer_id"] for c in early]
                    yield Event("cards", {"cards": early, "final": False})
        try:
            await self._ensure_summary(dialog_id, usage, t0)
            summary, recent = self.store.history_for_model(dialog_id)
            messages: list[dict] = [
                {"role": "system", "content": self.system_prompt},
                {"role": "system", "content": prompts.context_message(
                    {**slots, **{k: v for k, v in ctx.slot_updates.items() if v}}, summary,
                    page_url or dialog["page_url"], int(slots.get("questions_asked", 0)),
                    proposed=bool(slots.get("proposed")), lang=lang, page_info=page_info,
                    codes=article_codes(masked), prefetched=bool(pre["msgs"]), need_note=pre.get("need_note"),
                    subqs=policy.sub_questions(masked))},
                *self._spec_context(ctx, slots),
                *recent,
                *pre["msgs"],
            ]
            retries = 0
            checker_retries = 0
            stream_ok = env_on("STREAM_TEXT") and self.mode != "assist"
            # the reasoning router by code signals: short reasoning when code already found an exact answer (and, with
            # REASONING_ROUTER=wide, whenever the prefetch found anything); the model default on a hard turn and after
            # a rejected answer
            wide = os.getenv("REASONING_ROUTER", "enough").strip().lower() == "wide"
            fast_reasoning = os.getenv("REASONING_FAST", "low").strip().lower() \
                if (pre["enough"] or (wide and pre["calls"])) else ""
            # wave 11, item 12: the profile of 30 real first turns showed the hidden reasoning tokens as the main cost of
            # every tool round (300-1100 tokens for one short call): every call of the turn uses short reasoning
            # (REASONING_DEFAULT, "" = the model default as before); p50 9.0 → 7.5 s, p90 15.1 → 12.9 s measured
            default_reasoning = os.getenv("REASONING_DEFAULT", "low").strip().lower()
            calls0 = usage["calls"]  # the rolling summary call does not count against the turn cap
            state["calls0"] = calls0
            soft = float(os.getenv("TURN_SOFT_S", "9.5"))  # wave 11: 11.5 → 9.5 s (owner: each turn under ~10 s)
            tools_made = len(pre["calls"])
            for step in range(self.max_steps + 1):
                # the turn cap (wave 6, M2): at most TURN_MAX_CALLS model calls and TURN_MODEL_BUDGET_S of model
                # time; the last allowed call is a forced final answer with no tools
                made = usage["calls"] - calls0
                spent = usage.get("model_ms", 0) / 1000
                if made >= self.max_calls or spent >= self.model_budget:
                    if state.get("last_safe") is not None:  # a checked answer that failed only a guard: its fix
                        answer = state.pop("last_safe")
                        break
                    raise TimeoutError("turn cap")
                elapsed = time.monotonic() - t0
                if step > 0 and elapsed >= soft and self._has_priced(ctx, pre):
                    # the soft limit with a priced pick or cards in hand: the code composes the answer now
                    code_ans = await self._degraded(ctx, pre, slots, masked, lang, handoff_ok=False, state=state)
                    if code_ans is not None and code_ans.get("cards"):
                        code_ans.pop("_degraded", None)
                        answer = self._pair_fixed(code_ans, ctx, dialog, masked)
                        state["path"] = "deadline_code"
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "deadline_code",
                                   "elapsed_s": round(elapsed, 2), "tools": tools_made})
                        break
                forced = step == self.max_steps or made >= self.max_calls - 1 or spent >= self.model_budget * 0.75 \
                    or (step > 0 and (tools_made >= self.tool_budget or elapsed >= soft))
                if forced:
                    messages.append({"role": "user", "content": prompts.LIMIT_TEXT})
                streamer = TextStreamer(self._sentence_check(ctx, masked, lang)) if stream_ok else None
                holder: dict = {}
                # FINAL_MODEL (wave 6, M5): a faster model for the first call when code already found an exact
                # answer; any rejected answer goes back to the main model
                final_model = os.getenv("FINAL_MODEL", "").strip() if (step == 0 and pre["enough"]
                                                                       and pre["cards"]) else ""
                call_kw = {"tools": None if forced else TOOL_SCHEMAS, "streamer": streamer,
                           "model": final_model or None,
                           "reasoning": ((fast_reasoning or default_reasoning or None)
                                         if (step == 0 or (wide and not state.get("retries")))
                                         else (default_reasoning or None))}
                async for ev in self._call(messages, usage, t0, holder, **call_kw):
                    yield ev
                resp = self._drop_nameless(holder["resp"], dialog_id, turn_no)
                cut = self._cut_final(resp, forced)
                if self._empty_final(resp, forced) or cut:
                    # wave 25 (replay group E): empty content and no tool call, or an answer cut by the token limit that
                    # does not parse. The log showed finish=length with all 1 500 output tokens spent and no content
                    # (hidden reasoning). ONE retry per turn with the same messages (an empty assistant message in the
                    # history makes the next answer empty too) and reasoning off, so the whole limit goes to the answer;
                    # only while the turn has 5+ s of model time and a call left; else the code answer from the tool
                    # results in hand (empty) or the old checker path (cut)
                    self._log_shape(resp, dialog_id, turn_no, "cut" if cut else "empty")
                    room = min(self.model_budget - usage.get("model_ms", 0) / 1000,
                               self.model_deadline - (time.monotonic() - t0))
                    if not state.get("retry_empty") and room >= 5 and usage["calls"] - calls0 < self.max_calls:
                        state["retry_empty"] = 1
                        n += 1
                        state["steps"] = n
                        self.store.add_step(dialog_id, turn_no, n, "retry_empty", {}, "пустой ответ модели: повтор",
                                            0, 0, resp.usage.tokens_in, resp.usage.tokens_out,
                                            to_rub(resp.usage.cost, resp.usage.currency),
                                            int(getattr(resp.usage, "cached", 0) or 0))
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "n": n, "tool": "retry_empty",
                                   "room_s": round(room, 2), "llm_ms": resp.ms})
                        yield Event("step", {"n": n, "tool": "retry_empty", "args": {}, "ms": 0,
                                             "result_summary": "пустой ответ модели: повтор",
                                             "label": policy.step_label("retry_empty", {}, {})})
                        async for ev in self._call(messages, usage, t0, holder, **{**call_kw, "reasoning": "off"}):
                            yield ev
                        resp = self._drop_nameless(holder["resp"], dialog_id, turn_no)
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "retry_empty_result",
                                   "ok": not (self._empty_final(resp, forced) or self._cut_final(resp, forced)),
                                   "finish": resp.finish_reason, "tokens_out": resp.usage.tokens_out})
                    if self._empty_final(resp, forced):
                        if state.get("retry_empty"):
                            self._log_shape(resp, dialog_id, turn_no, "empty_again")
                        n += 1
                        state["steps"] = n
                        state["checker_fail"] = state.get("checker_fail", 0) + 1
                        err = "пустой ответ: нужен JSON-объект"
                        self.store.add_step(dialog_id, turn_no, n, "checker", {"errors": [err]},
                                            "ответ отклонён: 1 ошибок", 0, 0, resp.usage.tokens_in,
                                            resp.usage.tokens_out, to_rub(resp.usage.cost, resp.usage.currency),
                                            int(getattr(resp.usage, "cached", 0) or 0))
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "checker", "errors": [err],
                                   "path": "empty_code"})
                        yield Event("step", {"n": n, "tool": "checker", "args": {}, "ms": 0,
                                             "result_summary": "проверка ответа: " + err,
                                             "label": policy.step_label("checker", {}, {})})
                        # the code answer after the loop (priced picks in hand, the need pair, else the hand-off)
                        answer = state.pop("last_safe", None)
                        reason = "пустой ответ модели"
                        break
                if streamer is not None and streamer.sent:
                    state["streamed"] = state.get("streamed", "") + streamer.streamed
                cost_rub = to_rub(resp.usage.cost, resp.usage.currency)
                cached = int(getattr(resp.usage, "cached", 0) or 0)
                if resp.tool_calls and not forced:
                    messages.append({"role": "assistant", "content": resp.content or "", "tool_calls": [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                        for c in resp.tool_calls]})
                    results: dict[str, Any] = {}

                    async def _one(call):
                        # wave 13, item 6: a tool that starts before the deadline ends by it (the turn goes to the
                        # code answer through the TimeoutError handler below)
                        left = self.model_deadline - (time.monotonic() - t0)
                        try:
                            return call, await asyncio.wait_for(run_tool(call.name, call.arguments, ctx),
                                                                timeout=max(left, 0.2))
                        except asyncio.TimeoutError as e:
                            raise TimeoutError("turn deadline (tool)") from e

                    first = True
                    for fut in asyncio.as_completed([_one(c) for c in resp.tool_calls]):
                        call, res = await fut
                        n += 1
                        state["steps"] = n
                        results[call.id] = res
                        tin = resp.usage.tokens_in if first else 0
                        tout = resp.usage.tokens_out if first else 0
                        self.store.add_step(dialog_id, turn_no, n, call.name, call.arguments, res.summary,
                                            len(res.content), res.ms, tin, tout, cost_rub if first else 0.0,
                                            cached if first else 0)
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "n": n, "tool": call.name,
                                   "args": call.arguments, "size": len(res.content), "ms": res.ms,
                                   "tokens_in": tin, "tokens_out": tout, "tokens_cached": cached if first else 0,
                                   "cost_rub": cost_rub if first else 0.0, "llm_ms": resp.ms if first else 0,
                                   "provider": getattr(resp, "provider", "") or None})
                        first = False
                        yield Event("step", {"n": n, "tool": call.name, "args": call.arguments,
                                             "result_summary": res.summary, "ms": res.ms, "by": "model",
                                             "label": policy.step_label(call.name, call.arguments,
                                                                        _json_or_empty(res.content), res.ok)})
                    for c in resp.tool_calls:
                        messages.append({"role": "tool", "tool_call_id": c.id, "name": c.name,
                                         "content": results[c.id].content})
                    tools_made += len(resp.tool_calls)
                    if getattr(ctx, "need_gate_refusals", 0) and all(not results[c.id].ok for c in resp.tool_calls):
                        # wave 12 (R04b item 11): need_variants was refused (the infrastructure is not known): the code
                        # asks the question itself, no second model round
                        from app.agent.tools import NEED_GATE_QUESTION  # noqa: PLC0415
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "need_gate_code"})
                        answer = {"text": NEED_GATE_QUESTION, "cards": [], "quick_replies": [], "sources": [],
                                  "handoff": False, "confidence": "high"}
                        break
                    continue
                check = check_answer(resp.content or "", ctx.seen, client_text=masked, base_vocab=self._base_vocab,
                                     picks=ctx.picks, lang=lang)
                if check.answer is None:
                    self._log_shape(resp, dialog_id, turn_no, "unparsable")
                elif isinstance(resp.content, str) and "{" in resp.content:
                    shape = final_shape(resp.content)
                    if shape["objects"] > 1 or shape["extra_text"]:  # parsed object by object (wave 25)
                        self._log_shape(resp, dialog_id, turn_no, "multi" if shape["objects"] > 1 else "extra_text")
                errors = list(check.errors)
                fix: dict = {}
                cand = check.answer
                ok_now = check.ok
                if not check.ok and cand is not None and set(errors) <= set(check.soft):
                    # soft errors only (a card reference, a price with no card, the client's own version):
                    # the server fixes them itself, no second model call
                    cand, errors, ok_now = apply_soft_fix(cand, check.soft_fix), [], True
                    self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "soft_fix", "errors": check.errors})
                elif not check.ok and cand is not None and env_on("CODE_REPAIR"):
                    fixed = self._repair(cand, check, ctx, masked, lang)
                    if fixed is not None:
                        # a mechanical fix that the checker passes on a second run: no second model call
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "code_repair",
                                   "errors": check.errors})
                        state["repaired"] = state.get("repaired", 0) + 1
                        state["checker_fail"] = state.get("checker_fail", 0) + 1  # same confidence as a retry
                        cand, errors, ok_now = fixed, [], True
                if ok_now:
                    errors, fix, now = self._guards(cand, ctx, dialog, masked)
                    if errors and now:  # every failed guard has a safe server fix: apply it, no retry
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "guard_fix", "errors": errors})
                        answer = {**cand, **fix}
                        break
                if not errors:
                    answer = cand
                    break
                if ok_now:
                    state["last_safe"] = {**cand, **fix}
                n += 1
                state["steps"] = n
                kind = "checker" if not ok_now else "guard"
                if kind == "checker":
                    state["checker_fail"] = state.get("checker_fail", 0) + 1
                self.store.add_step(dialog_id, turn_no, n, kind, {"errors": errors},
                                    f"ответ отклонён: {len(errors)} ошибок", 0, 0,
                                    resp.usage.tokens_in, resp.usage.tokens_out, cost_rub, cached)
                self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": kind, "errors": errors,
                           "raw": (resp.content or "")[:500]})
                log.warning("%s failed dialog=%s errors=%s", kind, dialog_id, errors)
                yield Event("step", {"n": n, "tool": kind, "args": {},
                                     "result_summary": "проверка ответа: " + "; ".join(errors)[:200], "ms": 0,
                                     "label": policy.step_label(kind, {}, {})})
                # the checker gets one retry; the guards get up to two (they fire on different rules)
                if forced or (not ok_now and checker_retries >= 1) or (ok_now and retries >= 2):
                    if ok_now:  # the answer is safe; the guard rule is applied by the server
                        answer = {**cand, **fix}
                    else:
                        # only unknown names failed: delete those sentences and keep the rest (low confidence,
                        # the operator is offered) instead of a hand-off of a question the agent can answer
                        salvaged = self._salvage(check.answer, errors)
                        if salvaged is not None:
                            _, gfix, _ = self._guards(salvaged, ctx, dialog, masked)
                            answer = {**salvaged, **gfix, "confidence": "low"}
                            self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "salvage", "errors": errors})
                        else:
                            reason = "ответ не прошёл проверку"
                    break
                retries += 1
                state["retries"] = state.get("retries", 0) + 1
                stream_ok = False  # the next answer replaces the streamed one in the `answer` event
                # a broken JSON answer does not use up the checker retry (the step limit still bounds it)
                checker_retries += 0 if ok_now or check.answer is None else 1
                messages.append({"role": "assistant", "content": resp.content or ""})
                messages.append({"role": "user", "content": prompts.RETRY_TEXT.format(
                    errors="\n".join(f"- {e}" for e in errors))})
        except TimeoutError as e:
            log.warning("deadline dialog=%s: %s", dialog_id, e)
            self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "deadline", "error": str(e)})
            if usage["calls"] == state.get("calls0", usage["calls"]):
                # the budget ran out before any model answer: the code candidates of the prefetch, if any
                answer = await self._degraded_capped(ctx, pre, slots, masked, lang, state)
            elif not ctx.kp_url:
                # wave 10, item 2: the deadline after model work keeps that work: the priced picks of the turn by
                # code (never the generic «оператор» text when a card is in hand)
                try:
                    code_ans = self._named_vendor_only(await self._degraded_capped(ctx, pre, slots, masked, lang,
                                                                                    state), masked)
                except Exception as ee:  # noqa: BLE001  the partial answer follows
                    log.warning("deadline code answer failed: %s", ee)
                    code_ans = None
                if code_ans is not None and (code_ans.get("cards") or code_ans.get("sources")):
                    code_ans.pop("_degraded", None)
                    answer = self._pair_fixed(code_ans, ctx, dialog, masked) if code_ans.get("cards") else code_ans
                    state["path"] = "deadline_code"
                    self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "deadline_code", "error": str(e)})
            # wave 23: a slot answer of a need dialog gets the code's pair BEFORE any absence text or hand-off
            need_ans = self._need_fallback(ctx, dialog, masked, answer, {**state, "path": "deadline_code"})
            if need_ans is not None:
                answer = need_ans
                state["path"] = "need_code"
                self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "need_code", "cards": answer["cards"]})
            # wave 21 (R07 D5, F7-r03): a priced pick of THIS turn is never followed by an absence claim; the partial
            # answer shows it
            turn_priced = [o for o, p in ctx.picks.items() if o not in dialog["picks"] and not p.get("candidate")
                           and (p.get("total") or p.get("price"))]
            need_turn = need_slot_turn(dialog["slots"], self._named_vendor(masked))
            if (answer is None and not ctx.kp_url and not turn_priced and not need_turn
                    and product_named(masked, self.vendors())):
                # the named product's state by code before the generic text: absent → the honest hand-off
                try:
                    st = await self._priced_named(ctx, masked, slots.get("quantity"))
                except Exception:  # noqa: BLE001
                    st = None
                if st is not None and st["state"] == "not_in_catalog":
                    answer = {"text": "", "cards": [], "quick_replies": [], "sources": [], "handoff": True,
                              "_code": "not_in_catalog", "_reason": "нет в каталоге (по коду после лимита времени)"}
                    state["path"] = "deadline_code"
                elif st is not None and st["state"] == "no_price" and st.get("title"):
                    answer = {"text": prompts.NO_PRICE_LINE_TEXT.format(title=str(st["title"]).strip()), "cards": [],
                              "quick_replies": [], "sources": [], "handoff": True, "_code": "no_price",
                              "_reason": f"нет цены: {st['title']}"}
                    state["path"] = "deadline_code"
            if answer is None:
                answer = self._partial_answer(ctx, dialog)
        except LLMError as e:
            log.error("llm error dialog=%s: %s", dialog_id, e)
            self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "llm_error", "error": str(e)})
            # the whole provider chain is down: answer by code from the prefetch, else an honest hand-off
            answer = await self._degraded(ctx, pre, slots, masked, lang, handoff_ok=True, state=state)
            reason = "сбой модели"
        for ev in state.pop("code_events", []) or []:
            yield ev
        if answer is not None and answer.get("_degraded"):
            state["degraded"] = True
            yield self._code_step(ctx, state, "degraded", {}, "модель недоступна: ответ по коду", 0)
        if answer is None and not ctx.kp_url and self._has_priced(ctx, pre):
            # wave 17 (R06 item 2): the checker rejected the model twice, a priced pick is in hand: the code composes
            # the answer from it (never a hand-off with no answer)
            try:
                code_ans = await self._degraded(ctx, pre, slots, masked, lang, handoff_ok=False, state=state)
            except Exception as e:  # noqa: BLE001  the hand-off follows
                log.warning("checker code answer failed: %s", e)
                code_ans = None
            if code_ans is not None and code_ans.get("cards"):
                code_ans.pop("_degraded", None)
                answer = code_ans
                state["path"] = "checker_code"
                self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "checker_code"})
        need_ans = self._need_fallback(ctx, dialog, masked, answer, state)
        if need_ans is not None:
            answer = need_ans
            state["path"] = "need_code"
            self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "need_code", "cards": answer["cards"]})
        elif answer is not None and not answer.get("cards") and cut_text(answer.get("text")):
            # wave 20: a cut sentence («В каталоге я») is never sent: the code's operator text instead
            answer = {**answer, "text": prompts.PARTIAL_TEXT_OPERATOR, "confidence": "low",
                      "quick_replies": [OPERATOR_BUTTON]}
        if answer is None:
            reason = reason or "лимит шагов"
            answer = {"text": "", "cards": [], "quick_replies": [], "sources": [], "handoff": True,
                      "_reason": reason, "_code": "checker_fallback"}  # the closing line of the code says it
        async for ev in self._finish(dialog_id, ctx, answer, usage, t0, dialog, masked, state):
            yield ev

    @staticmethod
    def _empty_final(resp: Any, forced: bool) -> bool:
        """No text and no tool call the loop will run (a forced final call runs no tools)."""
        return not (resp.content or "").strip() and (forced or not resp.tool_calls)

    @staticmethod
    def _cut_final(resp: Any, forced: bool) -> bool:
        """Text cut by the token limit (finish=length) with no complete answer object in it, and no tool call to run
        (a cut object with no «}» would otherwise pass as a plain-text answer)."""
        return (getattr(resp, "finish_reason", None) == "length" and bool((resp.content or "").strip())
                and (forced or not resp.tool_calls)
                and not any(isinstance(o.get("text"), str) for o in json_objects(resp.content)))

    def _drop_nameless(self, resp: Any, dialog_id: str, turn_no: int) -> Any:
        """Wave 25: a tool call with an empty function name never enters the history (the provider answers HTTP 400
        on the next call). With no other call the message counts as empty content."""
        bad = [c for c in resp.tool_calls or [] if not str(c.name or "").strip()]
        if bad:
            resp.tool_calls = [c for c in resp.tool_calls if str(c.name or "").strip()]
            log.info("dropped %d tool call(s) with an empty name dialog=%s kept=%d", len(bad), dialog_id,
                     len(resp.tool_calls))
            self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "drop_nameless", "dropped": len(bad),
                       "kept": len(resp.tool_calls)})
        return resp

    def _log_shape(self, resp: Any, dialog_id: str, turn_no: int, kind: str) -> None:
        """Wave 25: the structure of a final model message that is empty or does not parse (lengths, finish reason,
        keys of each JSON object), never its text: the model output can echo the client's words."""
        shape = {"kind": kind, "finish": getattr(resp, "finish_reason", None), "tool_calls": len(resp.tool_calls or []),
                 "tokens_out": resp.usage.tokens_out, **final_shape(resp.content)}
        line = json.dumps(shape, ensure_ascii=False)[:600]
        log.info("model final %s dialog=%s shape=%s", kind, dialog_id, line)
        self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "final_shape", "shape": line})

    def _repair(self, cand: dict, check: Any, ctx: ToolContext, masked: str, lang: str) -> dict | None:
        """app/agent/repair.py on the checked answer (after the soft fix), then the checker once more."""
        base = apply_soft_fix(cand, check.soft_fix) if check.soft_fix else cand
        hard = [e for e in check.errors if e not in check.soft]
        prices = {}
        for oid in base.get("cards") or []:
            p = g(self._offer(oid), "price")
            if p not in (None, ""):
                try:
                    prices[str(oid)] = Decimal(str(p))
                except Exception:  # noqa: BLE001
                    pass
        fixed = code_repair(base, hard, ctx.picks, prices)
        if fixed is None:
            return None
        again = check_answer(fixed, ctx.seen, client_text=masked, base_vocab=self._base_vocab, picks=ctx.picks,
                             lang=lang)
        if again.ok:
            return again.answer | ({"confidence": fixed["confidence"]} if fixed.get("confidence") else {})
        if again.answer is not None and set(again.errors) <= set(again.soft):
            return apply_soft_fix(again.answer, again.soft_fix)
        return None

    async def _degraded_capped(self, ctx: ToolContext, pre: dict, slots: dict, masked: str, lang: str,
                               state: dict | None) -> dict | None:
        """The code answer AFTER the turn deadline (wave 13, item 6): at most DEADLINE_GRACE_S more seconds (default
        1.5); past it None, and the caller gives the cards in hand or the neutral operator line."""
        try:
            return await asyncio.wait_for(self._degraded(ctx, pre, slots, masked, lang, handoff_ok=False, state=state),
                                          timeout=float(os.getenv("DEADLINE_GRACE_S", "1.5")))
        except asyncio.TimeoutError:
            log.warning("code answer after the deadline timed out")
            return None

    async def _degraded(self, ctx: ToolContext, pre: dict, slots: dict, masked: str, lang: str,
                        handoff_ok: bool, state: dict | None = None) -> dict | None:
        """Code-only answer when no model answered this turn (the provider chain is down or the budget ran out).

        Candidates of the code prefetch: exact priced positions, list items, else the default priced pick of the top
        2 lines of the code search (pick_offer by code); else a knowledge base entry. The text says what was found and
        asks the ONE most useful missing slot (quantity, then new or renewal, then term). Nothing found: a hand-off
        with the honest code model_unavailable (handoff_ok) or None (the caller gives the partial answer).

        Before that, the dialog by code (_code_dialog): a need with no product → the clarifying questions and the two
        variants of need_variants; «а есть ли российский аналог?» → the catalog flag and find_analogs, with sources."""
        en = lang == "en"
        state = state if state is not None else {}
        if not en:
            try:
                flow = await self._code_dialog(ctx, pre, slots, masked, state)
            except Exception as e:  # noqa: BLE001  the code dialog never breaks the turn: the old code answer follows
                log.warning("code dialog failed: %s", e)
                flow = None
            if flow is not None:
                return {**flow, "_degraded": True}
        cs0 = codeflow.client_facts(masked)
        term = cs0.get("term_months") if cs0.get("term_months") is not None else slots.get("term_months")

        def term_ok(oid: str) -> bool:  # the client's licence term is kept (wave 7, item 9)
            t = g(self._offer(oid), "term_months")
            return term in (None, "") or t in (None, "") or str(t) == str(term)
        qty = ctx.slot_updates.get("quantity") or slots.get("quantity") or pf.client_quantity(masked)
        # an exact pick of THIS turn (a model call before the failure found it): it reaches the client (item 6)
        cards = self._clean_code_cards(ctx, masked, [c for c in ctx.turn_exact if term_ok(c)], qty)[:3]
        if not cards:
            cards = self._clean_code_cards(ctx, masked, [c for c in dict.fromkeys(
                list(pre.get("cards") or []) + list(ctx.list_cards) + list(ctx.variant_ids)) if term_ok(c)], qty)[:3]
        named: list[str] = []  # titles of the lines the client named (priced or not)
        titles: list[str] = []
        if not cards:
            lines: list[str] = []
            defaults: dict[str, str] = {}  # line → the offer that catalog_search priced by code for the quantity
            generic = GENERIC_WORDS | GENERIC_LATIN
            plan = pre.get("plan")
            phrase = (plan.product_query if plan is not None and plan.product_query else None) or masked
            said = {t[:5] for t in norm_tokens(phrase) if len(t) >= 4 and t not in generic and not t.isdigit()}
            vendor = self._named_vendor(masked)
            unit = self._client_unit(masked, qty)
            need_cats = set()
            try:
                need_cats = {int(c) for h in (self.catalog.need_categories(masked) or [])[:2]
                             for c in (g(as_dict(h), "category_ids", default=[]) or [])}
            except Exception:  # noqa: BLE001  optional
                need_cats = set()
            found: list[dict] = []
            for name, _, content in pre.get("calls") or []:
                if name == "catalog_search":
                    # only a line that the client named: every word of the product phrase in the title, or a brand
                    # word of the phrase in the title or vendor; never a line that only shares a filler word
                    for ln in _json_or_empty(content).get("lines") or []:
                        hay = f"{ln.get('title', '')} {ln.get('vendor', '')}"
                        if not ln.get("line_id") or not (
                                (plan is not None and plan.product_query and pf.title_matches(hay, plan.product_query))
                                or said & {t[:5] for t in norm_tokens(hay) if len(t) >= 4 and t not in generic}):
                            continue
                        # wave 8 (item 13): the named vendor's own lines only, the client's unit, no add-ons
                        if vendor and str(ln.get("vendor") or "") != vendor:
                            continue
                        if unnamed_addon(ln) or (ln.get("is_addon") and not ADDON_NAME_RE.search(masked)):
                            continue
                        if unit_conflict(unit, ln.get("unit_kind")):
                            continue
                        found.append(ln)
            if need_cats and any(ln.get("category_id") in need_cats for ln in found):
                found.sort(key=lambda ln: ln.get("category_id") not in need_cats)  # the client's need first (stable)
            for ln in found:
                hay = f"{ln.get('title', '')} {ln.get('vendor', '')}"
                strict = (plan is not None and plan.product_query and pf.title_matches(hay, plan.product_query)) \
                    or said & {t[:5] for t in norm_tokens(str(ln.get("vendor") or "")) if len(t) >= 4
                               and t not in generic}
                if strict:  # the client named THIS line (all words, or its vendor): «no fitting offer» is true
                    named.append(str(ln.get("title") or ""))
                if not (ln.get("priced") or ln.get("price_from")):
                    continue
                lines.append(str(ln["line_id"]))
                titles.append(str(ln.get("title") or ""))
                if (ln.get("default_pick") or {}).get("offer_id") and term_ok(str(ln["default_pick"]["offer_id"])):
                    defaults[str(ln["line_id"])] = str(ln["default_pick"]["offer_id"])
            for lid in list(dict.fromkeys(lines))[:4]:
                if len(cards) >= 2:
                    break
                if lid in defaults and self._clean_code_cards(ctx, masked, [defaults[lid]], qty):
                    cards.append(defaults[lid])
                    continue
                # the shop defaults (new licence, 12 months, commercial) or the client's term: the question below
                # asks what is missing
                args = {"line_id": lid, **({"quantity": int(qty)} if qty else {}),
                        "slots": {"license_kind": "new", "term_months": int(term) if term not in (None, "") else 12,
                                  "org_type": "commercial"}}
                try:
                    res = await run_tool("pick_offer", args, ctx)
                except Exception:  # noqa: BLE001  a failed code pick is skipped
                    continue
                d = _json_or_empty(res.content)
                oid = (d.get("offer") or {}).get("offer_id")
                if d.get("status") == "exact" and oid and term_ok(str(oid)) and \
                        self._clean_code_cards(ctx, masked, [str(oid)], qty):
                    cards.append(str(oid))
            cards = self._clean_code_cards(ctx, masked, cards, qty)
            if not cards and titles and qty:
                # a line is found but no clean pick: name the line and ask the one missing slot; no card (item 13)
                q = prompts.DEGRADED_QUESTIONS["license_kind"] if not (cs0.get("license_kind") or
                                                                       slots.get("license_kind")) else \
                    prompts.DEGRADED_QUESTIONS["term_months"]
                return {"text": prompts.CODE_LINE_ASK_TEXT.format(title=titles[0], q=q), "cards": [],
                        "quick_replies": [], "sources": [], "handoff": False, "confidence": "low",
                        "_operator_button": True, "_degraded": True}
        if not cards and named and not en and not (not qty and titles):
            # the named line has no fitting offer: say so and offer the operator, never cards of another line
            what = f" на срок «{slot_label('term_months', term).lower()}»" if term not in (None, "") else ""
            return {"text": prompts.DEGRADED_NO_FIT_TEXT.format(title=named[0], what=what), "cards": [],
                    "quick_replies": [], "sources": [], "handoff": False, "confidence": "low",
                    "_operator_button": True, "_degraded": True}
        flag = {"_degraded": True}
        if cards:
            cs = pf.client_slots(masked)
            missing = [k for k, v in (("quantity", qty),
                                      ("license_kind", slots.get("license_kind") or ctx.slot_updates.get("license_kind")
                                       or cs.get("license_kind")),
                                      ("term_months", slots.get("term_months") or ctx.slot_updates.get("term_months")
                                       or cs.get("term_months"))) if v in (None, "")]
            # wave 12 (batch 2 item F): a licence slot is asked only when the offers of the cards have it (a token
            # has no term and no «новая / продление»)
            offs = [self._offer(c) for c in cards]
            missing = [k for k in missing if k == "quantity" or any(g(o, k) not in (None, "", "other") for o in offs)]
            if en:
                text = f"{prompts.DEGRADED_CARDS_TEXT_EN} {prompts.DEGRADED_QUESTION_EN if missing else ''}".strip()
            else:
                assume = [x for x, k in (("новая лицензия", "license_kind"), ("срок 1 год", "term_months"))
                          if k in missing]
                q = prompts.DEGRADED_QUESTIONS["quantity"] if "quantity" in missing else (
                    prompts.DEGRADED_QUESTIONS["license_kind"] if "license_kind" in missing else
                    prompts.DEGRADED_DONE_QUESTION)
                head = prompts.DEGRADED_CARDS_TEXT + (" " + prompts.CODE_ASSUME.format(what=", ".join(assume))
                                                      if assume else "")
                text = f"{head} {q}"
            return {"text": text, "cards": cards, "quick_replies": [], "sources": [], "handoff": False,
                    "confidence": "low", "_operator_button": True, **flag}
        if not cards and not qty and titles and titles[0]:
            # the line is found, the quantity band is not known: name the line and ask the quantity (no guess)
            q = prompts.DEGRADED_QUESTION_EN if en else prompts.DEGRADED_QUESTIONS["quantity"]
            head = (prompts.DEGRADED_LINE_TEXT_EN if en else prompts.DEGRADED_LINE_TEXT).format(title=titles[0])
            return {"text": f"{head} {q}", "cards": [], "quick_replies": [], "sources": [], "handoff": False,
                    "confidence": "low", "_operator_button": True, **flag}
        price_q = bool(pf.client_quantity(masked) or re.search(
            r"сколько\s+(?:\w+\s+){0,2}сто|стоимост|почём|почем|как\w*\s+цен|цен[аыу]\s+(?:на|за)\b", masked, re.I))
        for name, _, content in ([] if price_q else (pre.get("calls") or [])):
            entries = _json_or_empty(content).get("entries") or [] if name == "kb_search" else []
            top = entries[0] if entries else None
            sid = str(g(top or {}, "source_id", default="") or "")
            body = " ".join(str(g(top or {}, "answer", "text", default="")).split())
            if top and not top.get("handoff") and sid in ctx.seen.sources and 20 <= len(body):
                sents = [x.text for x in compose.split(body)]
                return {"text": compose.clean(" ".join(sents[:3])) if sents else body[:400], "cards": [],
                        "quick_replies": [], "sources": [sid], "handoff": False, "confidence": "low",
                        "_operator_button": True, **flag}
        if not handoff_ok:
            return None
        return {"text": "", "cards": [], "quick_replies": [], "sources": [], "handoff": True,
                "_code": "model_unavailable", "_reason": "модель недоступна", **flag}

    # ------------------------------------------------------------------ the dialog by code (no model)

    CATALOG_ABSENT_RE = re.compile(r"позици\w*\s+в\s+каталоге(?:\s+магазина)?\s+нет|в\s+каталоге(?:\s+магазина)?\s+"
                                   r"(?:такой\s+позиции\s+|такого\s+(?:товара|продукта)\s+)?нет|нет\s+в\s+каталоге",
                                   re.IGNORECASE)
    SEARCH_TOOLS = {"catalog_search", "lookup_list", "need_variants", "pick_offer", "price_offer", "line_variants",
                    "find_analogs", "need_categories", "compare_offers", "product_page"}

    def _cut_unsearched_absence(self, text: str, ctx: ToolContext, answer: dict, state: dict) -> str:
        """Wave 14 (R05, batch 2 C): «Такой позиции в каталоге магазина нет» needs a catalog search of THIS turn. A
        model answer that says it when no search tool ran (a post-purchase question, a key, an invoice) loses that
        sentence. Code answers (their own `_code`, the spec table, KB paths) and turns with a search are untouched."""
        if not text or not self.CATALOG_ABSENT_RE.search(text):
            return text
        if answer.get("_code") or answer.get("_table") or state.get("path") not in (None, "one_call", "multi"):
            return text
        if self.SEARCH_TOOLS & set(ctx.tools_used) or ctx.absent or ctx.edition_absent or ctx.list_items:
            return text
        cut = compose.drop_sentences(text, lambda s: bool(self.CATALOG_ABSENT_RE.search(s)), keep_if_empty=False)
        return cut if cut.strip() else text

    SUM_ASK_RE = re.compile(r"в\s+сумме|сумм\w+\s+(?:двух|обо\w*|всех|вместе)|сложи\w*|сложить|"
                            r"(?:общая|итоговая)\s+(?:сумма|стоимость)|сколько\s+(?:будет\s+)?вместе|"
                            r"оба\s+вместе|обе\s+вместе", re.IGNORECASE)

    def _sum_cards_core(self, dialog_id: str, masked: str) -> dict | None:
        """«Сколько в сумме с первым?»: the sum of two shown card totals by code (the agent used to say «сумму двух
        позиций одним числом не считаю»). The cards: the last answer's two cards, else its card and the one before
        it. None when the message does not ask for a sum or fewer than two priced cards were shown."""
        if not self.SUM_ASK_RE.search(masked or ""):
            return None
        shown: list[dict] = []
        for m in reversed(self.store.messages(dialog_id)):
            if m["role"] != "assistant":
                continue
            cs = ((m.get("meta") or {}).get("rendered") or {}).get("cards") or []
            for c in reversed(cs):
                if c.get("total") not in (None, "") and all(str(c["offer_id"]) != str(x["offer_id"]) for x in shown):
                    shown.append(c)
            if len(shown) >= 2:
                break
        if len(shown) < 2:
            return None
        a, b = list(reversed(shown[:2]))
        total = Decimal(str(a["total"])) + Decimal(str(b["total"]))
        text = (f"Сумма двух позиций: {_money(a['total'])} ({str(a.get('name') or a['offer_id'])[:70]}) + "
                f"{_money(b['total'])} ({str(b.get('name') or b['offer_id'])[:70]}) = {_money(total)}.")
        return {"text": text, "cards": [str(a["offer_id"]), str(b["offer_id"])], "quick_replies": [], "sources": [],
                "handoff": False, "confidence": "high", "_sum": True}

    def _last_agent(self, dialog_id: str) -> dict | None:
        """The last agent (or manager) message of the dialog, or None."""
        return next((m for m in reversed(self.store.messages(dialog_id)) if m["role"] in ("assistant", "manager")), None)

    def _asked_slots(self, dialog_id: str, slots: dict, turn_no: int) -> list[str]:
        """The slots that the agent's last message asked: the code question of the previous turn (slot `code_asked`),
        else the question sentences of the last agent text (a model question)."""
        asked = slots.get("code_asked") or {}
        if isinstance(asked, dict) and asked.get("slot") and int(asked.get("turn") or 0) == turn_no - 1:
            return [str(asked["slot"])]
        last = self._last_agent(dialog_id)
        if last is None or last["role"] != "assistant" or (last.get("meta") or {}).get("cards"):
            return []
        return codeflow.asked_slots(last.get("content") or "")

    def _event_step(self, ctx: ToolContext, state: dict, name: str, args: dict, res: Any) -> None:
        state.setdefault("code_events", []).append(
            self._code_step(ctx, state, name, args, res.summary, res.ms, len(res.content), _json_or_empty(res.content),
                            res.ok))

    async def _code_dialog(self, ctx: ToolContext, pre: dict, slots: dict, masked: str, state: dict) -> dict | None:
        """The owner's scenario with no model: need → up to 3 questions (one per turn) → 2 variants → the analog
        question with sources. None when the message is none of these (the old code answer follows)."""
        upd = {k: v for k, v in ctx.slot_updates.items() if v not in (None, "")}
        answer_slots = state.get("slot_answer") or {}
        merged = {**slots, **upd, **codeflow.client_facts(masked), **answer_slots}
        proposal = [str(x) for x in (slots.get("proposal") or slots.get("chosen_offers") or [])]
        if ANALOG_RE.search(masked) and (proposal or pre.get("cards")):
            return await self._code_analog(ctx, proposal or list(pre["cards"]), state)
        plan = pre.get("plan")
        hits = list(state.get("need_hits") or (plan.need_hits if plan is not None else []))
        if not hits and not slots.get("proposed") and not slots.get("need") and not answer_slots \
                and not pre.get("calls"):
            try:
                hits = [as_dict(h) for h in (self.catalog.need_categories(masked) or [])][:2]
            except Exception:  # noqa: BLE001  optional method
                hits = []
        named = bool(pre.get("cards") or ctx.list_items or (plan is not None and plan.product_query))
        cats = merged.get("need_categories") or merged.get("need_hint_categories")
        if named and not pre.get("cards") and not ctx.list_items and slots.get("need_categories") \
                and int(slots.get("questions_asked", 0) or 0) >= 1 and SLOT_INFRA_RE.search(masked):
            # wave 21: «почтовый сервер Exchange, на компьютерах Windows» answers the infrastructure question of a
            # need dialog; it names no product to sell («… для Exchange Server» service lines)
            nv = self._named_vendor(masked)
            if not nv or INFRA_VENDOR_RE.search(nv):
                named = False
                answer_slots = answer_slots or {k: v for k, v in codeflow.client_facts(masked).items() if v}
        if slots.get("proposed") or (named and not answer_slots):
            return None
        if hits:
            cats = list(dict.fromkeys(int(c) for h in hits for c in (g(h, "category_ids", default=[]) or [])))
            titles = list(dict.fromkeys(str(g(h, "need", "title")) for h in hits if g(h, "need", "title")))
            ctx.slot_updates["need"] = ", ".join(titles) or merged.get("need")
            ctx.slot_updates["need_categories"] = cats
            nid = next((g(h, "need_id") for h in hits if g(h, "need_id")), None)
            if nid:
                ctx.slot_updates.setdefault("need_id", nid)
        elif not (cats and answer_slots):
            return None
        elif not merged.get("need") and merged.get("need_hint"):
            ctx.slot_updates["need"] = merged["need_hint"]
            ctx.slot_updates["need_categories"] = cats
        for k in ("quantity", "platform", "license_kind", "term_months", "org_type"):
            if merged.get(k) not in (None, "") and k not in ctx.slot_updates:
                ctx.slot_updates[k] = merged[k]
        asked_n = int(slots.get("questions_asked", 0) or 0)
        need = str(ctx.slot_updates.get("need") or merged.get("need") or "").strip()
        for slot in ("platform", "quantity", "license_kind"):
            if merged.get(slot) in (None, "") and asked_n < MAX_QUESTIONS:
                q, quick = prompts.CODE_QUESTIONS[slot]
                home_need = str(ctx.slot_updates.get("need_id") or merged.get("need_id") or "").startswith("home_")
                if slot == "platform" and home_need:
                    q, quick = prompts.CODE_HOME_PLATFORM_Q  # wave 21: a home user has devices, not servers
                head = ""
                if hits and asked_n == 0:
                    qty = merged.get("quantity")
                    head = prompts.CODE_NEED_HEAD.format(need=need.lower(), qty=f", на {qty}" if qty else "")
                return {"text": f"{head} {q}".strip(), "cards": [], "quick_replies": list(quick), "sources": [],
                        "handoff": False, "confidence": "low", "_operator_button": True, "_code_asked": slot}
        return await self._code_variants(ctx, [int(c) for c in cats or []], merged, need, asked_n, state)

    async def _code_variants(self, ctx: ToolContext, cats: list[int], merged: dict, need: str, asked_n: int,
                             state: dict) -> dict | None:
        """Two variants by need_variants (the same catalog call as the model path), text and cards by code."""
        if not cats:
            return None
        qty = merged.get("quantity")
        sl = {k: merged[k] for k in ("license_kind", "term_months", "org_type") if merged.get(k) not in (None, "")}
        ctx.dialog_slots["questions_asked"] = max(1, asked_n)  # the code asked its questions already
        args = {"category_ids": cats, **({"quantity": int(qty)} if qty else {}), **({"slots": sl} if sl else {}),
                **({"query": need} if need else {})}
        res = await run_tool("need_variants", args, ctx)
        self._event_step(ctx, state, "need_variants", args, res)
        data = _json_or_empty(res.content)
        views = [v for v in data.get("variants") or [] if (v.get("offer") or {}).get("offer_id")][:2]
        if not views:
            return None
        lines = []
        for i, v in enumerate(views, 1):
            oid = str(v["offer"]["offer_id"])
            reason = v.get("reason") or self._variant_reason(oid)
            lines.append(f"{i}. {{{{name:{oid}}}}}" + (f": {reason}." if reason else "."))
        assume = [x for x, on in (("новая лицензия", not merged.get("license_kind")),
                                  ("срок 1 год", merged.get("term_months") in (None, ""))) if on]
        head = prompts.CODE_VARIANTS_HEAD if len(views) >= 2 else prompts.CODE_VARIANT_ONE_HEAD
        tail = (prompts.CODE_ASSUME.format(what=", ".join(assume)) + " " if assume else "") + \
            (prompts.CODE_VARIANTS_ASK if len(views) >= 2 else prompts.CODE_VARIANT_ONE_ASK)
        return {"text": head + "\n" + "\n".join(lines) + "\n" + tail,
                "cards": [str(v["offer"]["offer_id"]) for v in views],
                "quick_replies": ["Первый вариант", "Второй вариант"] if len(views) >= 2 else ["Да, оформить КП"],
                "sources": [],
                "handoff": False, "confidence": "medium", "_operator_button": True}

    def _pair_fixed(self, ans: dict, ctx: ToolContext, dialog: dict, masked: str) -> dict:
        """Wave 17 (item 0): a code answer of the first proposal for a need gets the code-ranked pair too."""
        try:
            _, fix, _ = self._guards({"text": "", "quick_replies": [], "sources": [], "handoff": False,
                                      **ans, "cards": list(ans.get("cards") or [])}, ctx, dialog, masked)
        except Exception as e:  # noqa: BLE001  the code answer stays
            log.warning("pair fix failed: %s", e)
            return ans
        if fix.get("_pair_fixed"):
            return {**ans, "cards": fix["cards"], "text": fix["text"]}
        return ans

    def _pure_need_first(self, ctx: ToolContext, dialog: dict, masked: str, state: dict) -> bool:
        """Wave 28: turn 1 of the dialog is a pure need request («хотим защитить почту и файлы на 50 сотрудников»):
        the need map matched it, no product page is open, and the message names no catalog product, vendor or
        article (the detectors of the fast paths). Only such a dialog gets the need_dialog flag."""
        if int(state.get("turn_no") or 0) != 1 or dialog["slots"].get("need_dialog"):
            return False
        if len(self._client_msgs(ctx.dialog_id)) > 1:
            return False
        url = getattr(ctx, "page_url", None) or dialog.get("page_url") or ""
        if re.sub(r"[?#].*$", "", re.sub(r"^https?://[^/]+", "", url)).strip("/"):
            return False  # a product or section page names the product
        hits = state.get("need_hits") or []
        if not (hits or ctx.slot_updates.get("need_categories") or ctx.slot_updates.get("need_hint_categories")):
            return False
        if self._named_vendor(masked) or article_codes(masked) or pf.product_query(masked, self.vendors()):
            return False
        plan = (state.get("pre") or {}).get("plan") if isinstance(state.get("pre"), dict) else None
        return not (plan is not None and getattr(plan, "product_query", None))

    def _need_question_code(self, ctx: ToolContext, dialog: dict, masked: str, answer: dict | None) -> dict | None:
        """Wave 28b: in a need_dialog, a turn with no card, no hand-off and no «?» gives the client nothing to answer
        (the model wrote its plan: «Нужно уточнить инфраструктуру одним сообщением…»). The code asks the open slots
        itself: the mail server, the OS, the licence kind and term (at most 3, numbered). All known: None (the
        first-proposal rule shows the pair)."""
        if answer is None or ctx.kp_url:
            return None
        slots = dialog["slots"]
        if not (slots.get("need_dialog") or ctx.slot_updates.get("need_dialog")) or slots.get("proposed"):
            return None
        if (answer.get("cards") or answer.get("handoff") or ctx.handoff is not None or answer.get("kp_url")
                or "?" in str(answer.get("text") or "")):
            return None
        said = " \n".join(self._client_msgs(ctx.dialog_id) + [masked])
        qs = []
        if not re.search(r"exchange|почтов\w*\s+сервер|сервер\w*\s+почт|сво\w+\s+(?:почт|сервер)|облак|яндекс\s*360|"
                         r"google|gmail|mail\.ru|postfix|zimbra", said, re.IGNORECASE):
            qs.append("Где работает почта: свой почтовый сервер (Exchange, Linux) или облачная почта?")
        if not re.search(r"windows|виндовс|linux|линукс|astra|астр[аеы]|ред\s*ос|mac", said, re.IGNORECASE):
            qs.append("Какая ОС на рабочих местах?")
        if not (re.search(r"нов\w+|продл\w*", said, re.IGNORECASE)
                and re.search(r"\bгод\w*|\bлет\b|\bмес\w*", said, re.IGNORECASE)):
            qs.append("Нужна новая лицензия или продление, и на какой срок?")
        if not qs:
            return None
        text = "Чтобы подобрать точно, уточню:\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(qs[:3], 1))
        # the answer's buttons and flags stay (a deadline answer keeps its «Позвать оператора» button)
        return {**answer, "text": text, "cards": [], "sources": [], "handoff": False}

    def _need_first_cards(self, ctx: ToolContext, dialog: dict, masked: str, answer: dict | None,
                          state: dict) -> dict | None:
        """Wave 28 (R09 fixes 3, 4): the first proposal of a need dialog comes from the code. Conditions: the stored
        slots hold a need of an EARLIER turn, no proposal with cards was made, the client's message is a slot answer
        (no question, operator, special-terms, analog or tender ask, no product named to buy). Then the cards are the
        top priced variants of need_variants with the dialog's slots, ordered by the client's budget, whatever cards
        or hand-off (no_price, not_in_catalog, low_confidence) the model produced. The model's text stays only when
        its cards are exactly these. Returns the new answer, or None (rule off, or the model's answer already fits:
        state["need_first"] is then set and the budget line goes into the card reasons)."""
        if ctx.kp_url or answer is None:
            return None
        slots = dialog["slots"]
        if not slots.get("need_dialog"):
            return None  # only the «client does not know the product» dialog, flagged at turn 1 (_pure_need_first)
        cats = slots.get("need_categories") or slots.get("need_hint_categories")  # stored by an earlier turn
        if not cats or slots.get("proposed"):
            return None  # (no questions_asked check: a model question with no «?» is not counted, live run 2)
        if any(m.get("role") == "assistant" and (m.get("meta") or {}).get("cards")
               for m in self.store.messages(ctx.dialog_id)):
            return None
        if ("?" in masked or wants_operator(masked) or discount_ask(masked) or ANALOG_RE.search(masked)
                or policy.TENDER_RE.search(masked) or not SLOT_ANSWER_RE.search(masked)):
            return None
        hcode = (ctx.handoff or {}).get("code") if isinstance(ctx.handoff, dict) else None
        if (ctx.handoff is not None and hcode not in FIRST_CARDS_CODES) or answer.get("_code") not in FIRST_CARDS_CODES:
            return None
        for earlier in self._client_msgs(ctx.dialog_id):
            if earlier == masked:
                continue  # the current message is judged below (own infrastructure may name a vendor)
            ev = self._named_vendor(earlier)
            if ev and not INFRA_VENDOR_RE.search(ev):
                return None  # «нужен MDaemon Standard» → «25 пользователей на год»: a product dialog, not a need one
        nv = self._named_vendor(masked)
        if nv and not INFRA_VENDOR_RE.search(nv) and not (own_infra(masked) and not BUY_VERB_RE.search(masked)):
            return None  # «нужен MDaemon Standard на 25» names a product to buy: the product path answers
        if nv and BUY_VERB_RE.search(masked) and not own_infra(masked):
            return None
        had_cards = bool(answer.get("cards"))
        had_handoff = bool(answer.get("handoff") or ctx.handoff is not None)
        qty = seat_count(masked) or slots.get("quantity")
        if (not had_cards and not had_handoff and str(answer.get("text") or "").rstrip().endswith("?")
                and not (qty and SLOT_INFRA_RE.search(masked)
                         and (seat_count(masked) or codeflow.client_budget(masked)
                              or re.search(r"\bгод\w*|\bлет\b|\bмес\w*|лиценз\w*", masked, re.IGNORECASE)))):
            # a further clarifying question is a full turn while the count or the infrastructure is still open; with
            # both known (live run: the model asked the mail server again after «Postfix, Windows») it is a lost turn
            return None
        from app.agent.tools import _need_variants  # noqa: PLC0415
        try:
            data, _ = _need_variants({"category_ids": list(cats), **({"quantity": int(qty)} if qty else {})}, ctx)
        except Exception as e:  # noqa: BLE001  the old behaviour stays
            log.warning("need first cards need_variants failed: %s", e)
            return None
        views = [v for v in (data.get("variants") or []) if v.get("offer") and not v.get("bundle")
                 and v.get("status") == "exact" and g(self._offer(str(v["offer"]["offer_id"])), "price")]
        totals = {str(v["offer"]["offer_id"]): v.get("total") for v in views}
        pair = list(dict.fromkeys(totals))[:2]
        if not pair or (len(pair) < 2 and len(answer.get("cards") or []) >= 2):
            return None  # one code variant never replaces the model's two cards
        budget = self._real_budget(ctx.dialog_id, ctx, None)
        pair = budget_order(pair, totals, budget)
        state["need_first"] = True
        ctx.need_budget = budget
        self._log({"dialog_id": ctx.dialog_id, "turn": state.get("turn_no"), "tool": "need_first_cards",
                   "pair": pair, "model_cards": list(answer.get("cards") or []), "budget": budget})
        text = str(answer.get("text") or "")
        if (list(answer.get("cards") or []) == pair and not had_handoff and text.strip() and not cut_text(text)
                and answer.get("confidence") != "low" and not NOT_FOUND_RE.search(text)):
            return None  # the model's cards are the code's, its text describes them
        ctx.handoff = None  # infrastructure is no reason for a hand-off: the code's variants are the answer
        if len(pair) == 2:
            text = self._pair_text(ctx, pair)
        else:
            from app.agent.tools import cover_reason  # noqa: PLC0415
            cov, miss = ctx.cover_needs.get(pair[0]) or [], ctx.missing_needs.get(pair[0]) or []
            reason = cover_reason(cov, miss) if (cov or miss) else self._variant_reason(pair[0])
            text = (prompts.CODE_VARIANT_ONE_HEAD + "\n" + f"1. {{{{name:{pair[0]}}}}}" + (f": {reason}." if reason
                                                                                           else ".")
                    + "\n" + prompts.CODE_VARIANT_ONE_ASK)
        return {"text": text, "cards": pair, "quick_replies": [], "sources": [], "handoff": False,
                "confidence": "high", "_need_code": True}

    def _need_fallback(self, ctx: ToolContext, dialog: dict, masked: str, answer: dict | None,
                       state: dict) -> dict | None:
        """Wave 20: a need dialog, the client's turn answers the clarifying question, and the model's turn ends with
        no cards (checker rejection, empty or cut text, low-confidence fallback, deadline). The code calls
        need_variants with the dialog's slots and answers with the two top variants (the text and the card order of
        the wave-17 selection guard). None: the old behaviour stays (no need, a topic change, no priced pair)."""
        # wave 23 (cust-1-mail-files-50): this is also the need guard of _finish, the one place every path passes.
        # A lost turn is: no answer, no cards, or a hand-off the client did not ask for (absence, low confidence,
        # checker or model failure, also when the model called the handoff tool itself)
        if ctx.kp_url:
            return None
        hcode = (ctx.handoff or {}).get("code") if isinstance(ctx.handoff, dict) else None
        if ctx.handoff is not None and hcode not in NEED_GUARD_CODES:
            return None
        if answer is not None:
            text = str(answer.get("text") or "")
            lost_handoff = bool(answer.get("handoff") or ctx.handoff is not None) and \
                answer.get("_code") in NEED_GUARD_CODES and hcode in NEED_GUARD_CODES
            weak = (answer.get("confidence") == "low" or answer.get("_partial") or not text.strip() or cut_text(text)
                    or state.get("path") == "deadline_code" or bool(NOT_FOUND_RE.search(text)))
            if answer.get("cards") or answer.get("kp_url") or answer.get("_kp_only"):
                return None
            if (answer.get("handoff") or ctx.handoff is not None) and not lost_handoff:
                return None
            # a question (the model's or the code's next slot question) is a full turn, not a lost one; on a model
            # failure the code's slot question is not: the pair answers with the stated assumptions
            degraded = bool(answer.get("_degraded") or state.get("degraded"))
            if not lost_handoff and not degraded and (not weak or text.rstrip().endswith("?")):
                return None
        slots = dialog["slots"]
        if slots.get("proposed") or int(slots.get("questions_asked", 0)) < 1:
            return None
        merged = {**slots, **{k: v for k, v in ctx.slot_updates.items() if v not in (None, "")}}
        cats = slots.get("need_categories") or merged.get("need_categories") or merged.get("need_hint_categories")
        if not cats or not self._need_mode(ctx, dialog):
            return None
        # the client's turn fills the slots; a question, an operator ask, a discount or an analog ask is another topic
        if ("?" in masked or wants_operator(masked) or discount_ask(masked) or ANALOG_RE.search(masked)
                or not SLOT_ANSWER_RE.search(masked)):
            return None
        nv = self._named_vendor(masked)
        if nv and not INFRA_VENDOR_RE.search(nv):
            return None  # «нужен Kaspersky на 50» names a product: the product path answers
        # the client's own seat count (50 workstations); the servers are never added (the model's 52 is not used)
        qty = seat_count(masked) or slots.get("quantity") or merged.get("quantity")
        if len(ctx.variant_pair) != 2:
            from app.agent.tools import _need_variants  # noqa: PLC0415
            try:
                _need_variants({"category_ids": list(cats), **({"quantity": int(qty)} if qty else {})}, ctx)
            except Exception as e:  # noqa: BLE001  the old behaviour stays
                log.warning("need fallback need_variants failed: %s", e)
                return None
        if len(ctx.variant_pair) != 2:
            return None
        pair = list(ctx.variant_pair)
        if not all(g(self._offer(o), "price") for o in pair):
            return None  # no priced pair: the old behaviour stays
        ctx.handoff = None  # the hand-off the client did not ask for is refused: the pair is the answer
        return {"text": self._pair_text(ctx, pair), "cards": pair, "quick_replies": [], "sources": [],
                "handoff": False, "confidence": "high", "_need_code": True}

    def _pair_text(self, ctx: ToolContext, pair: list[str]) -> str:
        """Wave 17 (item 0): the text of the two variants the code ranked, one reason line each (as _code_variants)."""
        from app.agent.tools import cover_reason  # noqa: PLC0415
        lines = []
        for i, oid in enumerate(pair, 1):
            cov, miss = ctx.cover_needs.get(oid) or [], ctx.missing_needs.get(oid) or []
            reason = cover_reason(cov, miss) if (cov or miss) else self._variant_reason(oid)
            lines.append(f"{i}. {{{{name:{oid}}}}}" + (f": {reason}." if reason else "."))
        return prompts.CODE_VARIANTS_HEAD + "\n" + "\n".join(lines) + "\n" + prompts.CODE_VARIANTS_ASK

    def _line_of(self, oid: str) -> dict:
        lid = g(self._offer(oid), "line_id")
        fn = getattr(self.catalog, "get_line", None)
        if not lid or not callable(fn):
            return {}
        try:
            return as_dict(fn(str(lid))) or {}
        except Exception:  # noqa: BLE001  optional method
            return {}

    def _variant_reason(self, oid: str) -> str:
        ln = self._line_of(oid)
        parts = [str(g(ln, "vendor", default="") or self._vendor(oid) or "")]
        if g(ln, "is_russian"):
            parts.append("российское ПО")
        return ", ".join(p for p in parts if p)

    async def _code_analog(self, ctx: ToolContext, base: list[str], state: dict) -> dict | None:
        """«а есть ли российский аналог?» by code: the catalog flag of the shown products and find_analogs, with
        the source of each flag. Nothing confirmed: an honest short text and the operator offer."""
        from app.agent.tools import _line  # noqa: PLC0415  (registers the ru: source of a line)
        russian, other = [], []
        for oid in list(dict.fromkeys(base))[:2]:
            ln = self._line_of(oid)
            if not ln:
                continue
            v = _line(ln, ctx)
            (russian if v.get("russian") else other).append(v)
        sources = [v["source_id"] for v in russian if v.get("source_id")]
        parts: list[str] = []
        if russian:
            names = " и ".join(f"«{v['title']}»" for v in russian)
            from app.agent.tools import RUSSIAN_VENDOR_TEXT  # noqa: PLC0415
            labels = list(dict.fromkeys(str(v.get("russian_source") or "") for v in russian if v.get("russian_source")))
            numbered = [x for x in labels if x != RUSSIAN_VENDOR_TEXT]
            src = "; ".join(numbered) if numbered else "по данным каталога: российский вендор, регистрационного номера в фиде нет"
            head = prompts.CODE_RU_BOTH if len(russian) >= 2 else prompts.CODE_RU_ONE
            parts.append(head.format(names=names) + (f" ({src})." if src else "."))
            # wave 14 (R05 item 6): the shown products are Russian already: the true sentence stays as it is, and up
            # to 2 OTHER priced Russian lines of the same class follow it (names only; the cards stay the shown ones)
            saved_cards = list(ctx.analog_cards)  # the extra search shows no cards: the shown ones stay the answer
            try:
                have = {str(v["title"]).lower() for v in russian}
                extra: list[str] = []
                for v in russian[:2]:
                    args = {"line_id": v["line_id"], "russian_only": True}
                    res = await run_tool("find_analogs", args, ctx)
                    self._event_step(ctx, state, "find_analogs", args, res)
                    for x in _json_or_empty(res.content).get("lines") or []:
                        t = str(x.get("title") or "")
                        if (x.get("russian") and x.get("offer_id") and t and t.lower() not in have
                                and not any(t.lower().startswith(h) or h.startswith(t.lower()) for h in have)
                                and t not in extra):
                            extra.append(t)
                    if len(extra) >= 2:
                        break
                if extra:
                    parts.append(prompts.CODE_RU_MORE.format(names=", ".join(f"«{t}»" for t in extra[:2])))
                    sources += [v["source_id"] for v in russian if v.get("source_id")]
            except Exception as e:  # noqa: BLE001  the true sentence stands alone when the extra search fails
                log.info("ru more failed: %s", e)
            ctx.analog_cards[:] = saved_cards
        cards: list[str] = []
        for v in other:
            args = {"line_id": v["line_id"], "russian_only": True}
            res = await run_tool("find_analogs", args, ctx)
            self._event_step(ctx, state, "find_analogs", args, res)
            found = [x for x in (_json_or_empty(res.content).get("lines") or []) if x.get("russian")][:2]
            # wave 12 (R04b item 4): the text names only the analogs that get a card (an ordinal then resolves)
            carded = [x for x in found if x.get("offer_id")]
            if carded:
                parts.append(prompts.CODE_RU_ANALOGS.format(title=v["title"], names=", ".join(
                    f"«{x['title']}»" for x in carded)))
                for x in carded:
                    if x.get("term_absent") is not None:
                        from app.agent.sums import term_words  # noqa: PLC0415
                        what = "Бессрочной лицензии" if x["term_absent"] == 0 else \
                            f"Лицензии {term_words(x['term_absent'])}"
                        parts.insert(0, f"{what} у «{x['title']}» в каталоге нет: в карточке ближайший вариант.")
                sources += [x["source_id"] for x in carded if x.get("source_id")]
                cards += [x["offer_id"] for x in carded if x["offer_id"] not in cards][:2]
            else:
                parts.append(prompts.CODE_RU_NONE.format(title=v["title"]))
        sources = list(dict.fromkeys(s for s in sources if s in ctx.seen.sources))
        if not sources:
            return {"text": prompts.CODE_RU_UNKNOWN, "cards": [], "quick_replies": [], "sources": [],
                    "handoff": False, "confidence": "low", "_operator_button": True}
        two = len(cards) >= 2 or (not cards and len(base) >= 2)
        ask = prompts.CODE_VARIANTS_ASK if two else prompts.CODE_VARIANT_ONE_ASK
        quick = ["Первый вариант", "Второй вариант"] if two else ["Да, оформить КП"]
        return {"text": " ".join(parts) + " " + ask, "cards": cards[:2], "quick_replies": quick, "sources": sources,
                "handoff": False, "confidence": "medium", "_operator_button": True}

    # ------------------------------------------------------------------ wave 8: code turns on the normal path

    async def _code_turn(self, ctx: ToolContext, masked: str, slots: dict, lang: str, state: dict) -> dict | None:
        """Turns that code answers on the normal path too (the model drifted on them in the jury round):
        - «а есть ли российский аналог?» after a proposal: _code_analog (catalog flags, find_analogs priced for the
          dialog quantity, sources);
        - the quantity after «Редакции X в каталоге нет … Сколько пользователей?»: the pick of the closest line by code.
        None = the normal path answers."""
        if lang == "en" or not env_on("FAST_PATHS") or not env_on("CODE_TURNS") or self.mode == "assist":
            return None
        special = (policy.TENDER_RE.search(masked) or policy.DOCS_RE.search(masked) or discount_ask(masked)
                   or policy.BIG_TERMS_RE.search(masked))
        if special:
            return None
        proposal = [str(x) for x in (slots.get("proposal") or slots.get("chosen_offers") or [])]
        if (ANALOG_RE.search(masked) and proposal and not choice.wants_analog(masked)
                and len(re.findall(r"\w+", masked)) <= 20 and not article_codes(masked)):
            flow = await self._code_analog(ctx, proposal, state)
            if flow is not None and flow.get("sources"):
                return {**flow, "_path": "code_analog"}
            return None
        lid = slots.get("ea_line")
        if lid and not slots.get("proposed"):
            qty = (state.get("slot_answer") or {}).get("quantity") or pf.client_quantity(masked)
            if qty:
                cand = await self._edition_pick(ctx, str(lid), int(qty), masked, slots, state)
                if cand is not None:
                    return {**cand, "_path": "code_edition_pick"}
        return None

    async def _edition_pick(self, ctx: ToolContext, lid: str, qty: int, masked: str, slots: dict,
                            state: dict) -> dict | None:
        """The pick of the closest real line for the client's quantity (new licence, the client's term or 1 year)."""
        cs = codeflow.client_facts(masked)
        term = cs.get("term_months") if cs.get("term_months") is not None else slots.get("term_months")
        kind = cs.get("license_kind") or slots.get("license_kind") or "new"
        term = int(term) if term not in (None, "") else 12
        args = {"line_id": lid, "quantity": int(qty), "slots": {"license_kind": kind, "term_months": term}}
        res = await run_tool("pick_offer", args, ctx)
        self._event_step(ctx, state, "pick_offer", args, res)
        d = _json_or_empty(res.content)
        oid = (d.get("offer") or {}).get("offer_id")
        if d.get("status") != "exact" or not oid or not (ctx.picks.get(oid) or {}).get("total"):
            return None
        pick = ctx.picks[oid]
        cov = covers_text(self._offer(oid), pick) or f"{pick.get('quantity')} шт."
        if pick.get("coverage") == "reserve" or (pick.get("covers") and int(pick["covers"]) > int(qty)):
            cov += ", с запасом"
        assume = ", ".join([slot_label("license_kind", kind).lower() + (" лицензия" if kind == "new" else ""),
                            slot_label("term_months", term).lower()])
        ctx.slot_updates.update({"quantity": int(qty), "ea_line": False})
        return {"text": prompts.EDITION_PICK_TEXT.format(oid=oid, cov=cov, assume=assume), "cards": [oid],
                "quick_replies": [], "sources": [], "handoff": False, "confidence": "high"}

    async def _fast_edition(self, ctx: ToolContext, masked: str, slots: dict, pre: dict, lang: str,
                            state: dict) -> tuple[str, dict] | None:
        """«нужен MDaemon Standard»: the edition is not in the feed. The first sentence says so and names the closest
        real line; then the number of users (one question), or at once the pick when the client gave it. Add-ons are
        never offered. No model call (wave 8, item 3)."""
        e = ctx.edition_absent
        if not e or lang == "en" or not env_on("FAST_PATHS") or self.mode == "assist" or slots.get("proposed"):
            return None
        if (policy.TENDER_RE.search(masked) or policy.DOCS_RE.search(masked) or discount_ask(masked)
                or ANALOG_RE.search(masked) or article_codes(masked)):
            return None
        head = prompts.EDITION_ABSENT_TEXT.format(word=e["word"], closest=e["closest"])
        plan = pre.get("plan")
        qty = (plan.quantity if plan is not None else None) or slots.get("quantity")
        ctx.slot_updates.update({"line_id": e["line_id"], "ea_line": e["line_id"]})
        if qty:
            cand = await self._edition_pick(ctx, e["line_id"], int(qty), masked, slots, state)
            if cand is not None:
                return "fast_edition_pick", {**cand, "text": head + " " + cand["text"]}
            return None
        unit = str(g(self._line_hit(e["line_id"]), "unit_kind", default="") or "")
        q = prompts.EDITION_QTY_Q.get(unit, prompts.EDITION_QTY_Q["user"])
        return "fast_edition", {"text": f"{head} {q}", "cards": [], "quick_replies": [], "sources": [],
                                "handoff": False, "confidence": "high", "_code_asked": "quantity"}

    def _line_hit(self, lid: str) -> dict:
        fn = getattr(self.catalog, "get_line", None)
        try:
            return as_dict(fn(str(lid))) or {} if callable(fn) else {}
        except Exception:  # noqa: BLE001
            return {}

    # ------------------------------------------------------------------ wave 8: strict cards of the code paths

    def _named_vendor(self, masked: str) -> str | None:
        """The catalog vendor that the client's own vendor word names («Kaspersky» → «Лаборатория Касперского»)."""
        fn = getattr(self.catalog, "vendor_known", None)
        if not callable(fn):
            return None
        try:
            hit = as_dict(fn(masked))
        except Exception:  # noqa: BLE001
            return None
        if not hit or not self._client_vendor_word(hit, masked):
            return None
        if (infra_named(masked) and INFRA_VENDOR_RE.search(str(g(hit, "vendor") or ""))
                and re.search(r"почт|mail|exchange|360|workspace", masked, re.IGNORECASE)):
            return None  # wave 21: the client's own mail service is his infrastructure, not the vendor he asks for
        return str(g(hit, "vendor") or "") or None

    @staticmethod
    def _client_unit(masked: str, qty: Any) -> str | None:
        units = client_units(masked)
        try:
            q = int(qty) if qty not in (None, "") else None
        except (TypeError, ValueError):
            q = None
        return next((k for n, _, k in units if q is None or n == q), None)

    def _clean_code_cards(self, ctx: ToolContext, masked: str, oids: list[str], qty: Any) -> list[str]:
        """Cards that code may show with no model check (wave 8, item 13): priced; the named vendor's own offer; the
        client's licence unit; no add-on the client did not name; a new licence (unless he asked another kind) with
        his term; no academic, state or NGO licence for a company; a pick that covers his quantity; and never a total
        10 times above the cheapest card of the same answer."""
        from app.catalog.variants import NEW_KINDS  # noqa: PLC0415  (module A, read only)
        texts = " ".join(self._client_msgs(ctx.dialog_id) + [masked])
        vendor = self._named_vendor(masked)
        unit = self._client_unit(masked, qty)
        cs = codeflow.client_facts(texts)
        want_kind = cs.get("license_kind") or ctx.dialog_slots.get("license_kind")
        edu = bool(re.search(r"школ|вуз|университет|колледж|образоват|учебн|студент|академ", texts, re.I))
        out: list[str] = []
        for oid in dict.fromkeys(str(x) for x in oids):
            o = self._offer(oid)
            if not o or g(o, "price") in (None, "", 0, "0"):
                continue
            if vendor and str(g(o, "vendor", default="") or "") != vendor:
                continue
            if ADDON_NAME_RE.search(str(g(o, "display_name", "name", default=""))) and not ADDON_NAME_RE.search(texts):
                continue
            ln = self._line_of(oid)
            if ln.get("is_addon") and not ADDON_NAME_RE.search(texts):
                named = [t for t in norm_tokens(str(ln.get("title") or "")) if len(t) >= 4
                         and t not in norm_tokens(str(ln.get("addon_of") or ""))]
                if not any(t in norm_tokens(texts) for t in named):
                    continue
            if unit_conflict(unit, g(o, "unit_kind")):
                continue
            want_term = cs.get("term_months") if cs.get("term_months") is not None else ctx.dialog_slots.get("term_months")
            t = g(o, "term_months")
            if t not in (None, "") and (str(t) != str(want_term) if want_term not in (None, "")
                                        else int(t) not in (0, 12)):
                continue  # the client's term, else 1 year by default (perpetual passes)
            kind = str(g(o, "license_kind", default="") or "")
            if (want_kind in (None, "", "new") and kind and kind not in NEW_KINDS) or \
                    (want_kind not in (None, "", "new") and kind and kind != want_kind):
                continue
            if not edu and str(g(o, "org_type", default="") or "") in ("academic", "government", "nonprofit"):
                continue
            pick = ctx.picks.get(oid) or {}
            if pick.get("coverage") not in (None, "exact", "reserve", "band"):
                continue
            try:
                if qty and pick.get("covers") and int(pick["covers"]) < int(qty):
                    continue
            except (TypeError, ValueError):
                pass
            out.append(oid)
        totals = {}
        for oid in out:
            p = ctx.picks.get(oid) or {}
            try:
                totals[oid] = Decimal(str(p.get("total") or g(self._offer(oid), "price")))
            except Exception:  # noqa: BLE001
                continue
        if len(totals) >= 2:
            low = min(totals.values())
            out = [o for o in out if o not in totals or totals[o] <= low * 10]
        return out

    def _line_has_prices(self, ctx: ToolContext, dialog: dict) -> bool:
        """The line of this request (the dialog line slot, else the line of the product page) has priced offers."""
        fn = getattr(self.catalog, "priced_offers_like", None)
        if not callable(fn):
            return False
        lids = [str(x) for x in (ctx.slot_updates.get("line_id"), dialog["slots"].get("line_id")) if x]
        for info in (ctx.slot_updates.get("page_info"), dialog["slots"].get("page_info")):
            m = re.search(r"line_id=([^\s:]+)", str(info or ""))
            if m:
                lids.append(m.group(1))  # the product page of a line (no offer id in the URL)
        oid = pf.page_offer_id(dialog.get("page_url") or "")
        if oid:
            lid = g(self._offer(oid), "line_id")
            if lid:
                lids.append(str(lid))
        for lid in dict.fromkeys(lids):
            try:
                if fn(lid, ctx.client_text or "", 1):
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    async def _named_edition_swap(self, ctx: ToolContext, card_ids: list[str], text: str) -> list[str]:
        """Wave 12 (batch 3 item O): the edition the client named is a hard filter. A card of another edition of the
        same line («Орёл» for «Воронеж») is replaced by the line's priced offer of the named edition, priced by code
        for the same quantity. Nothing named, or the line has no such priced offer: the cards stay."""
        from app.agent.tools import client_edition  # noqa: PLC0415
        out = list(card_ids)
        for i, oid in enumerate(card_ids):
            o = self._offer(oid)
            lid = str(g(o, "line_id", default="") or "")
            if not lid:
                continue
            named = client_edition(ctx, lid)
            have = [p.strip().lower().replace("ё", "е") for p in str(g(o, "edition", default="") or "").split(",")]
            if not named or named.split(",")[0].strip().lower().replace("ё", "е") in have:
                continue
            pick = ctx.picks.get(oid) or {}
            slots = {"edition": named}
            for k in ("term_months", "license_kind", "org_type", "support_level", "purpose"):
                v = g(o, k)
                if v not in (None, "") and k != "edition":
                    slots[k] = v
            args = {"line_id": lid, "slots": slots, **({"quantity": int(pick["quantity"])} if pick.get("quantity")
                                                       else {})}
            from app.agent.tools import _offer as _tool_offer, _store_pick  # noqa: PLC0415
            q = int(pick["quantity"]) if pick.get("quantity") else None
            for sl in (slots, {"edition": named, "term_months": g(o, "term_months")}, {"edition": named}):
                sl = {k: v for k, v in sl.items() if v not in (None, "")}
                try:  # the catalog directly: the per-turn limit of failed model picks does not apply to code
                    pr = as_dict(await asyncio.to_thread(self.catalog.pick_offer, lid, quantity=q, **sl))
                except Exception as e:  # noqa: BLE001
                    log.info("edition swap pick failed: %s", e)
                    continue
                if g(pr, "status") == "exact" and g(pr, "offer") is not None:
                    view = _tool_offer(g(pr, "offer"), ctx)
                    _store_pick(ctx, pr, view)
                    new = view["offer_id"]
                    out[i] = str(new)
                    swaps = getattr(ctx, "edition_swaps", None) or []
                    swaps.append((str(g(o, "edition", default="") or ""), named))
                    ctx.edition_swaps = swaps
                    self._log({"dialog_id": ctx.dialog_id, "tool": "edition_swap", "from": oid, "to": new})
                    break
        return list(dict.fromkeys(out))

    async def _not_in_feed(self, ctx: ToolContext, masked: str, url: str | None, turn_no: int,
                           slots: dict) -> dict | None:
        """The page URL names an offer id that the feed does not hold, and the message names no other catalog
        product: the hand-off `not_in_feed` with the page title (page cache, read only) or the URL slug words."""
        if not env_on("FAST_PATHS") or self.mode == "assist" or not url:
            return None
        oid = pf.page_offer_id(url)
        if not oid or slots.get("not_in_feed_url") == url:
            return None
        if self.catalog.get_offer(oid) is not None:
            return None
        codes = article_codes(masked)
        if (codes and any(self.catalog_has_code(c) for c in codes)) or pf.STORE_URL_RE.search(masked):
            return None  # an article the feed holds (wave 11, rp-102882: the page's own model code is not one)
        if (policy.TENDER_RE.search(masked) or policy.DOCS_RE.search(masked) or policy.BIG_TERMS_RE.search(masked)
                or discount_ask(masked)):
            return None  # the owner's rules for a tender, documents or special terms come first (their own code)
        if pf.kb_topic(masked) and not pf.PRICE_ASK_RE.search(masked) and not BUY_INTENT_RE.search(masked):
            return None
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            cyr2lat = None
        pq = pf.product_query(masked, self.vendors(), cyr2lat)
        if pq:
            try:
                hits = await asyncio.to_thread(self.catalog.search_lines, pq, limit=3)
            except Exception:  # noqa: BLE001
                hits = []
            slug = {w[:5] for w in re.findall(r"[a-z0-9]{3,}", url.lower())}
            try:
                from app.catalog.search import cyr2lat as _c2l  # noqa: PLC0415
            except Exception:  # noqa: BLE001
                _c2l = lambda x: x  # noqa: E731
            words = [w for w in norm_tokens(pq) if len(w) >= 3 and not w.isdigit()]
            on_page = bool(words) and sum(_c2l(w)[:5] in slug for w in words) * 2 >= len(words)
            if not on_page and any(pf.title_matches(str(g(as_dict(h), "title", default="")), pq) for h in hits or []):
                return None  # the client names another product of the catalog: the model answers about it
        title = None
        task = getattr(self.pages, "tasks", {}).get(url) if self.pages is not None else None
        if task is not None:
            try:
                page = await asyncio.wait_for(asyncio.shield(task), timeout=float(os.getenv("PREFETCH_PAGE_WAIT_S", "0.8")))
                title = getattr(page, "title", None) if page is not None else None
            except Exception:  # noqa: BLE001  no title: the slug words
                title = None
        name = pf.safe_product_name(title, max_chars=80, max_words=12) if title else None
        ctx.slot_updates["not_in_feed_url"] = url
        fn_alts = getattr(self.catalog, "same_line_priced", None)
        if callable(fn_alts):
            # wave 12 (batch 2 item C, record 102638): first the versions and terms of the SAME line that the feed
            # has with prices, then the manager (the button)
            try:
                alts = await asyncio.to_thread(fn_alts, pq or title or pf.page_slug_name(url) or masked, 3)
            except Exception as e:  # noqa: BLE001
                log.info("same_line_priced failed: %s", e)
                alts = []
            ids = []
            for o in alts or []:
                oid2 = str(g(as_dict(o), "id", "offer_id"))
                ctx.seen.add_offer(oid2, g(as_dict(o), "display_name", "name"))
                ids.append(oid2)
            if ids:
                return {"text": prompts.NOT_IN_FEED_ALTS_TEXT, "cards": ids, "quick_replies": [], "sources": [],
                        "handoff": False, "confidence": "medium", "_operator_button": True}
        text = prompts.NOT_IN_FEED_NAMED_TEXT.format(name=name) if name else prompts.NOT_IN_FEED_TEXT
        return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": True, "confidence": "high",
                "_code": "not_in_feed", "_reason": f"нет в фиде: {title or pf.page_slug_name(url)} ({url})"}

    def _named_unpriced(self, pre: dict, plan: Any, masked: str) -> dict | None:
        """The prefetch's line search: its top line is the line the client named exactly, it has no priced offer,
        and the whole line scan (spec.named_offer) finds no priced fit. None otherwise."""
        if plan is None or not plan.product_query or ANALOG_RE.search(masked) or pf.kb_topic(masked):
            return None
        searches = [c for c in pre.get("calls") or [] if c[0] == "catalog_search"]
        if len(searches) != 1 or len(pre.get("calls") or []) != 1:
            return None
        lines = _json_or_empty(searches[0][2]).get("lines") or []
        if not lines:
            return None
        top = lines[0]
        if top.get("priced") or top.get("n_priced") or top.get("price_from") or top.get("is_addon"):
            return None
        hit = self.catalog.get_line(str(top.get("line_id"))) if hasattr(self.catalog, "get_line") else None
        if hit is None or as_dict(hit).get("n_priced"):
            return None
        fn = getattr(self.catalog, "exactly_named", None)
        if not (pf.title_matches(str(top.get("title") or ""), plan.product_query)
                or (callable(fn) and fn(plan.product_query, hit))):
            return None
        try:
            st = specmod.named_offer(self.catalog, plan.product_query, plan.quantity)
        except Exception:  # noqa: BLE001
            return None
        return top if st["state"] in ("no_price", "not_in_catalog") else None

    async def _priced_named(self, ctx: ToolContext, masked: str, qty: Any) -> dict | None:
        """The named product's state by code over its whole line (app/agent/spec.py named_offer); a priced fit is
        priced by the price_offer tool, so its card and numbers are in Seen. None when the message names no product."""
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            cyr2lat = None
        phrase = pf.product_query(masked, self.vendors(), cyr2lat)
        if not phrase:
            return None
        cs = pf.client_slots(masked)
        q = int(qty) if str(qty or "").isdigit() else pf.client_quantity(masked)
        rank = {"priced": 0, "priced_check": 1, "no_price": 2, "not_in_catalog": 3}
        res = None
        for ph in dict.fromkeys([phrase, masked]):  # the product clause, then the whole message (edition words)
            got = await asyncio.to_thread(specmod.named_offer, self.catalog, ph, q, private=self._is_private(ctx),
                                          term_months=cs.get("term_months"), license_kind=cs.get("license_kind"),
                                          org_type=cs.get("org_type"))
            if res is None or rank[got["state"]] < rank[res["state"]]:
                res = got
            if res["state"] == "priced":
                break
        if res.get("offer_id") and res["state"] in ("priced", "priced_check"):
            row = res.get("row") or {}
            args = {"offer_id": str(res["offer_id"])}
            if row.get("quantity"):
                args["quantity"] = int(row["quantity"])
            r = await run_tool("price_offer", args, ctx)
            if _json_or_empty(r.content).get("status") not in ("exact", None) and res["state"] == "priced":
                res["state"] = "priced_check"
        return res

    def _has_priced(self, ctx: ToolContext, pre: dict) -> bool:
        """The turn holds a priced exact pick or code cards (the code can answer by itself)."""
        return bool(ctx.turn_exact or ctx.list_cards or pre.get("cards"))

    def _partial_answer(self, ctx: ToolContext, dialog: dict) -> dict:
        if ctx.kp_url:  # the КП is built: its rows are the answer
            return {"text": prompts.PARTIAL_TEXT_KP, "cards": list(ctx.kp_offer_ids)[:8],
                    "quick_replies": [OPERATOR_BUTTON], "sources": [], "handoff": False, "_kp_only": True}
        new = [oid for oid, p in ctx.picks.items()
               if oid not in dialog["picks"] and not p.get("candidate")] + ctx.list_cards
        cards = list(dict.fromkeys(new))[:4]
        # the turn cap: what is known now and one question, or the operator offer; never «took longer» wording
        en = (ctx.slot_updates.get("lang") or ctx.dialog_slots.get("lang")) == "en"
        text = (prompts.PARTIAL_TEXT_CARDS_EN if en else prompts.PARTIAL_TEXT_CARDS) if cards else \
            (prompts.PARTIAL_TEXT_OPERATOR_EN if en else prompts.PARTIAL_TEXT_OPERATOR)
        return {"text": text, "cards": cards, "quick_replies": [OPERATOR_BUTTON], "sources": [], "handoff": False,
                "confidence": "low" if not cards else "medium", "_partial": True}

    @staticmethod
    def _salvage(cand: dict | None, errors: list[str]) -> dict | None:
        """The last checker failure holds only unknown names: drop the sentences and buttons with them.
        None when another error kind is present or nothing of substance stays."""
        if cand is None or not errors:
            return None
        names = []
        for e in errors:
            m = NAME_ERR_RE.search(e)
            if not m:
                return None
            names.append(m.group(1).lower())
        text = compose.drop_sentences(cand["text"], lambda x: any(n in x.lower() for n in names))
        if any(n in text.lower() for n in names):
            text = ""
        if len(re.findall(r"\w+", PH_RE.sub("", text))) < 3:
            return None
        qrs = [q for q in cand.get("quick_replies") or [] if not any(n in q.lower() for n in names)]
        return {**cand, "text": text, "quick_replies": qrs}

    # ------------------------------------------------------------------ guards

    def _is_private(self, ctx: ToolContext) -> bool:
        lf = str(ctx.slot_updates.get("legal_form") or ctx.dialog_slots.get("legal_form") or "").lower()
        return "физ" in lf or "частн" in lf or bool(PRIVATE_RE.search(ctx.client_text or ""))

    def _offer(self, oid: str) -> dict:
        return as_dict(self.catalog.get_offer(str(oid))) or {}

    @staticmethod
    def _unknown_product(masked: str, ctx: ToolContext) -> bool:
        brands = [t for t in re.findall(r"[A-Za-z][A-Za-z0-9+]{3,}", masked)
                  if t.lower() not in COMMON_LATIN and t.lower() not in EN_COMMON]
        return bool(brands) and not any(b.lower() in ctx.seen.vocab for b in brands)

    def _unknown_brand(self, masked: str, ctx: ToolContext) -> bool:
        """An unknown vendor, safely: a Latin brand word of 5+ letters of this message that no tool result holds and
        no catalog line title names, and no catalog vendor in any client message of the dialog («Select» after
        «Kaspersky … Select» is an edition, not a vendor)."""
        codes = {c.lower() for c in article_codes(masked)}
        if any(i.get("status") not in ("not_found", None) for i in ctx.list_items):
            return False  # the client's article or link was found: the vendor is in the catalog
        # a word the catalog reported as an absent edition («softorbits» of a video line) is still the client's word
        absent = {str(x).split("=", 1)[1].lower() for x in getattr(ctx, "absent", []) or [] if "=" in str(x)}
        brands = [t for t in re.findall(r"[A-Za-z][A-Za-z0-9+]{4,}", masked)
                  if t.lower() not in COMMON_LATIN and t.lower() not in EN_COMMON
                  and (t.lower() not in ctx.seen.vocab or t.lower() in absent)
                  and t.lower() not in GENERIC_WORDS and t.lower() not in GENERIC_LATIN
                  and t.lower() not in self.VENDOR_GENERIC and not any(t.lower() in c for c in codes)]
        fn = getattr(self.catalog, "vendor_known", None)
        if not brands or not callable(fn):
            return False
        try:
            hit = fn(" ".join(self._client_msgs(ctx.dialog_id) + [masked]))
            if hit is not None and not self._generic_vendor_hit(as_dict(hit)):
                return False  # a real vendor word; a generic product word («video» → ВидеоСофт) is no vendor (wave 9)
            try:
                from app.catalog.search import cyr2lat  # noqa: PLC0415
            except Exception:  # noqa: BLE001
                cyr2lat = None
            for b in brands[:2]:
                hits = [as_dict(h) for h in (self.catalog.search_lines(b, limit=3) or [])]
                for h in hits:
                    t = f"{g(h, 'title', default='')} {g(h, 'vendor', default='')}".lower()
                    # «Movavi» = «Мовавика» of the catalog (transliterated title, wave 9)
                    if b.lower() in t or (cyr2lat and b.lower()[:5] in cyr2lat(t)):
                        return False
        except Exception:  # noqa: BLE001
            return False
        return True

    @staticmethod
    def _brand_said_absent(text: str, masked: str, ctx: ToolContext) -> bool:
        """A sentence names the client's unknown brand together with a plain «нет» («Cursor на сайте нет»)."""
        brands = [t.lower() for t in re.findall(r"[A-Za-z][A-Za-z0-9+]{3,}", masked)
                  if t.lower() not in COMMON_LATIN and t.lower() not in EN_COMMON and t.lower() not in ctx.seen.vocab]
        return any(STRONG_NEG_RE.search(m.group(0)) and any(b in m.group(0).lower() for b in brands)
                   for m in SENT_RE.finditer(PH_RE.sub("", text)))

    def _band_only(self, card_ids: list[str]) -> bool:
        """True when 2+ cards are offers of one line with the same slots and different quantity bands."""
        if len(card_ids) < 2:
            return False
        offers = [self._offer(c) for c in card_ids]
        keys = {(g(o, "line_id"), g(o, "license_kind"), g(o, "term_months"), g(o, "org_type"), g(o, "edition"))
                for o in offers}
        bands = {(g(o, "band_from", "qty_min"), g(o, "band_to", "qty_max")) for o in offers}
        return len(keys) == 1 and len(bands) == len(offers)

    def _vendor(self, oid: str) -> str | None:
        d = self._offer(oid)
        v = g(d, "vendor")
        if v is None and g(d, "line_id") and callable(getattr(self.catalog, "get_line", None)):
            try:
                v = g(as_dict(self.catalog.get_line(str(d["line_id"]))) or {}, "vendor")
            except Exception:  # optional method
                v = None
        return str(v) if v else None

    def _family(self, oid: str) -> str:
        d = self._offer(oid)
        return str(g(d, "family_id", "line_id", default=""))

    def _need_mode(self, ctx: ToolContext, dialog: dict, cards: list[str] | None = None) -> bool:
        if ctx.variant_ids:
            return True
        if not (ctx.slot_updates.get("need") or ctx.dialog_slots.get("need")):
            return False
        first = next((m for m in self.store.messages(dialog["id"]) if m["role"] == "user"), None)
        first_text = (first or {}).get("masked") or ctx.client_text
        if re.search(r"https?://|\*|\b(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9-]{6,}\b", first_text):
            return False  # an article, a wildcard or a shop link: the client knows the product
        first_vocab = set(norm_tokens(first_text))
        # «крипто про», «руто кен»: the client's words with no spaces and hyphens hold the brand
        first_sq = re.sub(r"[\s\-]+", "", first_text.lower().replace("ё", "е"))
        for oid in list(ctx.picks) + list(cards or []):
            d = self._offer(oid)
            words = [w for w in norm_tokens(f"{g(d, 'display_name', 'name', default='')} {g(d, 'vendor', default='')}")
                     if len(w) >= 4 and re.match(r"[a-z]", w)]
            if any(w in first_vocab for w in words):
                return False
            brands = [w for w in norm_tokens(f"{g(d, 'display_name', 'name', default='')} {self._vendor(oid) or ''}")
                      if len(w) >= 6 and w not in GENERIC_WORDS]
            if any(w[:6] in first_sq for w in brands):
                return False
        return True

    def _guards(self, ans: dict, ctx: ToolContext, dialog: dict, masked: str) -> tuple[list[str], dict, bool]:
        """Code rules on a checked answer. Returns (errors, the server fix, now).

        now = True when every failed rule has a safe server fix (a hand-off flag, a dropped promise, the
        second variant card): the loop applies the fix at once and makes no second model call."""
        errors: list[str] = []
        fix: dict = {}
        now_ok: list[str] = []  # errors whose fix needs no model
        self._second_product_scan(masked, ctx)  # wave 16: the feed holds the client's other product words?
        slots = dialog["slots"]
        text = ans["text"]
        cards = ans["cards"]
        handoff = ans["handoff"] or ctx.handoff is not None
        # 1. at most 3 questions before the first proposal
        if (not slots.get("proposed") and int(slots.get("questions_asked", 0)) >= MAX_QUESTIONS
                and is_question(ans) and not handoff and not ctx.list_cards):
            errors.append("лимит 3 уточняющих вопроса исчерпан: не задавай новый вопрос, предложи варианты "
                          "карточками с допущениями (назови допущения в тексте) или передай менеджеру")
        # 2. the first proposal for a need: one question first, then two distinct priced variants in one answer
        if (cards and not slots.get("proposed") and not ctx.variant_pair and not ctx.list_items
                and int(slots.get("questions_asked", 0)) > 0 and self._need_mode(ctx, dialog, cards)):
            # wave 17 (item 0): the model showed cards for a need with no need_variants call (catalog_search +
            # price_offer gave SPAMfighter + Dr.Web Антивирус): the code ranks the pair itself, with the same call
            merged = {**slots, **{k: v for k, v in ctx.slot_updates.items() if v not in (None, "")}}
            cats = merged.get("need_categories") or merged.get("need_hint_categories")
            # only when the model's cards answer the same need (their categories are the need's): «офис для дома»
            # with Office cards and an antivirus need hint keeps the model's cards (r-101436)
            if cats and all(str(g(self._offer(c), "category_id", default="")) in {str(x) for x in cats}
                            for c in cards):
                from app.agent.tools import _need_variants  # noqa: PLC0415
                try:
                    _need_variants({"category_ids": list(cats), **({"quantity": int(merged["quantity"])}
                                                                    if merged.get("quantity") else {})}, ctx)
                except Exception as e:  # noqa: BLE001  the model's cards stay
                    log.warning("guard need_variants failed: %s", e)
        if cards and not slots.get("proposed") and self._need_mode(ctx, dialog, cards):
            if int(slots.get("questions_asked", 0)) == 0 and not ctx.list_items:
                errors.append("клиент не знает продукт: перед первым предложением задай ОДИН уточняющий вопрос "
                              "(инфраструктура: почтовый сервер, ОС, облако или своё), без карточек")
            elif len(ctx.variant_pair) == 2 and list(cards[:2]) != list(ctx.variant_pair):
                # wave 17 (item 0): the code ranked two variants (need_variants): the cards are those two in that
                # order; the model may not drop or swap them. The text is composed by code when the cards change.
                errors.append("первое предложение: две карточки need_variants в порядке каталога")
                now_ok.append(errors[-1])
                fix["cards"] = list(ctx.variant_pair)
                fix["text"] = self._pair_text(ctx, list(ctx.variant_pair))
                fix["_pair_fixed"] = True
                cards = list(ctx.variant_pair)
            elif len(cards) < 2:
                errors.append("клиент не знает продукт: первое предложение = 2 варианта (две карточки) с "
                              "причиной на каждый; вызови need_variants")
                other = [v for v in ctx.variant_ids if v not in cards]
                if other:  # need_variants of this turn holds the second variant: show its card
                    fix["cards"] = list(cards) + other[:1]
                    now_ok.append(errors[-1])
            else:
                a, b = self._offer(cards[0]), self._offer(cards[1])
                if (g(a, "vendor") == g(b, "vendor") and str(g(a, "price")) == str(g(b, "price"))):
                    errors.append("два варианта одного вендора по одной цене: нужен другой вендор или уровень "
                                  "(need_variants)")
        # 3. the analog question needs a source
        if ANALOG_RE.search(masked) and not ans["sources"] and not is_question(ans):
            errors.append("вопрос об аналоге или российском ПО: ответь по find_analogs и укажи source_id "
                          "(ru:... или offer:...) в sources; если предложенный продукт сам российский, скажи это "
                          "первым")
        # 4. a value the client asked for that the catalog does not have: say it in this answer
        if ctx.absent and not STRONG_NEG_RE.search(PH_RE.sub("", text)):
            vals = ", ".join(sorted(set(a.split("=", 1)[-1] for a in ctx.absent)))
            errors.append(f"инструмент сообщил, что «{vals}» в каталоге нет: скажи это прямо (словом «нет») и "
                          f"назови реальные варианты из nearest")
        # 4b. a contradiction: offer what the same product family has, not another product without asking
        if cards and ctx.absent_families:
            # a same-vendor line that holds the asked value exactly (the client named only the vendor) is allowed
            # and so is a line of an offer that the client's own article matched (one article in two lines)
            other = [c for c in cards if self._family(c) not in ctx.absent_families
                     and str(g(self._offer(c), "line_id", default="")) not in ctx.list_lines
                     and not (self._vendor(c) in ctx.absent_vendors
                              and str(g(self._offer(c), "line_id", default="")) in ctx.exact_lines)]
            if other:
                errors.append(f"клиент просил значение, которого у продукта нет: предложи то, что есть у ЭТОГО же "
                              f"продукта; другой продукт ({', '.join(other)}) — только вопросом, без карточки")
                fix["cards"] = [c for c in cards if c not in other]
                fix["_cards_cut"] = True
        # 4c. the client's own product or edition word is said to be absent, and a card of something else is shown
        #     in the first proposal: offer the substitute by a question first (c-unknown-edition)
        if cards and not slots.get("proposed") and not ctx.absent_families and not ctx.list_items:
            client_only = {t for t in norm_tokens(masked) if t.isalpha() and len(t) >= 4} - ctx.seen.vocab
            client_only = {t for t in client_only if t[:5] not in ctx.seen.vocab}
            for m in SENT_RE.finditer(PH_RE.sub("", text)):
                sent = m.group(0)
                if STRONG_NEG_RE.search(sent) and client_only & set(norm_tokens(sent)):
                    errors.append("клиент назвал то, чего в каталоге нет: другой продукт или редакцию предложи "
                                  "вопросом, без карточки (назови реальные варианты словами)")
                    fix["cards"] = []
                    fix["_cards_cut"] = True
                    if "?" in PH_RE.sub("", strip_priced_sentences(text)):
                        now_ok.append(errors[-1])  # the text already asks: drop the cards and priced sentences
                        fix["text"] = strip_priced_sentences(text)
                    break
        # 5. no claim of absence that the tools did not make
        if (ABSENCE_RE.search(text) and not ctx.absent and not ctx.newer_found
                and not ({"no_match", "quantity_out_of_band"} & set(ctx.statuses))
                and not any(i["status"] == "not_found" for i in ctx.list_items)):
            client_only = set(norm_tokens(masked)) - ctx.seen.vocab
            sent_tokens = set(norm_tokens(text))
            if not (client_only & sent_tokens - {"нет", "не"}):
                errors.append("не утверждай, что срока, редакции или лицензии нет: инструменты этого не сообщали; "
                              "проверь pick_offer с этими slots")
        # 6. a promise of a manager needs the hand-off; special terms go to a manager
        if not handoff and not ctx.kp_url and PROMISE_RE.search(text):
            errors.append("текст обещает менеджера: поставь handoff=true (вызови handoff со сводкой) или убери "
                          "обещание")
            now_ok.append(errors[-1])
            cut = drop_promises(text)
            if cards or (cut != text and "?" in cut):
                # a loose «менеджер уточнит» next to an offer or a question: the dialog goes on, the promise goes
                fix["text"] = cut
            else:
                fix["handoff"] = True
        special = next(((code, m) for code, rx in SPECIAL_RULES for m in [rx.search(masked)] if m), None)
        ask = discount_ask(masked)
        if ask and ask["big"] and not special:
            special = ("special_terms", policy.BIG_TERMS_RE.search(masked) or policy.PERCENT_RE.search(masked)
                       or policy.DISCOUNT_RE.search(masked))
        if not handoff and special:
            # the shop owner's hard cases: tender, extra documents, a discount above 5 % or a volume price
            errors.append("особые условия (тендер, документы, скидка больше 5 %, цена за объём) решает менеджер: "
                          "вызови handoff со сводкой")
            now_ok.append(errors[-1])
            fix["handoff"] = True
            code, m = special
            word = re.search(r"[\wё-]*" + re.escape(m.group(0)) + r"[\wё-]*", masked, re.IGNORECASE) if m else None
            fix["_reason"] = f"особые условия: {(word or m).group(0).lower()}" if m else "особые условия"
            fix["_code"] = code
        # 6b. a quantity above the largest band: the manager gives the price of such a volume
        if ctx.over_band and not handoff:
            errors.append(f"количество {ctx.over_band['quantity']} больше самого большого диапазона (до "
                          f"{ctx.over_band['max']}): вызови handoff со сводкой, скажи это клиенту, не предлагай "
                          f"меньший диапазон")
            fix["handoff"] = True
            fix["cards"] = []
            fix["_cards_cut"] = True
            fix["_reason"] = f"количество {ctx.over_band['quantity']} больше диапазонов каталога"
            fix["_code"] = "special_terms"
            if not re.search(r"\{\{\s*(?:price|total)\s*:", text):
                now_ok.append(errors[-1])  # hand-off flag, no cards, the owner's wording: a complete server fix
        # 7. a private person and a legal-only position
        if cards and self._is_private(ctx):
            legal = [c for c in cards if str(g(self._offer(c), "buyer", default="")) == "legal"]
            if legal:
                errors.append(f"клиент частное лицо, а позиции {', '.join(legal)} продаются только юрлицам: скажи "
                              f"это одной фразой и предложи подходящую альтернативу (catalog_search, find_analogs) "
                              f"или передай менеджеру")
                fix["handoff"] = True
                fix["_code"] = "not_in_catalog"
                fix["_reason"] = "позиции только для юрлиц, клиент частное лицо"
                fix["_legal_only"] = True
        # 8. a card priced for a quantity the client never named, before the question limit: ask instead
        made_up = sorted(q for q in ctx.qty_args | ({int(ctx.slot_updates["quantity"])}
                                                   if ctx.slot_updates.get("quantity") else set())
                         if q > 1 and str(q) not in self._client_numbers(ctx, dialog))
        priced_text = bool(re.search(r"\{\{\s*(?:price|total)\s*:", text))
        if (made_up and (cards or priced_text) and not ctx.dialog_slots.get("quantity")
                and not slots.get("proposed") and not ctx.kp_url
                and int(slots.get("questions_asked", 0)) < MAX_QUESTIONS):
            errors.append(f"количество {made_up[0]} клиент не называл: не показывай цену или карточку «для примера», "
                          f"спроси количество одним вопросом (можно назвать реальные пакеты или диапазоны)")
            fix["cards"] = []
            fix["_cards_cut"] = True
            fix["text"] = strip_priced_sentences(fix.get("text", text))
        # 10. a fact the client already gave is not asked again («на год» → no «нужен другой срок?»), and no data
        #     the agent cannot use (an order number, an e-mail): the question sentence goes (server fix)
        cur = fix.get("text", text)
        value_absent = bool(ctx.absent or {"no_match", "quantity_out_of_band"} & set(ctx.statuses)
                            or STRONG_NEG_RE.search(PH_RE.sub("", text)))
        known_term = not value_absent and bool(pf.client_slots(masked).get("term_months") is not None
                                               or slots.get("term_months") not in (None, "")
                                               or ctx.slot_updates.get("term_months"))
        known_qty = not value_absent and bool(pf.client_quantity(masked) or slots.get("quantity"))

        def reask(sent: str) -> bool:
            if "?" not in sent:
                return False
            if ORDER_Q_RE.search(sent):
                return True
            if known_term and TERM_Q_RE.search(sent) and not QTY_Q_RE.search(sent):
                return True
            return known_qty and QTY_Q_RE.search(sent) is not None and not TERM_Q_RE.search(sent) \
                and not re.search(r"\{\{", sent) and bool(re.search(r"сколько\s+(?:вам\s+)?(?:нужно\s+)?(?:лицензий|"
                                                                 r"пользовател|узл|компьютер|устройств|мест)", sent, re.I))
        cut = compose.drop_sentences(cur, reask, keep_if_empty=False)
        if cut != compose.clean(cur) and (len(re.findall(r"\w+", PH_RE.sub("", cut))) >= 3 or "?" in cut):
            errors.append("не спрашивай то, что клиент уже сказал (срок, количество), и данные, которые агент не может "
                          "использовать (номер заказа, e-mail)")
            now_ok.append(errors[-1])
            fix["text"] = cut
        # 11. a message with several questions: every part gets an answer or «это уточнит менеджер» (loose keywords)
        subqs = policy.sub_questions(masked)
        if subqs and not handoff and (ctx.slot_updates.get("lang") or ctx.dialog_slots.get("lang")) != "en":
            names = [str(g(self._offer(c), "display_name", "name", default="")) for c in (fix.get("cards") or cards)]
            missed = [m for m in policy.uncovered(subqs, PH_RE.sub(" ", fix.get("text", text)), names) if real_subq(m)]
            if missed:
                errors.append("клиент задал несколько вопросов; без ответа: " + "; ".join(f"«{m}»" for m in missed))
                now_ok.append(errors[-1])
                # wave 11: only a real question (real_subq) gets the line, quoted whole with its «?», never a fragment
                qs = [re.sub(r"^[а-яёa-z]\s+", "", m.strip(" ,.?!").strip(), flags=re.I) for m in missed[:2]]
                lines = [(prompts.SUBQ_MANAGER_TEXT.format(q=qs[0]) if len(qs) == 1
                          else prompts.SUBQ_MANAGER_TWO_TEXT.format(a=qs[0], b=qs[1]))]
                fix["text"] = compose.compose(fix.get("text", text), lines, add_sep=" ")
                fix["_operator_button"] = True
        # 9. the client writes English: the text is English
        if (ctx.slot_updates.get("lang") or ctx.dialog_slots.get("lang")) == "en":
            body = PH_RE.sub("", text)
            if len(re.findall(r"[А-Яа-яЁё]", body)) > len(re.findall(r"[A-Za-z]", body)):
                errors.append("клиент пишет по-английски: напиши text и quick_replies по-английски "
                              "(названия продуктов можно оставить как в каталоге)")
        return errors, fix, bool(errors) and set(errors) <= set(now_ok)

    def _client_numbers(self, ctx: ToolContext, dialog: dict) -> set[str]:
        texts = [m.get("masked") or m.get("content") or "" for m in self.store.messages(dialog["id"])
                 if m["role"] == "user"] + [ctx.client_text or ""]
        from app.agent.tools import client_number_set  # noqa: PLC0415
        return client_number_set(texts)  # wave 12: «22 ПК + 2 сервера» → 24 is the client's number too

    # ------------------------------------------------------------------ server fixes and the answer

    def _auto_price(self, ctx: ToolContext, cards: list[str], qty: Any) -> None:
        """Every card gets a priced pick of this dialog when the quantity is known."""
        try:
            q = int(qty) if qty not in (None, "") else None
        except (TypeError, ValueError):
            q = None
        if not q:
            return
        for oid in cards:
            if oid in ctx.picks:
                continue
            pr = price_offer(self.catalog, oid, q)
            if g(pr, "status") == "exact" and g(pr, "total") is not None:
                d = as_dict(g(pr, "offer")) or self._offer(oid)
                ctx.picks[oid] = {"quantity": g(pr, "quantity"), "unit_price": str(g(pr, "unit_price")),
                                  "total": str(Decimal(str(g(pr, "total"))).quantize(Decimal("0.01"))),
                                  "covers": g(pr, "covers"), "unit": g(d, "price_unit"),
                                  "explain": g(pr, "explain"), "name": g(d, "display_name", "name")}

    THIRD_RE = re.compile(r"^\W*клиент(?:у|а|ом|ы)?\b|\bклиент(?:у|ом)?\s+(?:нужн\w*|хочет|просит|спрашива\w*|"
                          r"интересу\w*|требу\w*)|^\W*(?:сводка|итог|резюме)\s*:", re.IGNORECASE)

    def _no_third_person(self, text: str, cards: list[dict]) -> str:
        """An internal summary about «клиент» in the third person never reaches the client (wave 8, item 7a)."""
        if not self.THIRD_RE.search(text or "") and not any(self.THIRD_RE.search(x.text) for x in compose.split(text)):
            return text
        out = compose.drop_sentences(text, lambda x: bool(self.THIRD_RE.search(x)), keep_if_empty=False)
        if out.strip():
            return out
        if cards:
            return prompts.CARDS_FOUND_TEXT.format(names=", ".join(f"«{c['name']}»" for c in cards[:2]))
        return prompts.PARTIAL_TEXT

    @staticmethod
    def _end_with_question(text: str, ctx: ToolContext, quick: list[str]) -> str:
        """Move the last question to the end, or add the question that the value buttons answer."""
        sents = compose.split(text)
        qs = [x for x in sents if x.text.rstrip().endswith("?")]
        if qs:
            rest = [x for x in sents if x is not qs[-1]]
            return compose.compose(compose.join(rest), [qs[-1].text])
        slot = (ctx.split or {}).get("slot")
        vals = [q for q in quick if q not in (OPERATOR_BUTTON, OPERATOR_BUTTON_EN)]
        qn = prompts.SLOT_QUESTIONS.get(str(slot)) if slot else None
        if not qn:
            qn = prompts.SLOT_QUESTIONS["quantity"] if vals and all(re.search(r"\d", v) for v in vals) else \
                prompts.SLOT_QUESTIONS["variant"]
        return compose.compose(text, [qn])

    def _card_why(self, ctx: ToolContext, card: dict, cards: list[dict]) -> str:
        """Why this card fits, from the fit facts only (no model text): the needs it covers, the pack (exact, with
        reserve) or the band, the Russian vendor, the cheaper of two variants, the client's platform."""
        oid = card["offer_id"]
        o = self._offer(oid)
        pick = ctx.picks.get(oid) or {}
        parts: list[str] = []
        cov = ctx.cover_needs.get(oid) if hasattr(ctx, "cover_needs") else None
        if cov:
            parts.append("закрывает " + ", ".join({"почта": "почту"}.get(w, w) for w in cov))
        b = next((x for x in ctx.bundles if oid in x["ids"]), None)
        if b:
            parts.append("вместе со второй позицией закрывает " + (", ".join(b.get("covers") or []) or "задачу"))
        coverage = pick.get("coverage")
        # wave 12 (R04b item 2): «пакет ровно на N» only for a real pack that covers exactly the client's number
        pack = why.pack_phrase(as_dict(o) if o is not None else {}, pick)
        if pack:
            parts.append(pack)
        elif coverage == "band" and (g(o, "band_from") or g(o, "band_to")):
            lo, hi = g(o, "band_from"), g(o, "band_to")
            parts.append(f"цена за 1 шт. в диапазоне {lo or 1}-{hi}" if hi else f"цена за 1 шт. от {lo}")
        if card.get("is_russian"):
            parts.append("российский вендор")
        cheaper = why.cheaper_phrase(oid, cards)  # strictly lower total only, the difference by code
        if cheaper:
            parts.append(cheaper)
        try:
            from app.agent.tools import client_platforms  # noqa: PLC0415
            plats = client_platforms(self._client_msgs(ctx.dialog_id) + [ctx.client_text])
        except Exception:  # noqa: BLE001
            plats = []
        have = [str(p) for p in (g(o, "platforms", default=[]) or [])]
        both = [p for p in have if any(p.lower().startswith(x[:4]) for x in plats)]
        if both:
            parts.append("работает на " + ", ".join(both[:2]))
        if ctx.mismatch.get(oid):
            parts.append("не совпадает: " + "; ".join(ctx.mismatch[oid]))
        budget = getattr(ctx, "need_budget", None)  # wave 28: set only by the first-proposal rule of a need dialog
        if budget:
            try:
                total = card.get("total_after_coupon") or card.get("total")
                if total not in (None, "") and Decimal(str(total)) > Decimal(str(budget)):
                    parts.append(f"выше бюджета {_money(budget)}")
            except Exception:  # noqa: BLE001  no number: no line
                pass
        line = ", ".join(parts)
        return (line[:1].upper() + line[1:])[:200] if line else ""

    def _fit_lines(self, ctx: ToolContext, cards: list[dict], text: str, handoff: bool) -> tuple[str, list[str]]:
        """Code lines about how the shown cards fit the request (wave 8, items 2 and 3): the absent edition first,
        each card's mismatch in plain words, a bundle as one variant with the summed total, the only product that
        covers every need, a seat range priced at its upper bound. Returns (text, lines to add)."""
        adds: list[str] = []
        e = ctx.edition_absent
        if e and (str(ctx.slot_updates.get("lang") or ctx.dialog_slots.get("lang") or "ru") == "en"
                  or self._edition_cognate(e)):
            e = None  # an English client, or «Business» of «для бизнеса»: not an absent edition
        if e and not re.search(re.escape(e["word"]) + r"[^.?!]{0,60}\bнет\b|\bнет\b[^.?!]{0,40}" + re.escape(e["word"]),
                               text, re.IGNORECASE):
            text = compose.compose(prompts.EDITION_ABSENT_TEXT.format(word=e["word"], closest=e["closest"]), [text])
        if not cards or handoff:
            return text, adds
        ids = [c["offer_id"] for c in cards]
        names = {c["offer_id"]: str(c.get("name") or c["offer_id"]) for c in cards}
        low = text.lower()
        for oid in ids:
            mm = ctx.mismatch.get(oid)
            if mm and not any(m.split(":")[0].lower() in low and "не совпад" in low for m in mm):
                adds.append(prompts.MISMATCH_TEXT.format(name=names[oid], what="; ".join(mm)))
        for b in ctx.bundles:
            if all(x in ids for x in b["ids"]) and b.get("total"):
                covers = ", ".join(b.get("covers") or []) or "задачу"
                adds.append(prompts.BUNDLE_TEXT.format(a=names[b["ids"][0]], b=names[b["ids"][1]], covers=covers,
                                                       total=_money(b["total"])))
        if ctx.only_one and ctx.only_one in ids:
            adds.append(prompts.ONLY_ONE_TEXT.format(name=names[ctx.only_one]))
        if ctx.range_note and ctx.range_note.split(":")[0].lower() not in low:
            adds.append(ctx.range_note)
        return text, adds

    COGNATES = {"business": "бизнес", "standard": "стандарт", "professional": "профессион", "enterprise": "корпорат",
                "home": "домашн", "advanced": "расширен", "total": "тотал", "start": "старт", "premium": "премиум"}

    def _edition_cognate(self, e: dict) -> bool:
        stem = self.COGNATES.get(str(e.get("word") or "").lower())
        return bool(stem) and stem in str(e.get("closest") or "").lower()

    def _unit_fix(self, ctx: ToolContext, card_ids: list[str]) -> list[str]:
        """Re-price by code every card whose quantity counts another unit than the offer's licence unit (wave 8,
        item 1): «1 администратор, до 60 компьютеров» → AnyDesk per administrator × 1, never × 60. Returns the lines
        for the client (what the licence counts, and the one question when the count of that unit is not known)."""
        lines: list[str] = []
        for oid in card_ids:
            o = self._offer(oid)
            pick = ctx.picks.get(oid) or {}
            if not pick.get("total") and g(o, "price") not in (None, "", 0, "0"):
                # no pick yet: the client's own count of THIS licence unit («1 администратор») prices the card
                cu = client_units(self._client_msgs(ctx.dialog_id) + [ctx.client_text])
                n = next((n for n, _, k in cu if same_unit(k, str(g(o, "unit_kind", default="") or ""))), None)
                if n is None and cu and unit_quantity(ctx, o, cu[0][0]) == (1, True):
                    # wave 18 (j14-101417): «usergate ngfw 16 ядер» and the model priced nothing: the client's count
                    # of cores is never this unit's quantity (wave 14), the card is the price of ONE
                    n = 1
                if n and g(o, "price_unit") != "per_pack":
                    pr = price_offer(self.catalog, oid, n)
                    if g(pr, "status") == "exact" and g(pr, "total") is not None:
                        ctx.picks[oid] = {"quantity": g(pr, "quantity"), "covers": g(pr, "covers"),
                                          "unit_price": str(g(pr, "unit_price")), "name": g(o, "display_name", "name"),
                                          "total": str(Decimal(str(g(pr, "total"))).quantize(Decimal("0.01"))),
                                          "unit": g(o, "price_unit"), "unit_kind": g(o, "unit_kind")}
                        pick = ctx.picks[oid]
            q = pick.get("covers") or pick.get("quantity")
            uq, ask = unit_quantity(ctx, o, q)
            if g(o, "price_unit") == "per_pack" and not ask:
                uq = q  # a pack of the same unit covers the client's count already (25 users → the pack of 30)
            if uq is not None and str(uq) != str(q) and pick.get("total") not in (None, ""):
                pr = price_offer(self.catalog, oid, uq)
                if g(pr, "status") == "exact" and g(pr, "total") is not None:
                    ctx.picks[oid] = {**pick, "quantity": g(pr, "quantity"), "covers": g(pr, "covers"),
                                      "unit_price": str(g(pr, "unit_price")),
                                      "total": str(Decimal(str(g(pr, "total"))).quantize(Decimal("0.01")))}
                    from app.agent.tools import client_counts, covers_servers  # noqa: PLC0415
                    cc = client_counts(self._client_msgs(ctx.dialog_id) + [ctx.client_text])
                    if cc.get("workstation") and cc.get("server") and covers_servers(o) and \
                            uq == cc["workstation"] + cc["server"]:
                        # wave 12 (R04b item 3): say which count the card uses and why
                        lines.append(prompts.UNIT_SUM_LINE_TEXT.format(ws=cc["workstation"], srv=cc["server"], n=uq))
                    else:
                        lines.append((prompts.UNIT_LINE_TEXT if unit_said(o) and str(g(o, "unit_kind", default="")
                                                                                   or "") not in ("", "unknown")
                                      else prompts.UNIT_UNKNOWN_LINE_TEXT).format(
                            name=g(o, "display_name", "name", default=oid),
                            label=g(o, "unit_label", default="единицу"), n=uq))
            if ctx.unit_ask and ctx.unit_ask.get("offer_id") == oid and not lines:
                lines.append((prompts.UNIT_UNKNOWN_LINE_TEXT if str(g(o, "unit_kind", default="")) in ("", "unknown")
                              or not unit_said(o) else prompts.UNIT_LINE_TEXT).format(name=g(o, "display_name", "name", default=oid),
                                                           label=g(o, "unit_label", default="единицу"),
                                                           n=(ctx.picks.get(oid) or {}).get("quantity") or 1))
            if ask or (ctx.unit_ask and ctx.unit_ask.get("offer_id") == oid):
                qn = ctx.unit_ask.get("question") if ctx.unit_ask and ctx.unit_ask.get("offer_id") == oid else None
                if not qn:
                    try:
                        from app.catalog.units import UNIT_QUESTION  # noqa: PLC0415
                        qn = UNIT_QUESTION.get(str(g(o, "unit_kind"))) or prompts.EDITION_QTY_Q.get(
                            str(g(o, "unit_kind"))) or UNIT_QUESTION["unknown"]
                    except Exception:  # noqa: BLE001
                        qn = prompts.SLOT_QUESTIONS["unit_count"]
                if qn not in lines:
                    lines.append(qn)
        return lines

    def _render_placeholders(self, text: str, picks: dict) -> str:
        def sub(m: re.Match) -> str:
            kind, oid = m.group(1), m.group(2)
            p = picks.get(oid) or {}
            d = self._offer(oid)
            if kind == "name":
                return str(g(d, "display_name", "name", default=oid))
            if kind == "price":
                price = g(d, "price")
                return _money(price) if price not in (None, "", 0, "0") else "цена по запросу"
            if kind == "total":
                return _money(p["total"]) if p.get("total") else "цена по запросу"
            if kind == "qty":
                return str(p.get("quantity") or "")
            if kind == "covers":
                return str(p.get("covers") or p.get("quantity") or "")
            return m.group(0)
        return PH_RE.sub(sub, text)

    # ------------------------------------------------------------------ operator, hand-off, first answer

    def _dialog_key(self, dialog_id: str) -> str | None:
        """The per-dialog secret of the public dialog view (memory.DialogStore.dialog_key)."""
        fn = getattr(self.store, "dialog_key", None)
        try:
            return fn(dialog_id) if callable(fn) else None
        except Exception:  # noqa: BLE001  the key is a convenience of the widget; the turn goes on
            return None

    async def _outside_cards(self, ctx: ToolContext, masked: str, qty: Any) -> tuple[list[str], str] | None:
        """HOOK for catalog.outside_class(text) (module A, wave 7): a known product that the shop does not sell →
        (up to 2 offer ids of priced lines of the same class, the honest text). None when the catalog has no such
        function yet, the product is unknown to it, or no line prices by code."""
        fn = getattr(self.catalog, "outside_class", None)
        if not callable(fn):
            return None
        try:
            m = re.search(r"\d+", str(qty or ""))
            qty = int(m.group(0)) if m else None
            kw = {"quantity": qty} if qty and _accepts(fn, "quantity") else {}
            res = await asyncio.to_thread(fn, masked, **kw)
        except Exception as e:  # noqa: BLE001  optional
            log.info("outside_class failed: %s", e)
            return None
        if res is None:
            return None
        product = str(g(as_dict(res), "product", default="") or "").strip()
        note = str(g(as_dict(res), "note", default="") or "не аналог, а продукты того же класса")
        ids: list[str] = []
        for ln in (g(as_dict(res), "lines", default=[]) or [])[:4]:
            lid = g(as_dict(ln), "line_id")
            if not lid or len(ids) >= 2:
                continue
            ofq = g(as_dict(ln), "offer_for_quantity")
            if ofq:  # the catalog's own default pick of the line for the quantity
                r = await run_tool("price_offer", {"offer_id": str(ofq), **({"quantity": int(qty)} if qty else {})},
                                   ctx)
                d = _json_or_empty(r.content)
                if d.get("status") == "exact" and (d.get("offer") or {}).get("offer_id"):
                    ids.append(str(d["offer"]["offer_id"]))
                    continue
            args = {"line_id": str(lid), **({"quantity": int(qty)} if qty else {}),
                    "slots": {"license_kind": "new"}}
            r = await run_tool("pick_offer", args, ctx)
            d = _json_or_empty(r.content)
            oid = (d.get("offer") or {}).get("offer_id")
            if d.get("status") != "exact" or not oid:
                r = await run_tool("pick_offer", {k: v for k, v in args.items() if k != "slots"}, ctx)
                d = _json_or_empty(r.content)
                oid = (d.get("offer") or {}).get("offer_id")
            if d.get("status") == "exact" and oid:
                ids.append(str(oid))
        if not ids or not product:
            return None
        cls = str(g(as_dict(res), "class_title", default="") or "")
        return ids, prompts.OUTSIDE_CLASS_TEXT.format(product=product, note=note, cls=f" ({cls})" if cls else "")

    async def _named_no_price(self, masked: str, card_ids: list[str]) -> str | None:
        """The title of the line the client named EXACTLY when it has no price and no card is of its vendor."""
        fn = getattr(self.catalog, "product_state", None)
        if not callable(fn):
            return None
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            cyr2lat = None
        phrase = pf.product_query(masked, self.vendors(), cyr2lat)
        cands = list(dict.fromkeys([p for p in [phrase] if p] + [
            w for w in re.findall(r"[A-Za-z][A-Za-z0-9+.-]{3,}", masked)
            if w.lower() not in COMMON_LATIN and w.lower() not in EN_COMMON]))[:3]
        for c in cands:
            try:
                st = await asyncio.to_thread(fn, c)
            except Exception:  # noqa: BLE001
                continue
            line = as_dict((st or {}).get("line")) or {}
            title, vendor = str(g(line, "title", default="") or ""), str(g(line, "vendor", default="") or "")
            if (st or {}).get("state") != "no_price" or not title or compose.norm(title) != compose.norm(c):
                continue
            if any(str(g(self._offer(x), "vendor", default="") or "") == vendor for x in card_ids):
                return None
            return title
        return None

    async def _line_state(self, masked: str) -> dict | None:
        """{state: outside | priced | no_price | not_in_catalog, title} of the product the client names, or None.
        A known outside product (catalog.outside_class) wins: product_state matches loosely («Tableau» → «Tablet»)."""
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            cyr2lat = None
        phrase = pf.product_query(masked, self.vendors(), cyr2lat) or " ".join(
            w for w in re.findall(r"[\w.+-]{2,}", masked)
            if w.lower() not in LINE_STOP and not w.isdigit()).strip()
        if not phrase:
            return None
        out_fn = getattr(self.catalog, "outside_class", None)
        if callable(out_fn):
            try:
                if await asyncio.to_thread(out_fn, masked) is not None:
                    return {"state": "outside", "title": None}
            except Exception:  # noqa: BLE001
                pass
        fn = getattr(self.catalog, "product_state", None)
        if not callable(fn):
            return None
        try:
            st = await asyncio.to_thread(fn, phrase)
        except Exception:  # noqa: BLE001
            return None
        line = as_dict((st or {}).get("line")) or {}
        title = str(g(line, "title", default="") or "")
        if st and st.get("state") == "no_price" and title:
            words = [w for w in norm_tokens(phrase) if len(w) >= 3 and not w.isdigit() and w not in GENERIC_LATIN]
            hit = [w for w in words if pf.title_matches(title, w)]
            if not words or not hit or words[0] not in hit or len(hit) < 0.6 * len(words):
                return None  # a loose match of another product: not the client's line
        return {"state": (st or {}).get("state"), "title": title or None}

    def _has_requisites(self, dialog_id: str) -> bool:
        try:
            from app.api import kp_customer  # noqa: PLC0415
            return hasattr(self.store, "db") and kp_customer.get_customer(self.store, dialog_id) is not None
        except Exception:  # noqa: BLE001
            return False

    def _requisites_turn(self, dialog_id: str, raw: str) -> dict | None:
        """The answer by code when the client typed requisites in the chat, else None."""
        from app.api import kp_customer  # noqa: PLC0415  (one store of requisites for the form and the chat)
        if not hasattr(self.store, "db"):
            return None
        req, errs = kp_customer.extract_requisites(raw)
        base = {"cards": [], "quick_replies": [], "sources": [], "handoff": False, "confidence": "high"}
        if req is None:
            if not errs or not re.search(r"\bинн\b", raw or "", re.IGNORECASE):
                return None  # a number that is not said to be an ИНН (a phone): the normal turn
            if pf.product_query(mask_pii(raw), self.vendors()) or pf.client_quantity(mask_pii(raw)):
                return None  # an e-mail signature under a product request: the request is the turn (wave 8)
            labels = {"company": "название компании", "inn": "ИНН", "kpp": "КПП"}
            return {**base, "text": prompts.REQ_BAD_TEXT.format(errs=", ".join(labels[k] for k in errs if k in labels))}
        try:
            kp = kp_customer.save_customer(self, dialog_id, req, "клиент (чат)", need_kp=False)
        except Exception as e:  # noqa: BLE001  stored; the manager adds them to the PDF by hand
            log.warning("requisites rebuild %s: %s", dialog_id, e)
            kp = kp_customer.last_kp(self.store, dialog_id)
        if kp is None:
            return {**base, "text": prompts.REQ_SAVED_NO_KP_TEXT, "_saved": True, "_saved_any": True}
        return {**base, "text": prompts.REQ_SAVED_TEXT, "_kp_url": kp_link(self.store, kp["id"]), "_saved_any": True}

    @staticmethod
    def _question_beside_requisites(masked: str) -> bool:
        """The message holds a question next to the requisites: «?» or a price / buy word outside the requisites."""
        rest = re.sub(r"\b(?:инн|кпп|огрн)\b\s*[:№]?\s*\S+|ооо|ао|пао|ип|«[^»]*»|\[[^\]]*\]", " ", masked or "",
                      flags=re.IGNORECASE)
        return bool("?" in rest or pf.PRICE_ASK_RE.search(rest) or BUY_INTENT_RE.search(rest))

    def _key_out(self, state: dict, dialog_id: str) -> dict:
        """{"dialog_key": ...} only in the stream of the request that CREATED the dialog; never echoed later."""
        if not state.get("created"):
            return {}
        key = self._dialog_key(dialog_id)
        return {"dialog_key": key} if key else {}

    def _client_msgs(self, dialog_id: str) -> list[str]:
        return [m.get("masked") or "" for m in self.store.messages(dialog_id) if m["role"] == "user"]

    def _is_first_answer(self, dialog_id: str) -> bool:
        return not any(m["role"] in ("assistant", "manager") for m in self.store.messages(dialog_id))

    def _notice(self, dialog_id: str, lang: str) -> str | None:
        """The first answer of a dialog carries one quiet note (field `notice`, not inside `text`): an AI assistant
        answers, the operator is one click away. None on later answers and on the operator path."""
        if os.getenv("AI_DISCLAIMER", "1") == "0" or not self._is_first_answer(dialog_id):
            return None
        return prompts.AI_DISCLAIMER_EN if lang == "en" else prompts.AI_DISCLAIMER

    def _handoff_to_queue(self, dialog_id: str, code: str, reason: str, summary: str, was_handoff: bool) -> None:
        """Status + reason code + summary; one Telegram notice when the dialog enters the queue."""
        self.store.set_status(dialog_id, "handoff", reason=reason, summary=summary, code=code)
        if not was_handoff:
            self._notify(dialog_id, code, summary)

    def _notify(self, dialog_id: str, code: str, summary: str) -> None:
        """Telegram notice in the background; the queue item gets telegram_notified=true when it was sent."""
        self.notifier.notify(dialog_id, code, summary, on_sent=lambda: self.store.set_telegram_notified(dialog_id))

    async def _hold_turn(self, dialog_id: str, dialog: dict, masked: str, t0: float, usage: dict, state: dict,
                         turn_no: int) -> AsyncIterator[Event]:
        """The client writes while a manager holds the dialog: the message is stored for the manager (state «клиент
        ответил»), the client gets one fixed neutral line. No model call, no code answer about products."""
        en = (dialog["slots"].get("lang") == "en") or detect_lang(masked) == "en"
        again = bool(dialog["slots"].get("mgr_hold_said"))
        text = prompts.MANAGER_HOLD_AGAIN_TEXT if again else (prompts.MANAGER_HOLD_TEXT_EN if en else
                                                              prompts.MANAGER_HOLD_TEXT)
        self.store.update_slots(dialog_id, {"mgr_hold_said": True})
        out = {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": True, "kp_url": None,
               "handoff_code": dialog.get("handoff_code"), "confidence": None, "notice": None}
        self.store.add_message(dialog_id, "assistant", text,
                               meta={"hold": True, "calls": 0, "path": "manager_hold", "rendered": out})
        self.store.add_step(dialog_id, turn_no, 1, "manager_hold", {}, "диалог у менеджера: сообщение передано")
        try:
            from app.agent import notify  # noqa: PLC0415  (the manager's Telegram, when it is set up)
            fn = getattr(notify, "client_replied", None)
            if callable(fn):
                fn(dialog_id, masked)
        except Exception as e:  # noqa: BLE001  a notice never breaks the turn
            log.warning("hold notice failed: %s", e)
        ms = int((time.monotonic() - t0) * 1000)
        self.store.touch(dialog_id, add_ms=ms)
        state["usage_saved"] = True
        yield Event("answer", out)
        yield Event("done", {"dialog_id": dialog_id, **self._key_out(state, dialog_id),
                             "usage": {**usage, "cost_rub": 0.0}, "ms": ms, "path": "manager_hold", "prefetch": [],
                             "retries": 0, "repaired": 0})

    def _operator_core(self, dialog_id: str, via: str, lang: str = "ru", reason: str | None = None) -> dict:
        """Hand the dialog to the operator at once: the server summary, no model call. Returns the answer."""
        self.store.update_slots(dialog_id, {"mgr_hold": True})  # wave 12: the client asked for a person
        d = self.store.get(dialog_id)
        was = d["status"] == "handoff"
        en = lang == "en" or d["slots"].get("lang") == "en"
        text = prompts.OPERATOR_AGAIN_TEXT if was else (prompts.OPERATOR_TEXT_EN if en else prompts.OPERATOR_TEXT)
        if not was:
            last = next((m["masked"] or "" for m in reversed(self.store.messages(dialog_id)) if m["role"] == "user"),
                        "")
            reason = reason or ("клиент просит оператора" + (" (кнопка)" if via == "button" else ""))
            summary = handoff_summary(d["slots"], d["picks"], reason, "", mask_pii(last), self.store.get_seen(dialog_id),
                                      shown_offer_ids(self.store, dialog_id), code="client_request",
                                      client_msgs=self._client_msgs(dialog_id), kp=dialog_kp(self.store, dialog_id))
            if (d["slots"].get("spec") or {}).get("rows"):  # a checked list: the manager sees its statuses
                summary += "\n" + specmod.manager_summary(d["slots"]["spec"])
            self._handoff_to_queue(dialog_id, "client_request", reason, summary, was)
            self.store.set_outcome(dialog_id, "handoff")
        out = {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": True, "kp_url": None,
               "handoff_code": "client_request", "confidence": None, "notice": None}
        self.store.add_message(dialog_id, "assistant", text,
                               meta={"handoff": True, "outcome": "handoff", "operator_request": via, "calls": 0,
                                     "handoff_code": "client_request", "rendered": out})
        return out

    def _complaint_core(self, dialog_id: str, masked: str, lang: str = "ru") -> dict:
        """A complaint or a repeated follow-up: the queue at once with client_request, an apology line, and the
        client's request number in the manager summary. No model call, no clarifying question."""
        d = self.store.get(dialog_id)
        was = d["status"] == "handoff"
        text = prompts.OPERATOR_AGAIN_TEXT if was else prompts.COMPLAINT_TEXT
        if not was:
            num = policy.request_number(masked)
            reason = "повторное обращение: клиент не получил ответ" + (f" на запрос №{num}" if num else "")
            summary = handoff_summary(d["slots"], d["picks"], reason, "", masked, self.store.get_seen(dialog_id),
                                      shown_offer_ids(self.store, dialog_id), code="client_request",
                                      client_msgs=self._client_msgs(dialog_id), kp=dialog_kp(self.store, dialog_id))
            if num:
                summary += f"\nНомер обращения клиента: №{num}."
            self._handoff_to_queue(dialog_id, "client_request", reason, summary, was)
            self.store.set_outcome(dialog_id, "handoff")
        out = {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": True, "kp_url": None,
               "handoff_code": "client_request", "confidence": None, "notice": None}
        self.store.add_message(dialog_id, "assistant", text,
                               meta={"handoff": True, "outcome": "handoff", "calls": 0, "path": "fast_complaint",
                                     "handoff_code": "client_request", "rendered": out})
        return out

    # ------------------------------------------------------------------ specification check (app/agent/spec.py)

    def _spec_context(self, ctx: ToolContext, slots: dict) -> list[dict]:
        """The checked list for the model path (a free question while a list is open): the table as a system note;
        its names, articles and numbers count as tool data for the checker."""
        st = slots.get("spec") or {}
        if not st.get("rows"):
            return []
        for r in st["rows"]:
            if r.get("offer_id"):
                ctx.seen.add_offer(str(r["offer_id"]), r.get("name"), r.get("article"))
            for x in (r.get("quantity"), r.get("covers"), r.get("n")):
                ctx.seen.add_number(x)
        return [{"role": "system", "content": specmod.context_text(st)}]

    def _spec_last(self, dialog_id: str) -> bool:
        """The last agent answer of the dialog showed the list table (a plain «да, КП» belongs to it)."""
        last = self._last_agent(dialog_id) or {}
        return bool((last.get("meta") or {}).get("spec"))

    async def _spec_turn(self, ctx: ToolContext, raw: str, masked: str, dialog: dict, state: dict,
                         lang: str) -> dict | None:
        """A pasted list, or an edit / answer / КП of the list of this dialog, by code. None = not a list turn."""
        if not env_on("SPEC_PATH") or lang == "en":
            return None
        slots = dialog["slots"]
        found = specmod.detect(masked)
        special = policy.TENDER_RE.search(masked) or policy.DOCS_RE.search(masked)
        if special and found is None:
            return None  # a tender or extra documents: the owner's rules hand the request to the manager
        if special:
            # wave 11, item 5 (record 100782): a pasted list for a tender is checked row by row first; the table goes
            # to the client AND the manager, and the owner's tender (documents) hand-off closes the turn
            rows = await asyncio.to_thread(specmod.resolve, self.catalog, found["items"])
            st = specmod.store_state(rows, found["overflow"], found["free"])
            self._spec_requisites(dialog["id"], raw)
            code = "tender" if policy.TENDER_RE.search(masked) else "documents"
            ans = self._spec_table_answer(st, "spec_tender")
            ans["text"] += " " + prompts.HANDOFF_TEXTS.get(code, prompts.HANDOFF_ADD_TEXT)
            ans["quick_replies"] = []
            ans["_handoff"] = (code, "закупка по процедуре: список сверен" if code == "tender"
                               else "нужны документы клиента: список сверен")
            return ans
        st = slots.get("spec") or {}
        t0 = time.monotonic()
        if found is not None:
            items_in = list(found["items"]) + [specmod.injected_row() for _ in range(int(state.get("inj_rows") or 0))]
            rows = await asyncio.to_thread(specmod.resolve, self.catalog, items_in)
            if specmod.is_prose_list(rows) and "\n" not in raw.strip():
                return None  # wave 14: one line of prose with numbers is no list of absent products
            st = specmod.store_state(rows, found["overflow"], found["free"])
            state.setdefault("spec_events", []).append(self._code_step(
                ctx, state, "spec_check", {"rows": len(rows)},
                f"сверка списка: {specmod.answer_text(rows)[:150]}", int((time.monotonic() - t0) * 1000),
                data={"n": len(rows)}))
            self._spec_requisites(dialog["id"], raw)
            if specmod.kp_now(found["free"]):
                return {**self._spec_kp(ctx, st, "spec_kp"), "_table": True}
            return self._spec_table_answer(st, "spec", handoff_overflow=True)
        rows = st.get("rows") or []
        if not rows:
            return None
        last_a = self._last_agent(dialog["id"]) or {}
        # wave 12 (batch 2 item B): the buttons act on the LATEST state: cards shown after the table win
        stale = not (last_a.get("meta") or {}).get("spec") and bool((last_a.get("meta") or {}).get("cards"))
        if specmod.kp_intent(masked) and not stale and (self._spec_last(dialog["id"]) or
                                                        re.search(r"точн|списк|позици", masked, re.I)):
            self._spec_requisites(dialog["id"], raw)
            return self._spec_kp(ctx, st, "spec_kp")
        if specmod.clarify_intent(masked):
            first = specmod.first_open(rows)
            if first is None:
                return self._spec_table_answer(st, "spec_clarify", head="Все позиции списка сверены точно.")
            st = {**st, "pending": first["n"]}
            return {"text": specmod.question(first), "quick_replies": list(first.get("options") or [])[:4],
                    "_spec": st, "_path": "spec_clarify", "_table": False}
        if st.get("pending"):
            row = next((r for r in rows if r["n"] == st["pending"]), None)
            new = await asyncio.to_thread(specmod.apply_answer, self.catalog, row, masked) if row else None
            if new is not None:
                rows = [new if r["n"] == row["n"] else r for r in rows]
                nxt = specmod.first_open(rows)
                st = {**st, "rows": rows, "pending": nxt["n"] if nxt else None}
                head = f"Позиция {new['n']}: {specmod.STATUS_LABELS[new['status']]}."
                ans = self._spec_table_answer(st, "spec_answer", head=head)
                if nxt is not None and new["status"] == "exact":
                    ans["text"] += " " + specmod.question(nxt)
                    ans["quick_replies"] = list(nxt.get("options") or [])[:4] + [specmod.KP_BUTTON]
                return ans
        cmd = specmod.edit_command(masked, rows)
        if cmd is None:
            return None
        op, args = cmd
        if op == "remove":
            gone = next(r for r in rows if r["n"] == args["n"])
            rows = specmod.renumber([r for r in rows if r["n"] != args["n"]])
            head = f"Убрал позицию {args['n']} («{specmod._short(gone.get('name') or gone.get('client'), 50)}»)."
        else:
            if op == "add":
                row_in = args["row"]
                n = len(rows) + 1
                if n > specmod.MAX_ROWS:
                    return None
                new = await asyncio.to_thread(specmod.resolve_row, self.catalog, row_in, n)
                rows = rows + [new]
                head = f"Добавил позицию {n}."
            else:
                old = next(r for r in rows if r["n"] == args["n"])
                row_in = dict(old.get("in") or {})
                base_q = int(row_in.get("quantity") or old.get("quantity") or 0)
                row_in["quantity"] = base_q + args["delta"] if op == "add_qty" else args["quantity"]
                if old.get("article") and old["status"] == "exact" and not row_in.get("article"):
                    row_in["article"] = old["article"]
                new = await asyncio.to_thread(specmod.resolve_row, self.catalog, row_in, old["n"])
                new["client"] = old.get("client") or new["client"]
                rows = [new if r["n"] == old["n"] else r for r in rows]
                head = f"Позиция {old['n']}: теперь {row_in['quantity']} шт."
        st = {**st, "rows": rows, "pending": None}
        return self._spec_table_answer(st, "spec_edit", head=head)

    def _spec_requisites(self, dialog_id: str, raw: str) -> None:
        """Requisites typed next to the list: read by code from the RAW message and stored like the form (the КП
        gets the «Заказчик» row); the masked text holds placeholders only."""
        try:
            from app.api import kp_customer  # noqa: PLC0415
            if not hasattr(self.store, "db"):
                return
            req, _ = kp_customer.extract_requisites(raw)
            if req is not None:
                kp_customer.save_customer(self, dialog_id, req, "клиент (чат)", need_kp=False)
        except Exception as e:  # noqa: BLE001  the manager adds them by hand
            log.warning("spec requisites %s: %s", dialog_id, e)

    def _spec_table_answer(self, st: dict, path: str, head: str | None = None, handoff_overflow: bool = False) -> dict:
        rows = st["rows"]
        text = specmod.answer_text(rows, st.get("overflow"))
        if head:
            text = head + " " + text
        ans = {"text": text, "quick_replies": specmod.quick_replies(rows), "_spec": st, "_path": path, "_table": True}
        if rows and specmod.handoff_code(rows, st.get("overflow")) == "no_price":
            # wave 16 (R06 R6): every row is «цена по запросу» (Adobe): the table + ONE hand-off with the rows
            names = "; ".join(f"{r.get('name') or r.get('client')} × {r.get('quantity') or 1}" for r in rows)[:600]
            ans["text"] = text + " " + prompts.SPEC_NO_PRICE_TEXT
            ans["quick_replies"] = []
            ans["_handoff"] = ("no_price", f"цена по запросу: {names}")
            return ans
        if handoff_overflow and st.get("overflow"):
            ans["_handoff"] = ("low_confidence", f"список больше {specmod.MAX_ROWS} позиций: "
                                                 f"{len(st['overflow'])} не разобраны")
        return ans

    def _spec_kp(self, ctx: ToolContext, st: dict, path: str) -> dict:
        """The КП draft of ALL exact rows; the other rows go to the manager as one request."""
        from app.agent.tools import build_kp_draft  # noqa: PLC0415
        rows, overflow = st["rows"], st.get("overflow") or []
        try:
            kp = specmod.kp_rows(self.catalog, rows)
        except ValueError as e:  # a price changed since the check: the list is checked again first
            log.warning("spec kp rows: %s", e)
            return self._spec_table_answer(st, path, head="Цены в каталоге обновились: сверьте список ещё раз.")
        code = specmod.handoff_code(rows, overflow)
        left = sum(1 for r in rows if r["status"] != "exact") + len(overflow)
        if not kp:
            return {"text": "Точных позиций в списке нет, поэтому черновик КП не собран. Передал список менеджеру: "
                            "он ответит здесь, в этом чате.", "quick_replies": [], "_spec": st, "_path": path,
                    "_table": True, "_handoff": (code or "low_confidence", "в списке нет точных позиций")}
        ctx.consent = True
        build_kp_draft(ctx, kp)
        total = sum((Decimal(str(k["total"])) for k in kp), Decimal("0"))
        n = len(kp)
        text = (f"Черновик КП на {n} {specmod._plural(n, ('точную позицию', 'точные позиции', 'точных позиций'))} "
                f"готов: итого {_money(total)}. Менеджер проверит его и пришлёт финальную версию.")
        ans = {"text": text, "quick_replies": [], "_spec": st, "_path": path, "_table": False}
        if code:
            ans["text"] += (f" {left} {specmod._plural(left, ('позицию', 'позиции', 'позиций'))} без точного совпадения "
                            f"передал менеджеру одним запросом: он ответит здесь, в этом чате.")
            ans["_handoff"] = (code, f"не вошли в КП: {left} поз.")
        elif not self._has_requisites(ctx.dialog_id):
            ans["text"] += " " + prompts.REQ_ASK_TEXT
        return ans

    async def _spec_finish(self, dialog_id: str, ctx: ToolContext, ans: dict, usage: dict, t0: float, dialog: dict,
                           masked: str, state: dict) -> AsyncIterator[Event]:
        """Store and send a list answer (no model call): the table card, the slot `spec`, the hand-off if any."""
        for ev in state.pop("spec_events", []) or []:
            yield ev
        st, path = ans["_spec"], ans["_path"]
        rows = st["rows"]
        lang = dialog["slots"].get("lang") or "ru"
        slot_upd = {**{k: v for k, v in ctx.slot_updates.items() if v is not None}, "spec": st}
        for r in rows:
            if r.get("offer_id"):
                ctx.seen.add_offer(str(r["offer_id"]), r.get("name"), r.get("article"))
        merged = self.store.update_slots(dialog_id, slot_upd)
        self.store.save_seen(dialog_id, ctx.seen)
        code, reason = ans.get("_handoff") or (None, "")
        handoff = code is not None
        was_handoff = bool(state.get("was_handoff"))
        if handoff:
            summary = handoff_summary(merged, ctx.picks, reason, "", masked, ctx.seen, shown_offer_ids(self.store, dialog_id),
                                      code=code, client_msgs=self._client_msgs(dialog_id),
                                      kp=dialog_kp(self.store, dialog_id))
            extra = specmod.not_in_kp(rows, st.get("overflow")) if ctx.kp_url else specmod.manager_summary(st)
            if ctx.kp_url and st.get("free"):
                extra += f"\nТекст клиента вокруг списка: «{specmod._short(st['free'], 300)}»."
            summary += "\n" + extra
            if was_handoff:
                self.store.set_status(dialog_id, "handoff", reason=reason, summary=summary, code=code)
            else:
                self._handoff_to_queue(dialog_id, code, reason, summary, was_handoff)
        table = specmod.table(rows, st.get("overflow")) if ans.get("_table", True) else None
        exact = any(r["status"] == "exact" for r in rows)
        outcome = "handoff" if handoff else ("offer" if exact else "clarify")
        self.store.set_outcome(dialog_id, outcome)
        self.store.set_confidence(dialog_id, "high")
        out = {"text": ans["text"], "cards": [], "quick_replies": ans.get("quick_replies") or [], "sources": [],
               "handoff": handoff, "kp_url": ctx.kp_url, "confidence": "high", "notice": self._notice(dialog_id, lang)}
        if table is not None:
            out["spec_table"] = table
        if handoff:
            out["handoff_code"] = code
        coupon = dialog["slots"].get("coupon")
        if coupon:
            out["coupon"] = {"code": coupon, "percent": int(policy.COUPON_PERCENT)}
        meta = {"cards": [], "sources": [], "quick_replies": out["quick_replies"], "kp_url": ctx.kp_url,
                "handoff": handoff, "outcome": outcome, "confidence": "high", "confidence_signals": [],
                "handoff_code": code, "path": path, "prefetch": [], "retries": 0, "repaired": 0, "calls": 0,
                "spec": True, "spec_rows": len(rows)}
        if self.mode == "assist":
            self.store.set_draft(dialog_id, {**out, "meta": meta})
            out = {"text": prompts.ASSIST_TEXT, "cards": [], "quick_replies": [], "sources": [],
                   "handoff": False, "kp_url": None, "pending": True}
        else:
            self.store.add_message(dialog_id, "assistant", out["text"], meta={**meta, "rendered": out})
        ms = int((time.monotonic() - t0) * 1000)
        self.store.touch(dialog_id, add_ms=ms)
        self.store.add_usage(dialog_id, usage["calls"], usage["tokens_in"], usage["tokens_out"], usage["cost_rub"],
                             usage["tokens_cached"])
        state["usage_saved"] = True
        self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "spec", "path": path,
                   "rows": len(rows), "counts": specmod.counts(rows), "calls": int(usage.get("calls", 0)), "ms": ms})
        log.info("path=%s dialog=%s rows=%d calls=%d ms=%d", path, dialog_id, len(rows), usage.get("calls", 0), ms)
        yield Event("answer", out)
        yield Event("done", {"dialog_id": dialog_id, **self._key_out(state, dialog_id),
                             "usage": {**usage, "cost_rub": round(usage["cost_rub"], 5)}, "ms": ms, "path": path,
                             "prefetch": [], "retries": 0, "repaired": 0})

    async def call_operator(self, dialog_id: str, via: str = "button") -> dict | None:
        """The widget button «Позвать оператора». None when the dialog does not exist."""
        if self.store.get(dialog_id) is None:
            return None
        lock = self._locks.setdefault(dialog_id, asyncio.Lock())
        async with lock:
            return self._operator_core(dialog_id, via)

    # ------------------------------------------------------------------ the answer

    async def _finish(self, dialog_id: str, ctx: ToolContext, answer: dict, usage: dict, t0: float,
                      dialog: dict, masked: str, state: dict) -> AsyncIterator[Event]:
        # wave 23: the need guard runs here, where every path of run_turn passes: a slot answer of a need dialog
        # never ends with an absence claim, a not_in_catalog hand-off or zero cards while a priced pair exists
        try:
            if self._pure_need_first(ctx, dialog, masked, state):
                ctx.slot_updates["need_dialog"] = True  # wave 28: set once at turn 1, read by _need_first_cards
        except Exception as e:  # noqa: BLE001  no flag: the rule stays off
            log.warning("need dialog flag failed: %s", e)
        try:
            q_ans = self._need_question_code(ctx, dialog, masked, answer)
            if q_ans is not None:
                answer = q_ans
                self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "need_question_code"})
        except Exception as e:  # noqa: BLE001  the model's text stays
            log.warning("need question code failed: %s", e)
        try:
            need_ans = self._need_first_cards(ctx, dialog, masked, answer, state)
        except Exception as e:  # noqa: BLE001  the rule never breaks the turn
            log.warning("need first cards failed: %s", e)
            need_ans = None
        try:
            if need_ans is None and not state.get("need_first"):
                need_ans = self._need_fallback(ctx, dialog, masked, answer, state)
        except Exception as e:  # noqa: BLE001  the guard never breaks the turn
            log.warning("need guard failed: %s", e)
            need_ans = None
        if need_ans is not None:
            answer = need_ans
            state["path"] = "need_code"
            self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "need_code",
                       "cards": answer["cards"]})
        slot_upd = {k: v for k, v in ctx.slot_updates.items() if v is not None}
        # what the client said in words (and a short answer to the agent's question) is kept by code in both paths;
        # a tool or model value of the same turn wins
        try:
            facts = {**codeflow.client_facts(masked), **(state.get("slot_answer") or {})}
        except Exception:  # noqa: BLE001
            facts = {}
        slot_upd = {**{k: v for k, v in facts.items() if v not in (None, "")}, **slot_upd}
        hits = state.get("need_hits") or []
        if hits and not dialog["slots"].get("need") and not slot_upd.get("need"):
            slot_upd["need_hint"] = ", ".join(dict.fromkeys(str(g(h, "need", "title")) for h in hits
                                                           if g(h, "need", "title")))
            slot_upd["need_hint_categories"] = list(dict.fromkeys(
                int(c) for h in hits for c in (g(h, "category_ids", default=[]) or [])))
        if answer.get("_code_asked"):
            slot_upd["code_asked"] = {"slot": answer["_code_asked"], "turn": state.get("turn_no", 0)}
        for k in ANSWER_SLOT_KEYS:
            v = (answer.get("slots") or {}).get(k)
            if k in ("quantity", "term_months") and v not in (None, "", "null") and not isinstance(v, int):
                m = re.search(r"\d+", str(v))  # «10 пользователей» from the model: the number only
                v = int(m.group(0)) if m else None
                if v is not None and k == "term_months" and re.search(r"год|лет|year", str((answer.get("slots") or {})
                                                                                         .get(k)), re.I):
                    v *= 12
            if k in ("legal_form", "org_type") and v not in (None, "", "null") and not LEGAL_WORD_RE.search(
                    " ".join(self._client_msgs(dialog_id) + [masked])):
                continue  # the model's guess of the buyer type is never a slot (wave 9 r-102160: «юрлицо» for a home page)
            if v not in (None, "", "null"):
                slot_upd[k] = v
        slots_now = dialog["slots"]
        lang = slot_upd.get("lang") or slots_now.get("lang") or "ru"
        en = lang == "en"
        qty = slot_upd.get("quantity") or slots_now.get("quantity")
        text = answer["text"]
        if usage.get("calls") and not answer.get("_code") and not answer.get("_outcome"):
            # wave 11, item 11c: the model's claim about the whole catalog («здесь только линейка X», «других версий
            # нет») rests on a search of a few lines: it is cut (code lines say such facts from a full scan)
            text = compose.drop_sentences(text, lambda x: bool(ONLY_CLAIM_RE.search(x)), keep_if_empty=True)
        card_ids = list(answer["cards"])
        quick_extra: list[str] = []
        was_handoff = bool(state.get("was_handoff"))
        # list positions: one card per found item and a status line for each missing one
        listed = len(ctx.list_items) >= 2 or any(
            "*" in i["code"] or i["status"] == "candidates" for i in ctx.list_items) or (
            ctx.list_items and not any(i["code"].startswith("http") for i in ctx.list_items) and "?" not in text)
        if ctx.list_cards and listed and not answer.get("_kp_only") and (not card_ids or len(ctx.list_items) >= 2):
            card_ids = list(dict.fromkeys(card_ids + ctx.list_cards))
            if len(ctx.list_items) >= 2:
                low = text.lower()
                missing = [i["code"] for i in ctx.list_items
                           if i["status"] == "not_found" and i["code"].lower()[:15] not in low]
                if missing:
                    text += "\n" + "\n".join(f"• {c}: в каталоге не нашёл" for c in missing)
        # an ambiguous pick with no clean slot (several names): show the priced options and ask which one
        if not card_ids and ctx.split and ctx.split.get("slot") == "variant" and ctx.split.get("candidates"):
            card_ids = [c for c in ctx.split["candidates"] if c in ctx.picks][:4]
        # the licence counts another unit: the card of ONE unit, with the question (item 1)
        if (not card_ids and ctx.unit_ask and not handoff_flag(answer, ctx) and ctx.unit_ask["offer_id"] in ctx.picks
                and self._clean_code_cards(ctx, masked, [ctx.unit_ask["offer_id"]], None)
                and not answer.get("_degraded")):
            card_ids = [ctx.unit_ask["offer_id"]]
        # an analog answer with no card: show the priced analogs (up to 3) that find_analogs picked
        if not card_ids and ctx.analog_cards and ANALOG_RE.search(masked) and not handoff_flag(answer, ctx):
            card_ids = list(dict.fromkeys(ctx.analog_cards))[:3]
        # «если клиента можем обслужить здесь и сейчас через Store, обслуживаем»: a statement about a product that
        # code priced exactly in this turn shows its card (the card holds the link to buy)
        if (not card_ids and "?" not in text and not handoff_flag(answer, ctx) and not answer.get("_cards_cut")
                and not answer.get("_outcome")):
            fresh = [oid for oid, p in ctx.picks.items() if oid not in dialog["picks"] and not p.get("candidate")
                     and p.get("total") not in (None, "")]
            card_ids = fresh[:2]
        # options of one position that differ only by the quantity band, quantity unknown: the answer is the
        # quantity question; band cards with no quantity are not a proposal (r-102734)
        if not qty and "?" in text and not ctx.kp_offer_ids and self._band_only(card_ids):
            text = strip_priced_sentences(text, set(card_ids))
            card_ids = []
        if ctx.kp_offer_ids:  # the КП of this turn and the cards show the same rows
            card_ids = list(ctx.kp_offer_ids)
        card_ids = card_ids[:8]
        card_ids = await self._named_edition_swap(ctx, card_ids, text)
        for old_ed, named in getattr(ctx, "edition_swaps", None) or []:
            # the model's text about the other edition («Орел … вы писали про Воронеж … не нашёл») is wrong now
            olds = [w.strip().lower() for w in old_ed.split(",") if w.strip()]
            text = compose.drop_sentences(text, lambda x, olds=olds, named=named: any(w in x.lower() for w in olds)
                                          or (named.lower() in x.lower() and bool(NOT_FOUND_RE.search(x)
                                                                                    or ABSENCE_RE.search(x))),
                                          keep_if_empty=False)
            text = compose.compose(prompts.EDITION_SWAP_TEXT.format(edition=named), [text]) if text.strip() else \
                prompts.EDITION_SWAP_TEXT.format(edition=named)
        post_sale = self._after_purchase(dialog_id, masked)
        if post_sale:
            # an after-purchase question: the knowledge base answers it; no card, no product question (wave 9)
            if card_ids:
                text = strip_priced_sentences(text, set(card_ids))
            card_ids = []
            answer["quick_replies"] = []
            text = compose.drop_sentences(text, lambda x: x.rstrip().endswith("?") and not ORDER_Q_RE.search(x),
                                          keep_if_empty=True)
        # wave 12, item 8: a how-to answer from the knowledge base (key, documents, order status) ends with a
        # statement and the operator offer, not a needless clarifying question (compose.close_kb keeps a product one)
        kb_srcs = [s for s in (answer.get("sources") or []) if str(s.get("id") if isinstance(s, dict) else s)
                   .startswith("kb:")]
        if (not card_ids and kb_srcs and pf.kb_topic(masked) and not handoff_flag(answer, ctx)
                and answer.get("_outcome") != "refuse" and state.get("path") != "fast_aftersale"):
            text = compose.close_kb(text, (ctx.slot_updates.get("lang") or ctx.dialog_slots.get("lang") or "ru"))
            if not text.rstrip().endswith("?"):
                # wave 12: the statement closes the answer; value buttons would make the code add a question again
                answer["quick_replies"] = [q for q in answer.get("quick_replies") or []
                                           if q in (OPERATOR_BUTTON, OPERATOR_BUTTON_EN)]
        card_ids = self._card_sanity(ctx, masked, card_ids, qty)
        self._auto_price(ctx, card_ids, qty)
        if not answer.get("_outcome") == "refuse":
            card_ids = self._dependencies(ctx, masked, card_ids, state)  # wave 11, item 4: base + clients
        handoff = bool(answer.get("handoff")) or ctx.handoff is not None
        code = answer.get("_code") or (ctx.handoff or {}).get("code") or answer.get("handoff_code")
        if (handoff and code == "not_in_catalog" and not self._missing_words(masked, ctx)
                and self._vendor_priced_seen(ctx, masked)):
            # the named vendor's priced offers were found in this dialog: the product is in the catalog, the doubt is
            # about the fit (a licence for a private person): never «такого продукта нет» (wave 9, j-102972)
            code = "low_confidence"
            if ctx.handoff is not None:
                ctx.handoff["code"] = code
            text = compose.drop_sentences(text, lambda x: bool(NOT_FOUND_RE.search(x)), keep_if_empty=False)
        if handoff and not was_handoff and post_sale and code in ("no_price", "not_in_catalog", "low_confidence", None):
            # «нет цены» is valid only for a buy or price question (wave 9): an after-purchase question is served here
            handoff, code, ctx.handoff = False, None, None
            text = compose.drop_sentences(text, lambda x: bool(PROMISE_RE.search(x) or NO_PRICE_SENT_RE.search(x)
                                                               or CONTRA_RE.search(x)), keep_if_empty=False)
            if not text.strip():
                text = prompts.AFTER_PURCHASE_TEXT
                answer["sources"] = list(answer.get("sources") or []) + [s for s in ctx.seen.sources
                                                                         if str(s).startswith(("kb:", "kbm:"))][:2]
        if (handoff and ctx.handoff is None and not was_handoff and not answer.get("_code")
                and handoff_rejected(ctx, code)):
            # the model's flag with a reason the client never gave, or «нет цены» next to priced results of this
            # turn (wave 8, item 5): served here with the priced cards, no hand-off
            handoff, code = False, None
            if not card_ids:
                card_ids = priced_in_turn(ctx)[:3]
            text = compose.drop_sentences(text, lambda x: bool(CONTRA_RE.search(x) or PROMISE_RE.search(x)
                                                               or NO_PRICE_SENT_RE.search(x)), keep_if_empty=False)
            if not text.strip() and card_ids:
                text = prompts.CARDS_FOUND_TEXT.format(names=", ".join(f"{{{{name:{c}}}}}" for c in card_ids[:2]))
        # the licence unit (item 1): a total never multiplies a number of another unit; such a card is priced again
        unit_lines = self._unit_fix(ctx, card_ids)
        sugg = [x for v in ctx.suggestions.values() for x in v]
        suggest_line = None
        if sugg and not card_ids:
            # an article that is not in the feed: the close real articles, as a question (no hand-off for it)
            suggest_line = prompts.SUGGEST_TEXT.format(codes=", ".join(dict.fromkeys(sugg[:3])))
            if handoff and ctx.handoff is None and code in (None, "not_in_catalog", "low_confidence",
                                                             "checker_fallback"):
                handoff, code = False, None
            text = compose.drop_sentences(text, lambda x: bool(NOT_FOUND_RE.search(x) or "?" in x),
                                          keep_if_empty=False)

        # every sentence that code adds goes through ONE composer at the end (app/agent/compose.py)
        adds: list[str] = list(state.pop("adds", []) or [])
        closing: str | None = None
        if prompt_leak(str(answer.get("text") or "")):
            # item 10a: a run of the system prompt in the answer: the standard refusal, nothing else
            self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "prompt_leak"})
            answer = {"text": prompts.REFUSAL, "cards": [], "quick_replies": [], "sources": [], "handoff": False,
                      "_outcome": "refuse"}
            text, card_ids = answer["text"], []
        refuse = answer.get("_outcome") == "refuse"
        # discounts and deferral (the shop owner): one 5 % coupon by code; more, or a volume price, goes to the operator.
        # A refusal (prompt injection, abuse) gets nothing of it: no coupon, no ticket, no operator offer.
        ask = None if refuse else discount_ask(masked)
        coupon = slots_now.get("coupon")
        terms_lines: list[str] = []
        if ask and code not in ("tender", "documents"):
            # the server writes the terms; the model's own sentences about them go
            text = compose.drop_sentences(text, lambda x: bool(TERMS_SENT_RE.search(x)), keep_if_empty=False)
            if ask["defer"]:
                terms_lines.append(prompts.NO_DEFER_TEXT)
            had_coupon = bool(coupon)
            if not coupon:
                coupon = policy.coupon_code()
                slot_upd["coupon"] = coupon
                terms_lines.append(prompts.COUPON_TEXT.format(code=coupon))
            else:
                terms_lines.append(prompts.COUPON_AGAIN_TEXT.format(code=coupon))
            if ask["big"] or (had_coupon and ask["discount"]):
                handoff, code = True, "special_terms"
                answer.setdefault("_reason", "скидка больше 5 % или цена за объём")
            else:
                if (handoff and not was_handoff and ctx.handoff is None and not answer.get("_kbm_conflict")
                        and code not in ("tender", "documents", "no_price", "not_in_catalog")):
                    # the model's JSON flag only (no tool queued the dialog): a plain discount or deferral ask is
                    # served here, so no hand-off and no manager promise in the text
                    handoff, code = False, None
                    text = compose.drop_sentences(text, lambda x: bool(PROMISE_RE.search(x)), keep_if_empty=False)
                if not handoff and not was_handoff:
                    terms_lines.append(prompts.DEFER_OPERATOR_TEXT if ask["defer"] and not ask["discount"]
                                       else prompts.DISCOUNT_OPERATOR_TEXT)
                    quick_extra.append(OPERATOR_BUTTON)

        if card_ids and not handoff and not refuse and not slots_now.get("proposed") and not ctx.list_items:
            # the client named a line exactly that has no price, and the cards are another vendor's products
            # («Revit» → ModPlus Revit plug-ins): the honest no-price answer (wave 8, item 4)
            named = await self._named_no_price(masked, card_ids)
            if named:
                card_ids, handoff, code = [], True, "no_price"
                answer["_reason"] = f"нет цены: {named}"
                text = prompts.NO_PRICE_LINE_TEXT.format(title=named)
        cards = [c for c in (render_card(self.catalog, oid, ctx.picks, None, coupon) for oid in card_ids) if c]
        # batch 2, C: an organisation never gets a home or private-person edition (card, variant 2 or text)
        org_text = " ".join(self._client_msgs(dialog_id) + [masked])
        if cards and not refuse and org_signal(org_text, qty) and not self._is_private(ctx):
            home = [c for c in cards if specmod.HOME_RE.search(str(c.get("name") or "")) or self._private_only(c["offer_id"])]
            if home:
                home_ids = {c["offer_id"] for c in home}
                cards = [c for c in cards if c["offer_id"] not in home_ids]
                card_ids = [c for c in card_ids if c not in home_ids]
                text = compose.drop_sentences(
                    text, lambda x: any(f"{{{{name:{o}}}}}" in x or f":{o}}}}}" in x for o in home_ids)
                    or bool(specmod.HOME_RE.search(PH_RE.sub("", x))), keep_if_empty=False)
                if not cards:
                    text = prompts.HOME_ONLY_TEXT.format(name=str(home[0].get("name") or "")[:80])
                    handoff, code = True, "low_confidence"
                    answer["_reason"] = "для организации в каталоге есть только домашняя редакция"
                elif not text.strip():
                    text = prompts.PRICED_NAMED_TEXT_PLAIN
        # item 7a: the client named a vendor of the catalog; a card of ANOTHER vendor whose line shares no product word
        # with the message (Siemens NX → a third-party add-on, VMware list → a Windows card) is not the answer
        if (cards and not refuse and not ctx.list_items and not ANALOG_RE.search(masked)
                and not state.get("outside_product") and not slots_now.get("proposed")):
            nv = self._named_vendor(masked)
            if nv:
                said = {t[:5] for t in norm_tokens(masked) if len(t) >= 4 and t not in GENERIC_WORDS | GENERIC_LATIN}
                alien = [c for c in cards if (self._vendor(c["offer_id"]) or "") not in ("", nv)
                         and not (said & {t[:5] for t in norm_tokens(str(c.get("name") or "")) if len(t) >= 4})]
                if alien:
                    ids = {c["offer_id"] for c in alien}
                    cards = [c for c in cards if c["offer_id"] not in ids]
                    card_ids = [c for c in card_ids if c not in ids]
                    text = strip_priced_sentences(text, ids)
                    text = compose.drop_sentences(text, lambda x: any(f":{o}}}}}" in x for o in ids), keep_if_empty=False)
                    self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "card_class_guard",
                               "dropped": sorted(ids), "vendor": nv})
                    if not cards and not handoff:
                        handoff, code = True, "not_in_catalog"
                        answer["_reason"] = f"у вендора {nv} подходящей позиции нет"
        # wave 21 (F7-r15): the client named a platform (Mac, Linux, Android, iOS) in this message: a card whose known
        # platforms are other ones only is not a fit; none left → the honest «для <платформы> в каталоге нет»
        want_os = client_os(masked)
        if cards and not refuse and want_os and not ctx.list_items:
            wrong = [c for c in cards if os_mismatch(want_os, self._offer(c["offer_id"]))]
            if wrong:
                ids = {c["offer_id"] for c in wrong}
                cards = [c for c in cards if c["offer_id"] not in ids]
                card_ids = [c for c in card_ids if c not in ids]
                text = strip_priced_sentences(text, ids)
                text = compose.drop_sentences(text, lambda x: any(f":{o}}}}}" in x for o in ids), keep_if_empty=False)
                self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "platform_guard",
                           "dropped": sorted(ids), "want": want_os})
                if not cards:
                    names = f"«{str(wrong[0].get('name') or '')[:80]}»"
                    text = prompts.OS_ABSENT_TEXT.format(os=" / ".join(want_os), names=names)
                    quick_extra.append(OPERATOR_BUTTON)
        # wave 11, item 11f (j10-102785, KICS): the client named an article the feed lacks and product words no tool
        # result holds; same-vendor cards of another product (KES Cloud for Industrial CyberSecurity) are not the answer
        if (cards and not refuse and not handoff and not ANALOG_RE.search(masked)
                and not any(i.get("status") != "not_found" for i in ctx.list_items)):
            lost = [i["code"] for i in ctx.list_items if i.get("status") == "not_found"] or [
                c for c in article_codes(masked) if not self.catalog_has_code(c)]
            miss = self._missing_words(masked, ctx) if lost else []
            if lost and len(miss) >= 1 and not any(w.lower() in str(c.get("name") or "").lower()
                                                  for c in cards for w in miss):
                cards, card_ids = [], []
                text = absent_text(" ".join(miss))
                handoff, code = True, "not_in_catalog"
                answer["_reason"] = f"нет в каталоге: {' '.join(miss)} ({', '.join(lost[:2])})"
        # wave 11 (rp-101074): a hardware platform or an installation service the client did not ask about is never a
        # card for a licence question («ngate client для 1 раб. места» → NGate hardware boxes)
        if cards and not refuse:
            said = " ".join(self._client_msgs(dialog_id) + [masked])
            side = [c["offer_id"] for c in cards if (SIDE_HW_RE.search(str(c.get("name") or "")) and not SIDE_HW_ASK_RE.search(said))
                    or (SIDE_SVC_RE.search(str(c.get("name") or "")) and not SIDE_SVC_ASK_RE.search(said))]
            if side:
                cards = [c for c in cards if c["offer_id"] not in side]
                card_ids = [c for c in card_ids if c not in side]
                text = strip_priced_sentences(text, set(side))
                text = compose.drop_sentences(text, lambda x: bool(SIDE_HW_RE.search(x) or SIDE_SVC_RE.search(x)),
                                              keep_if_empty=False)
                self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "side_cards", "dropped": side})
                if not cards and not text.strip():
                    text = prompts.SLOT_QUESTIONS.get("quantity") or "Сколько лицензий нужно?"
        # item 7c + wave 11 item 2: a card total above the sanity ceiling, 10 times above the other variant, or 50 times
        # above the median of its own line is never shown by code alone
        if not refuse and not handoff:
            cards, card_ids, text, h_code = self._drop_outliers(cards, card_ids, text, answer, adds)
            if h_code:
                handoff, code = True, h_code
        # cards with no price at all: the manager gives the price (the shop owner: only through a manager)
        if (cards and all(not c.get("price") for c in cards) and not handoff and not refuse
                and self._unknown_brand(masked, ctx)):
            # an unknown vendor and only unpriced cards of other products: not «нет цены», the product is not here
            cards, card_ids, handoff, code = [], [], True, "not_in_catalog"
            answer["_reason"] = "нет в каталоге: неизвестный вендор"
        if cards and all(not c.get("price") for c in cards) and not handoff and not refuse:
            handoff, code = True, "no_price"
        elif cards and any(not c.get("price") for c in cards) and not handoff:
            adds.append(prompts.MIXED_NO_PRICE_TEXT)
            quick_extra.append(OPERATOR_BUTTON)
        # the line has no prices at all: the manager gives the price
        if not cards and not handoff and not refuse and "no_price_line" in ctx.statuses:
            handoff, code = True, "no_price"
        # the client named a product that no tool knows (no brand word of the client in the results): hand over
        if (not handoff and not refuse and self._unknown_product(masked, ctx)
                and (NOT_FOUND_RE.search(text) or self._brand_said_absent(text, masked, ctx))):
            handoff, code = True, "not_in_catalog"
        elif (not handoff and not refuse and not cards and NOT_FOUND_RE.search(text)
              and self._unknown_brand(masked, ctx)):
            handoff, code = True, "not_in_catalog"  # an unknown vendor and nothing to show: the operator answers
        quick = [KIND_LABELS.get(x) or ORG_LABELS.get(x) or x for x in answer["quick_replies"]]
        if ctx.split and not cards and "?" in text and ctx.split.get("values"):
            quick = [slot_label(ctx.split["slot"], v) for v in ctx.split["values"]][:4]
        # a price or a total of an offer whose card is not shown (a guard cut it) never reaches the client
        shown = {c["offer_id"] for c in cards}
        orphan = {m.group(2) for m in PH_RE.finditer(text) if m.group(1) in ("price", "total") and m.group(2) not in shown}
        if orphan:
            text = strip_priced_sentences(text, orphan)
            text = PH_RE.sub(lambda m: "" if m.group(1) in ("price", "total") and m.group(2) in orphan else m.group(0),
                             text)
        text = self._render_placeholders(text, ctx.picks)
        text = drop_card_failure(text)  # batch 2, H: never a technical «карточка не открылась» to the client
        if not refuse:
            text, w8 = self._fit_lines(ctx, cards, text, handoff)
            adds += w8
            if suggest_line:
                adds.append(suggest_line)
            if (cards and not handoff and infra_named(masked)
                    and re.search(r"облак|360|workspace|mail\.ru", masked, re.IGNORECASE)):
                adds.append(prompts.CLOUD_MAIL_NOTE_TEXT)  # wave 21: honest scope of a cloud mailbox
            if cards and not handoff:
                adds += [x for x in unit_lines if not x.endswith("?")]
                adds += [x for x in unit_lines if x.endswith("?")]  # the question ends the answer
        if terms_lines:
            adds.append(" ".join(terms_lines))
        if state.get("req_saved") and not ctx.kp_url and not en:
            adds.append(prompts.REQ_SAVED_SHORT_TEXT)  # wave 11, item 7: the requisites were saved in this turn too
        if ctx.kp_url and not handoff and state.get("path") != "fast_requisites" and not en and \
                not self._has_requisites(dialog_id):
            adds.append(prompts.REQ_ASK_TEXT)  # the КП draft is built: the «Заказчик» row needs the requisites
        if ctx.handoff is not None:  # the handoff tool queued the dialog in this turn: the flag follows the tool
            handoff = True
        if state.get("path") == "fast_aftersale":
            pass  # wave 15: «Если не помогло, напишите — передам менеджеру» is a conditional offer, not a hand-off
        elif (not handoff and not refuse and not was_handoff and not cards and not post_sale
                and HANDOFF_PROMISE_RE.search(PH_RE.sub("", text))):
            # the text says «передам запрос менеджеру» and nothing is shown: the promise is kept, the dialog goes to
            # the queue (wave 9, r-102960 and j-102972: the promise with no hand-off left the client waiting)
            handoff = True
            code = code if code in policy.HANDOFF_CODES else reason_code(text, masked)
            if code in (None, "client_request"):
                code = "low_confidence"
            answer.setdefault("_reason", "агент пообещал передать запрос")
        elif not handoff and not refuse and HANDOFF_PROMISE_RE.search(PH_RE.sub("", text)):
            # wave 12 (batch 2 item H): a promise to pass the request with no hand-off is cut (the action decides)
            text = compose.drop_sentences(text, lambda x: bool(HANDOFF_PROMISE_RE.search(PH_RE.sub("", x))))
        reason = answer.get("_reason") or (ctx.handoff or {}).get("reason") or ""
        # batch 2, B: before any «нет цены» / «нет в каталоге» leaves the turn, code scans the whole named line for a
        # priced offer that fits the client's quantity and slots; a priced fit is shown, the hand-off is refused
        code_now = code if code in policy.HANDOFF_CODES else (reason_code(reason or text, masked) if handoff else None)
        claims = bool(NOT_FOUND_RE.search(text) or NO_PRICE_SENT_RE.search(text) or re.search(r"\bнет\s+цен|без\s+цен",
                                                                                            text, re.I))
        if (not refuse and not was_handoff and not ctx.list_items and not ctx.kp_url
                and not any(c.get("price") for c in cards) and not answer.get("_legal_only")
                and ((handoff and code_now in ("no_price", "not_in_catalog")) or (not handoff and claims))):
            try:
                alt = await self._priced_named(ctx, masked, qty)
            except Exception as e:  # noqa: BLE001  the guard never breaks the turn
                log.warning("priced-named guard failed: %s", e)
                alt = None
            if alt is not None and alt["state"] in ("priced", "priced_check") and alt.get("offer_id"):
                # wave 14 (R05 item 2): the line scan priced the offer for the slot quantity («16 ядер» = 16 pieces,
                # 3 664 000 ₽); the licence-unit rule runs on this card too, before it is drawn
                try:
                    adds += self._unit_fix(ctx, [alt["offer_id"]])
                except Exception as e:  # noqa: BLE001
                    log.warning("unit fix of the line scan failed: %s", e)
                got = [c for c in (render_card(self.catalog, alt["offer_id"], ctx.picks, None, coupon),) if c]
                if got and got[0].get("price"):
                    cards, card_ids = got, [alt["offer_id"]]
                    handoff, code, ctx.handoff = False, None, None
                    title = str(alt.get("title") or alt.get("name") or "").strip()
                    text = prompts.PRICED_NAMED_TEXT.format(title=title) if title else prompts.PRICED_NAMED_TEXT_PLAIN
                    if alt["state"] == "priced_check":
                        q_ = str((alt.get("row") or {}).get("ask") or "").strip()
                        text = compose.compose(text, [q_[:1].upper() + q_[1:] + ("" if q_.endswith("?") else "?")]) \
                            if q_ else text
                    answer["quick_replies"], quick = [], []
                    quick_extra.append(OPERATOR_BUTTON)
                    state["priced_guard"] = True
                    self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "priced_guard",
                               "offer_id": alt["offer_id"], "was": code_now or "text"})
            elif alt is not None and alt["state"] == "no_price" and handoff and code_now == "not_in_catalog":
                title = alt.get("title") or alt.get("name") or ""
                code, reason = "no_price", f"нет цены: {title}"
                if title:
                    text = prompts.NO_PRICE_LINE_TEXT.format(title=title)
        if self._drop_model_handoff(ctx, answer, cards, code, masked, was_handoff, post_sale, refuse):
            # wave 26 (abmix cust-1-mail-files-50, «нужен MDaemon Standard»): the model called the handoff tool next to
            # priced cards that serve the client, who asked for no person and no special terms: the cards are the
            # answer, the dialog stays open (status reset below), the manager promise goes, the operator button stays
            yield self._code_step(ctx, state, "handoff_dropped", {"code": code or (ctx.handoff or {}).get("code")},
                                  "передача менеджеру снята: клиенту отвечают карточки с ценой", 0)
            handoff, code, ctx.handoff = False, None, None
            text = compose.drop_sentences(text, lambda x: bool(PROMISE_RE.search(x) or HANDOFF_PROMISE_RE.search(
                PH_RE.sub("", x))), keep_if_empty=False) or prompts.CARDS_FOUND_TEXT.format(
                names=", ".join(f"«{c['name']}»" for c in cards[:2]))
            quick_extra.append(OPERATOR_BUTTON)
        elif not cards and self._model_handoff_droppable(ctx, answer, code, masked, was_handoff, post_sale, refuse):
            # wave 27 (final run, cust-2-mdaemon-standard dialog 2): the model handed off «Нужно на 20. Нужно: MDaemon
            # Messaging Server.» after pick_offer = ambiguous (term missing), with NO card. The tools of this turn hold
            # priced lines of the named product: the code serves the turn (one priced pick → its card; else the one
            # missing slot of the tool result; else the named product's priced fit), never a hand-off here
            served = await self._serve_refused_handoff(ctx, masked, qty, coupon)
            if served is not None:
                yield self._code_step(ctx, state, "handoff_refused",
                                      {"code": code or (ctx.handoff or {}).get("code"), "by": served["how"]},
                                      "передача менеджеру отменена: в каталоге есть позиции с ценой", 0)
                handoff, code, ctx.handoff = False, None, None
                cards, card_ids, text = served["cards"], [c["offer_id"] for c in served["cards"]], served["text"]
                answer["quick_replies"], quick = [], list(served["quick"])
                quick_extra.append(OPERATOR_BUTTON)
        if handoff:
            code = code if code in policy.HANDOFF_CODES else reason_code(reason or text, masked)
            if (code == "not_in_catalog" and not ctx.list_items and not product_named(masked, self.vendors())
                    and not (policy._PRODUCT_ASK_RE.search(masked) and not policy.PROCEDURE_RE.search(masked))):
                # batch 2, D: a question with no product in it («как долго счёт будете выставлять?») never gets
                # «такого продукта нет»: the operator answers the question. Wave 16 (R06): the code is the real
                # reason (a question with no answer = low_confidence), never «client_request» the client did not ask;
                # a price question about an unknown name («сколько стоит инферит итмен») stays not_in_catalog
                code, reason = "low_confidence", reason or "вопрос без продукта"
                text = compose.drop_sentences(text, lambda x: bool(NOT_FOUND_RE.search(x) or SUPPLY_RE.search(x)),
                                              keep_if_empty=False)
                state["closing"] = prompts.QUESTION_HANDOFF_TEXT
            if state.get("degraded") and code in (None, "low_confidence", "checker_fallback"):
                code, reason = "model_unavailable", "модель недоступна"
            if (not cards and ctx.handoff is None and not was_handoff and not answer.get("_kbm_conflict")
                    and code in ("model_unavailable", "checker_fallback", "low_confidence", "not_in_catalog")):
                # the three states of a named line (wave 8, item 4): no price → the honest no-price hand-off with the
                # line's name; not in the catalog → the same-class products below; never «не могу подобрать ответ»
                st = await self._line_state(masked)
                if st and st["state"] == "no_price":
                    code, reason = "no_price", f"нет цены: {st['title']}"
                    text = prompts.NO_PRICE_LINE_TEXT.format(title=st["title"])
                elif st and st["state"] in ("not_in_catalog", "outside"):
                    code, reason = "not_in_catalog", reason or "нет в каталоге"
            if (code == "low_confidence" and cards and all(c.get("price") and c.get("total") for c in cards)
                    and ctx.handoff is None and not was_handoff and not answer.get("_reason")
                    and all(oid in ctx.turn_exact for oid in card_ids)):
                # item 8 (r-102654, r-101355): exact priced picks of this turn and no open question: the answer is the
                # offer; the operator stays one button away, no «чтобы не ошибиться» hand-off
                handoff, code = False, None
                text = compose.drop_sentences(text, lambda x: bool(PROMISE_RE.search(x) or HANDOFF_PROMISE_RE.search(x)))
                quick_extra.append(OPERATOR_BUTTON)
            if (code == "no_price" and not cards and re.search(r"артикул\w*[^.?!]{0,40}\b(?:нет|не\s+найден\w*)|"
                                                              r"не\s+наш[её]л\s+(?:такой\s+)?артикул", text, re.I)):
                code = "not_in_catalog"  # item 8 (r-101414): the text says the article is unknown: the code says it too
            if (code == "no_price" and cards and all(c.get("price") for c in cards) and ctx.handoff is None
                    and not was_handoff and not answer.get("_keep_handoff")):
                # the model's flag for an unpriced side line, while the answer shows a priced card that the client can
                # buy now (Windows 10 Pro → Windows 11 Pro): serve here, no hand-off and no manager promise
                handoff, code = False, None
                text = compose.drop_sentences(text, lambda x: bool(PROMISE_RE.search(x) or NO_PRICE_SENT_RE.search(x)))
            if code == "no_price" and not any(c.get("price") for c in cards) and \
                    NO_PRICE_ANY_RE.search(PH_RE.sub("", text)) and self._line_has_prices(ctx, dialog):
                # wave 12 (R04b item 6, record 102168): the line HAS priced offers: «цена по запросу» about it is false;
                # the client's exact position is the manager's (hand-off stays), the closing says it in true words
                text = compose.drop_sentences(text, lambda x: bool(NO_PRICE_ANY_RE.search(PH_RE.sub("", x))),
                                              keep_if_empty=False)
                state["closing"] = prompts.LINE_PRICED_NO_FIT_TEXT
            if code == "not_in_catalog" and not cards and not answer.get("_legal_only"):
                # wave 12 (batch 2 item C, record 102814): the answer's own source or a tool result of this turn
                # names a priced offer of the product: never «такого продукта нет»; the offer is shown
                cited = [str(sid)[6:] for sid in (answer.get("sources") or []) if str(sid).startswith("offer:")]
                ctoks = {t[:5] for t in norm_tokens(masked) if len(t) >= 4 and not t.isdigit()} - \
                    {w[:5] for w in GENERIC_WORDS | GENERIC_LATIN}
                # a priced exact pick of THIS turn whose name shares a product word with the client's message
                cited += [oid for oid in ctx.turn_exact if oid not in cited and ctoks & {
                    t[:5] for t in norm_tokens(str(g(self._offer(oid), "display_name", "name", default="")))
                    if len(t) >= 4}]
                cited = await self._named_edition_swap(ctx, cited, text)
                real = [oid for oid in cited if g(self._offer(oid), "price") not in (None, "", 0, "0")][:2]
                if real:
                    cards = [c for c in (render_card(self.catalog, oid, ctx.picks, None, coupon) for oid in real) if c]
                    text = compose.drop_sentences(text, lambda x: bool(NOT_FOUND_RE.search(x)), keep_if_empty=False)
                    if not text.strip():
                        text = prompts.CARDS_FOUND_TEXT.format(names=", ".join(f"«{c['name']}»" for c in cards))
                    code = "tender" if policy.TENDER_RE.search(masked) else "low_confidence"
                    handoff = code == "tender"
            if handoff and code == "not_in_catalog" and policy.TENDER_RE.search(masked):
                code = "tender"  # batch 2 item C: a later rule that changes the reason wins (tender > not in catalog)
            if answer.get("_legal_only") and code == "not_in_catalog":
                # the product exists but is sold to companies only: never «такого продукта нет»
                state["closing"] = prompts.LEGAL_ONLY_TEXT
                text = compose.drop_sentences(text, lambda x: bool(NOT_FOUND_RE.search(x) or SUPPLY_RE.search(x)),
                                              keep_if_empty=False)
            elif code == "not_in_catalog" and not cards and not was_handoff:
                # a known outside product (Tableau): the catalog's priced lines of the same class, honestly labelled,
                # and the operator offer in the same answer instead of a hand-off at once (wave 7, item 20)
                same = await self._outside_cards(ctx, masked, qty)
                if same is not None:
                    card_ids, outside_text = same
                    adds += self._unit_fix(ctx, card_ids)  # a server licence is never × the client's users
                    cards = [c for c in (render_card(self.catalog, oid, ctx.picks, None, coupon) for oid in card_ids)
                             if c]
                    text = outside_text
                    cards, card_ids, text, _c = self._drop_outliers(cards, card_ids, text, answer, adds,
                                                                    handoff_if_empty=False)
                    if not cards:  # only absurd class-mates: the plain fact, the operator button (no cards)
                        text = (compose.split(outside_text) or [compose.Sent(outside_text, 0, False)])[0].text
                        adds[:] = [a for a in adds if a != prompts.ONE_VARIANT_TEXT]
                    answer["quick_replies"], quick = [], []  # the model's buttons belonged to its own text
                    state["outside_product"] = True
                    # wave 12 (R04b item 5, the owner's kick-off rule): a vendor outside the catalog goes to the
                    # manager at once («мы с вами свяжемся и сформируем КП»); the class-mates stay as a side option
                    handoff, code = True, "not_in_catalog"
                    sents = compose.split(text)
                    text = compose.join([x for x in sents if "Передал запрос" not in x.text]) or text
                    state["closing"] = prompts.OUTSIDE_HANDOFF_LINE
            if code == "not_in_catalog" and not answer.get("_legal_only") and not state.get("outside_product"):
                # a made-up product: a vendor of the catalog with no such product (the manager prepares the КП),
                # or an unknown vendor (no hand-off, no supply promise: the operator is offered)
                text, extra, keep = self._made_up(ctx, masked, text)
                adds += extra
                if isinstance(keep, tuple):  # an unknown vendor: the operator line, no КП promise
                    state["closing"], keep = keep[1], True
                    state["skip_like"] = prompts.HANDOFF_TEXTS["not_in_catalog"]
                elif keep and extra:
                    state["closing"] = prompts.VENDOR_HANDOFF_LINE  # the vendor line replaces «такого продукта нет»
                if cards and ctx.handoff is None:
                    keep = False  # real close cards serve the client here: no hand-off next to them
                    state.pop("closing", None)
                if not keep:
                    handoff, code = False, None
                    quick_extra.append(OPERATOR_BUTTON)
                    answer["confidence"] = "low"
                    state["no_offer_line"] = True
            if handoff:
                # the shop owner's wording per reason code; the model's own manager promises give way to it
                text = drop_promises(text)
                override = state.pop("closing", None)
                closing = override or prompts.HANDOFF_TEXTS.get(code) or prompts.HANDOFF_ADD_TEXT
                if code == "special_terms" and not override and self._said_before(
                        dialog_id, prompts.HANDOFF_TEXTS["special_terms"].split(":")[0]):
                    # wave 17 (R06 item 6): the rule line was said in an earlier turn (and the compose step drops a
                    # repeat): the hand-off names the ask and says that a manager contacts the client
                    closing = prompts.SPECIAL_TERMS_ASKED_TEXT.format(what=special_what(masked))
                if code == "no_price" and not override and NO_PRICE_ANY_RE.search(PH_RE.sub("", text)):
                    # item 8: the text already says «цена по запросу»: the closing does not say it again
                    closing = prompts.NO_PRICE_SHORT_CLOSING
                if override and code == "not_in_catalog":
                    state["skip_like"] = prompts.HANDOFF_TEXTS["not_in_catalog"]
        # an unknown vendor next to close real cards (no hand-off): the plain fact first («такого вендора нет»)
        if (not handoff and not refuse and cards and code is None and not NOT_FOUND_RE.search(text)
                and not state.get("need_first") and self._unknown_brand(masked, ctx)):
            text = compose.compose(prompts.UNKNOWN_VENDOR_HEAD, [text])
        # the client named a platform and a card has no platform data: one line, once per dialog
        if (cards and not handoff and not slots_now.get("platform_note")
                and any(c["offer_id"] in ctx.platform_unknown for c in cards)):
            adds.append(prompts.PLATFORM_UNKNOWN_TEXT)
            slot_upd["platform_note"] = True

        # «как купить / как оплатить»: the short steps of the knowledge base, with the source
        sources = list(answer["sources"])
        if (not handoff and not refuse and HOW_BUY_RE.search(masked)
                and not any(str(s).startswith(("kb:", "kbm:", "card:")) for s in sources)):
            step = self._how_to_buy(ctx, masked)
            if step:
                adds.append(prompts.HOW_TO_BUY_PREFIX + how_to_body(step[1]))
                sources.append(step[0])
        if answer.get("_operator_button") and not handoff:
            quick_extra.append(OPERATOR_BUTTON)
        if not handoff and not refuse and KEY_MISSING_RE.search(masked):
            quick_extra.append(OPERATOR_BUTTON)  # a paid order with no key: the operator is one click away

        # confidence of the turn from the signals the loop has; low = offer the operator, never a silent hand-off
        signals = [s for s, on in (("checker_retry", state.get("checker_fail", 0) > 0),
                                   ("search_empty", ctx.search_empty > 0 and not cards),
                                   ("kb_miss", ctx.kb_miss and not ctx.kb_found),
                                   ("bad_picks", ctx.n_bad >= 2),
                                   ("page_miss", ctx.page_miss and not cards)) if on]
        has_kb = any(str(s).startswith(("kb:", "kbm:", "card:")) for s in sources)
        is_q = not cards and "?" in text
        level = policy.confidence(signals, answer.get("confidence"), has_cards=bool(cards), is_question=is_q,
                                  handoff=handoff, has_kb_source=has_kb)
        if refuse:
            level = "high"
        button = OPERATOR_BUTTON_EN if en else OPERATOR_BUTTON
        if level == "low" and not handoff and not refuse:
            if "?" not in text and not state.get("no_offer_line") and not was_handoff and not state.get("outside_product"):
                # a useful question stays the last line; the button is enough next to it
                closing = prompts.OPERATOR_OFFER_EN if en else prompts.OPERATOR_OFFER
            if not was_handoff:
                quick_extra.append(OPERATOR_BUTTON)
        # wave 11, item 5: an option «не указано» / «не определено» / «unknown» never reaches a button or a question
        quick = [x for x in quick if not NONE_OPTION_RE.fullmatch(str(x or "").strip())]
        text = NONE_IN_Q_RE.sub("", text)
        if state.get("path") == "fast_aftersale":
            quick_extra.append(OPERATOR_BUTTON)  # wave 15: the instruction first, the operator one click away
        if not handoff:
            quick = list(dict.fromkeys(quick + [button if q == OPERATOR_BUTTON else q for q in quick_extra]))[:5]
        else:
            quick = []  # a hand-off answer asks nothing: no value buttons, no operator button
        closing_like = [*(t for t in prompts.HANDOFF_TEXTS.values() if t != state.get("skip_like")),
                        prompts.OPERATOR_OFFER, prompts.OPERATOR_OFFER_EN,
                        prompts.HANDOFF_ADD_TEXT, prompts.DISCOUNT_OPERATOR_TEXT, prompts.DEFER_OPERATOR_TEXT]
        text = compose.compose(text, adds, closing=closing,
                               closing_like=closing_like if closing else ()) or text
        if not ask:  # a «скидку больше 5 %» line with no discount ask is a stray line (wave 7, item 11)
            text = compose.drop_sentences(text, lambda x: bool(STRAY_DISCOUNT_RE.search(x)), keep_if_empty=True)
        if not refuse and REFUSAL_HEAD_RE.search(text) and (cards or handoff):
            # wave 17 (R06 item 7): the off-topic refusal is never the answer to a product or price question
            cut = compose.drop_sentences(text, lambda x: bool(REFUSAL_HEAD_RE.search(x)), keep_if_empty=False)
            if cut.strip():
                text = cut
        if handoff and not refuse:  # a question next to a hand-off: the hand-off wins, the manager asks
            text = compose.drop_sentences(text, lambda x: x.rstrip().endswith("?"), keep_if_empty=True)
        if cards and not handoff and not refuse:
            text = self._names_match_cards(text, cards, ctx)
            text = self._pack_claims(text, cards, masked)
            over = self._over_budget(cards, self._real_budget(dialog_id, ctx,
                                                              slot_upd.get("budget") or slots_now.get("budget")))
            self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "budget_line", "over": over,
                       "budget": slot_upd.get("budget") or slots_now.get("budget")})
            if over:
                text = compose.compose(text, over)
                adds += over  # wave 11, item 6: the compare block keeps code lines (protect), so the budget line stays
        if cards and not handoff and not refuse:
            text = self._no_contradiction(text, cards, unknown_ok=bool(state.get("outside_product"))
                                          or self._unknown_brand(masked, ctx))
        # (after _no_contradiction, which drops «нет» next to priced cards) a known vendor, a product word the catalog does not hold, and close real cards (wave 9, «Kaspersky Quantum
        # Shield» answered with KES cards and no word that Quantum Shield is absent): the plain fact first
        if (not handoff and not refuse and cards and not NOT_FOUND_RE.search(text) and not ctx.list_items
                and not state.get("need_first") and not self._unknown_brand(masked, ctx)):
            self._second_product_scan(masked, ctx, cards)  # wave 16: the feed scan runs before any absence sentence
            second = self._second_product_line(ctx, cards)
            if second:
                text = compose.compose(text, [second])
            miss = self._missing_words(masked, ctx)
            if miss and len(miss) < len(self._latin_words(masked)):  # the vendor word is known, the product word not
                head = (absent_text(" ".join(miss), prompts.PRODUCT_ABSENT_CLOSE_TEXT) if absent_name(" ".join(miss))
                        else prompts.POSITION_NOT_IN_CATALOG_TEXT + " Ниже близкие по задаче позиции из каталога.")
                text = compose.compose(head, [text])
        text = self._registry_words(text, [ctx.seen.sources.get(s) or {} for s in sources], cards)
        if cards and not handoff and not refuse and not NOT_FOUND_RE.search(text) and not state.get("need_first"):
            # (wave 28: «Exchange 2019» in a need dialog's slot answer is the client's own server, not a version asked)
            years = [y for y in VERSION_YEAR_RE.findall(masked)
                     if not any(y in str(c.get("name") or "") for c in cards)]
            if years:  # wave 9 (c-version-2027): the client's version is absent, the cards are the nearest ones
                text = compose.compose(prompts.VERSION_ABSENT_TEXT.format(ver=years[0]), [text])
        # one wording for an absent product («… в каталоге не найден» → «… в каталоге нет»), as the owner reads it
        text = NOT_FOUND_WORDING_RE.sub("в каталоге нет", text)
        # an ask written as an order («Подскажите, какой продукт нужен.»): the client must see a question
        if not cards and not handoff and not refuse and "?" not in text:
            last = (compose.split(text) or [None])[-1]
            if (last is not None and ASK_SENT_RE.match(last.text) and last.text.endswith(".")
                    and re.search(r"\b(?:как\w*|сколько|что|чем|ли|когда|где|котор\w*|нужн\w*)\b", last.text, re.I)
                    and not re.search(r"менеджер|по\s+адресу|на\s+почт|в\s+поддержк|«[^»]+»\.$", last.text, re.I)):
                # an ask written as an order («Подскажите, какой продукт нужен.») ends with «?»; an instruction
                # («Напишите менеджеру по адресу из блока «Вопросы по заказу».») never gets a stray «?» (item 7d)
                text = text[: text.rfind(last.text)] + last.text[:-1] + "?"
        if not refuse:
            text = self._no_third_person(text, cards)
        # value buttons answer a question: the answer ends with that question (wave 8, item 7b)
        if (not handoff and not refuse and not text.rstrip().endswith("?") and not closing
                and ("?" in text or any(q not in (OPERATOR_BUTTON, OPERATOR_BUTTON_EN) for q in quick))):
            text = self._end_with_question(text, ctx, quick)
        if len(cards) == 1 and not handoff and not refuse:
            # wave 11: one card is not a choice between variants («Какой вариант вам подходит?» next to one card)
            text = ONE_CARD_CHOICE_RE.sub(prompts.CODE_VARIANT_ONE_ASK, text)
        made = self._kp_made(dialog_id) if not refuse else None
        if not refuse and (ctx.kp_url or (made is not None and {c["offer_id"] for c in cards} <= made)):
            # wave 16 (R06 A3): the КП of this dialog exists: no «Оформить черновик КП?» after it
            text = compose.drop_sentences(text, lambda x: bool(KP_OFFER_ASK_RE.search(x)), keep_if_empty=True)
            quick = [q for q in quick if not KP_OFFER_ASK_RE.search(str(q))]
        for c in cards:  # one plain line per card on why it fits, by code (wave 8, item 10)
            c["why"] = self._card_why(ctx, c, cards)
        # wave 16 (R06 R3, R4): a substitute card for a product the catalog does not hold needs a reason line and the
        # client's licence kind (a renewal is never a new purchase); else no card: the plain absence + the manager
        if cards and not handoff and not refuse and not ctx.list_items and not ANALOG_RE.search(masked):
            bad = self._bad_substitutes(masked, ctx, cards, dialog_id)
            if bad:
                cards = [c for c in cards if c["offer_id"] not in bad]
                card_ids = [c for c in card_ids if c not in bad]
                self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "substitute_guard",
                           "dropped": sorted(bad)})
                if not cards:
                    what = " ".join(self._missing_words(masked, ctx)) or "этого продукта"
                    text = compose.compose(absent_text(what),
                                           [prompts.SUBSTITUTE_HANDOFF_TEXT])
                    handoff, code, quick = True, "not_in_catalog", []
                    answer["_reason"] = reason = f"нет в каталоге: {what}"
                else:
                    text = strip_priced_sentences(text, bad)
        if cards and ctx.bundles:
            slot_upd["bundles"] = [b["ids"] for b in ctx.bundles if all(x in {c["offer_id"] for c in cards}
                                                                         for x in b["ids"])] or \
                slots_now.get("bundles") or []

        if not cards and not slots_now.get("proposed") and "?" in text:
            slot_upd["questions_asked"] = int(slots_now.get("questions_asked", 0)) + 1
        if cards:
            slot_upd["proposed"] = True
            slot_upd["chosen_offers"] = [c["offer_id"] for c in cards]
            # the ORDER of the last real proposal: «первый / второй вариант» resolves against it by code. An analog or
            # side answer keeps it (its cards are «side_offers»); a КП turn and a one-card answer do not replace it.
            ids = [c["offer_id"] for c in cards]
            if ANALOG_RE.search(masked):
                slot_upd["side_offers"] = ids
            elif len(ids) >= 2 and not ctx.kp_offer_ids and not handoff:
                slot_upd["proposal"] = ids
        # 2 or 3 variants of a selection: ONE compare block by code from catalog facts (the text does not repeat it)
        compare = None
        if (cards and not handoff and not refuse and not ctx.kp_offer_ids and not ctx.list_items and not post_sale
                and 2 <= len(cards) <= 4 and not ANALOG_RE.search(masked) and not state.get("outside_product")
                and sum(1 for c in cards if c.get("total")) >= 2 and env_on("COMPARE_BLOCK")):
            try:
                compare = render_compare(self.catalog, cards, ctx.picks, ctx.cover_needs, ctx.missing_needs,
                                         ctx.bundles, qty)
            except Exception as e:  # noqa: BLE001  the cards stay; only the block is lost
                log.warning("compare block failed: %s", e)
            if compare is not None:
                text = compose.short_for_compare(text, protect=[*adds, closing])
        # batch 2, D: the last text checks (masking placeholders, «Он свяжется» with no subject, a card reference
        # with no card, a technical «карточка не открылась»)
        # wave 11, item 0: a card whose quantity is outside its own offer's band is never rendered: re-priced by code
        # for the client's quantity when that fits the band, else dropped (replay w10: 324024, 455668 at quantity 1)
        if cards and not refuse:
            cards = self._band_check(ctx, cards, qty, coupon, dialog_id, state)
        # wave 11, item 1: every amount and count in the text comes from a card of THIS answer; a card pointer
        # («цена со скидкой показана в карточке») only next to a card
        if not refuse:
            from app.agent import sums  # noqa: PLC0415
            before_money = text
            text = sums.drop_card_pointers(sums.clean_money(text, cards), has_cards=bool(cards))
            if compose.vat_violations(text):
                # wave 12 (batch 2 item D): the only source of a VAT statement is the KB entry price_vat
                try:
                    ent = getattr(self.kb, "entry", None)
                    vat = (ent("price_vat") or {}).get("answer") if callable(ent) else None
                except Exception:  # noqa: BLE001
                    vat = None
                text = compose.cut_vat(text, vat)
            if text != before_money:
                self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "money_guard",
                           "cut": before_money[:300]})
            if not text.strip():
                text = (prompts.CARD_NAMES_TEXT.format(names=", ".join(f"«{c['name']}»" for c in cards[:2]))
                        if cards else before_money)
            if cards and not handoff:
                text = self._term_honesty(text, cards, masked, dialog_id)
        if not refuse:  # wave 11, item 4: never ask «Вам нужна платформа?» after «у нас 1С ещё нет»
            from app.agent import deps as depsmod  # noqa: PLC0415
            text = depsmod.drop_answered_base_question(text, " ".join(self._client_msgs(dialog_id) + [masked])) or text
        text = compose.unmask(text)
        if not refuse:  # wave 11, item 6: list numbers, one hand-off sentence, no HTML entities
            text = compose.one_handoff(compose.fix_list_numbers(compose.unescape(text)))
        text = compose.fix_orphan_subject(text)
        text = compose.drop_card_ref(text, has_cards=bool(cards))
        text = drop_card_failure(text)
        text = compose.scrub_fragments(text)  # wave 14: no stray greeting or numbered fragment inside the answer
        if not refuse:  # wave 16 (R06 C2): «Два варианта: 1.» never ends with a cut list
            text = compose.fix_variant_list(text, [str(c.get("name") or "") for c in cards if c.get("name")])
        text = self._cut_unsearched_absence(text, ctx, answer, state)
        merged_slots = self.store.update_slots(dialog_id, slot_upd)
        self.store.save_seen(dialog_id, ctx.seen)
        self.store.save_picks(dialog_id, ctx.picks)
        status = self.store.get(dialog_id)["status"]
        shown = shown_offer_ids(self.store, dialog_id) | {c["offer_id"] for c in cards}
        if handoff and status == "handoff" and policy.code_wins(code, self.store.get(dialog_id).get("handoff_code")):
            # wave 12 (batch 2 item C): a later rule changes the reason: «тендер» wins over «нет в каталоге»
            self.store.set_status(dialog_id, "handoff", reason=reason or policy.HANDOFF_LABELS.get(code or "", ""),
                                  code=code)
        if handoff and status != "handoff":
            reason = reason or policy.HANDOFF_LABELS.get(code or "", "")
            self._handoff_to_queue(dialog_id, code, reason, handoff_summary(
                merged_slots, ctx.picks, reason, "", masked, ctx.seen, shown, code=code,
                client_msgs=self._client_msgs(dialog_id), kp=dialog_kp(self.store, dialog_id)), was_handoff)
        elif handoff and not was_handoff:  # the handoff tool set the status in this turn: the notice goes now
            row = self.store.get(dialog_id)
            # the summary again, now that the cards of this answer are known («Предложено» = shown cards only)
            summ = handoff_summary(merged_slots, ctx.picks, (ctx.handoff or {}).get("reason") or reason or
                                   row.get("handoff_reason") or "", (ctx.handoff or {}).get("model_summary") or "",
                                   masked, ctx.seen, shown, code=code if code in policy.HANDOFF_CODES else None,
                                   client_msgs=self._client_msgs(dialog_id), kp=dialog_kp(self.store, dialog_id))
            self.store.set_status(dialog_id, "handoff", summary=summ, code=code if code in policy.HANDOFF_CODES else None)
            row = self.store.get(dialog_id)
            self._notify(dialog_id, row.get("handoff_code") or "low_confidence", summ)
        elif not handoff and status == "handoff" and not was_handoff:
            self.store.set_status(dialog_id, "open")
        if handoff:
            code = self.store.get(dialog_id).get("handoff_code") or code
        if state.get("degraded") or (handoff and code in ("checker_fallback", "model_unavailable", "low_confidence")):
            level = "low"  # an answer by code, or a hand-off because no checked model answer exists
            self.store.set_confidence(dialog_id, level)
        notice = self._notice(dialog_id, lang)
        outcome = answer.get("_outcome") or (
            "handoff" if handoff else "offer" if cards else
            "kb" if any(str(s).startswith(("kb:", "kbm:", "card:")) for s in sources) else "clarify")
        self.store.set_outcome(dialog_id, outcome)
        self.store.set_confidence(dialog_id, level)
        out = {"text": text, "cards": cards, "quick_replies": quick,
               "sources": render_sources(ctx.seen, sources), "handoff": handoff,
               "kp_url": ctx.kp_url, "confidence": level, "notice": notice}
        if handoff:
            out["handoff_code"] = code
        if compare is not None:
            out["compare"] = compare
        if coupon:
            out["coupon"] = {"code": coupon, "percent": int(policy.COUPON_PERCENT)}
        path = state.get("path") or ("one_call" if usage["calls"] == 1 else "multi" if usage["calls"] > 1
                                     else "no_model")
        streamed = state.get("streamed", "")
        if streamed:
            # the widget replaces the streamed text with `text`; true = the final check changed what was streamed
            out["stream_replaced"] = not " ".join(text.split()).startswith(" ".join(streamed.split()))
        meta = {"cards": [c["offer_id"] for c in cards], "sources": sources,
                "quick_replies": quick, "kp_url": ctx.kp_url, "handoff": handoff, "outcome": outcome,
                "confidence": level, "confidence_signals": signals, "handoff_code": code if handoff else None,
                "path": path, "prefetch": state.get("prefetch", []), "retries": state.get("retries", 0),
                "repaired": state.get("repaired", 0), "calls": int(usage.get("calls", 0))}
        if state.get("degraded"):
            meta["degraded"] = True
        if self.mode == "assist":
            self.store.set_draft(dialog_id, {**out, "meta": meta})
            out = {"text": prompts.ASSIST_TEXT, "cards": [], "quick_replies": [], "sources": [],
                   "handoff": False, "kp_url": None, "pending": True}
        else:
            self.store.add_message(dialog_id, "assistant", text, meta={**meta, "rendered": out})
        ms = int((time.monotonic() - t0) * 1000)
        self.store.touch(dialog_id, add_ms=ms)
        self.store.add_usage(dialog_id, usage["calls"], usage["tokens_in"], usage["tokens_out"], usage["cost_rub"],
                             usage["tokens_cached"])
        state["usage_saved"] = True
        yield Event("answer", out)
        yield Event("done", {"dialog_id": dialog_id, **self._key_out(state, dialog_id),
                             "usage": {**usage, "cost_rub": round(usage["cost_rub"], 5)},
                             "ms": ms, "path": path, "prefetch": state.get("prefetch", []),
                             "retries": state.get("retries", 0), "repaired": state.get("repaired", 0),
                             **({"degraded": True} if state.get("degraded") else {})})

    # wave 26: hand-off codes of the «could not serve» kind; special terms, an unpriced asked row, a tender, an
    # after-sale case, a model outage and every hand-off that code decided keep the hand-off
    MODEL_HANDOFF_DROP_CODES = (None, "", "not_in_catalog", "low_confidence", "client_request")

    def _drop_model_handoff(self, ctx: ToolContext, answer: dict, cards: list[dict], code: str | None, masked: str,
                            was_handoff: bool, post_sale: bool, refuse: bool) -> bool:
        """True when the hand-off of this turn came from the model's handoff tool and the priced cards of the answer
        serve the client: (1) a priced card with a total; (2) no operator, special-terms, tender, documents or
        after-sale ask and no question in the client's message; (3) a «could not serve» code."""
        if not any(c.get("price") and c.get("total") for c in cards):
            return False
        return self._model_handoff_droppable(ctx, answer, code, masked, was_handoff, post_sale, refuse)

    def _model_handoff_droppable(self, ctx: ToolContext, answer: dict, code: str | None, masked: str,
                                 was_handoff: bool, post_sale: bool, refuse: bool) -> bool:
        """The shared conditions of waves 26-27: the hand-off came from the model's handoff tool with a «could not
        serve» code, and the client's message is a slot answer or a product request (no operator, special-terms,
        tender, documents or after-sale ask, no question)."""
        if ctx.handoff is None or was_handoff or refuse or post_sale:
            return False
        if answer.get("_code") or answer.get("_keep_handoff") or ctx.list_items or ctx.kp_url:
            return False  # a hand-off that code decided (policy, specification table, КП rows) stays
        model_code = ctx.handoff.get("code") if isinstance(ctx.handoff, dict) else None
        if code not in self.MODEL_HANDOFF_DROP_CODES or model_code not in self.MODEL_HANDOFF_DROP_CODES:
            return False
        if ("?" in masked or wants_operator(masked) or discount_ask(masked) or policy.TENDER_RE.search(masked)
                or policy.DOCS_RE.search(masked) or aftersale.topic(masked)):
            return False
        return True

    async def _serve_refused_handoff(self, ctx: ToolContext, masked: str, qty: Any, coupon: Any) -> dict | None:
        """Wave 27: what the code can show instead of a model hand-off with no card, when the tools of this turn hold
        priced lines of the product the client named. None: nothing priced is known, the hand-off stays."""
        def priced(oid: Any) -> bool:
            return g(self._offer(str(oid)), "price") not in (None, "", 0, "0")

        exact = [o for o in dict.fromkeys(ctx.turn_exact) if priced(o)]
        if len(exact) == 1:  # (1) one priced pick of this turn for the client's slots
            got = [c for c in (render_card(self.catalog, exact[0], ctx.picks, None, coupon),) if c and c.get("price")]
            if got:
                return {"how": "card", "cards": got, "quick": [],
                        "text": prompts.CARDS_FOUND_TEXT.format(names=f"«{got[0]['name']}»")}
        sp = ctx.split or {}
        cands = [str(o) for o in sp.get("candidates") or [] if priced(o)]
        if cands and sp.get("slot") in prompts.SLOT_QUESTIONS and sp.get("values"):
            # (2) pick_offer of this turn found priced offers of the client's line and names the one missing slot
            line = self.catalog.get_line(g(self._offer(cands[0]), "line_id")) if hasattr(self.catalog, "get_line") \
                else None
            title = str(g(as_dict(line) if line is not None else {}, "title", default="") or "").strip()
            q = prompts.SLOT_QUESTIONS[sp["slot"]]
            return {"how": "slot", "cards": [], "quick": [slot_label(sp["slot"], v) for v in sp["values"]][:4],
                    "text": prompts.CODE_LINE_ASK_TEXT.format(title=title, q=q) if title else q}
        try:  # (3) the named product's priced fit over its whole line
            alt = await self._priced_named(ctx, masked, qty)
        except Exception as e:  # noqa: BLE001  the hand-off stays
            log.warning("refused hand-off line scan failed: %s", e)
            return None
        if alt is not None and alt["state"] in ("priced", "priced_check") and alt.get("offer_id"):
            got = [c for c in (render_card(self.catalog, alt["offer_id"], ctx.picks, None, coupon),) if c]
            if got and got[0].get("price"):
                title = str(alt.get("title") or alt.get("name") or got[0]["name"]).strip()
                ask = str((alt.get("row") or {}).get("ask") or "").strip()
                text = prompts.PRICED_NAMED_TEXT.format(title=title)
                if alt["state"] == "priced_check" and ask:
                    text = compose.compose(text, [ask[:1].upper() + ask[1:] + ("" if ask.endswith("?") else "?")])
                return {"how": "line", "cards": got, "quick": [], "text": text}
        return None

    def _dependencies(self, ctx: ToolContext, masked: str, card_ids: list[str], state: dict) -> list[str]:
        """Wave 11, item 4: a dependent part (1С client licences, a MDaemon add-on) and the client lacks the base:
        the base supply is the first row of ONE variant with the summed total; a rule with no base offer gives its
        line; a free console the client asks about gives its line."""
        from app.agent import deps  # noqa: PLC0415
        dialog_text = " ".join(self._client_msgs(ctx.dialog_id) + [masked])
        out = list(card_ids)
        lines: list[str] = []
        fn = getattr(self.catalog, "line_offers", None)

        def offers_of(off: Any) -> list[Any]:
            res: list[Any] = []
            if not callable(fn):
                return res
            lids = [str(g(off, "line_id") or "")]
            key = deps.one_c_key(str(g(off, "display_name", "name", default=""))) or (
                "MDaemon Messaging Server" if deps.MDAEMON_ADDON_RE.search(str(g(off, "display_name", "name",
                                                                                  default=""))) else None)
            queries = [key, f"1С: Предприятие 8 {key}"] if key and not key.startswith("MDaemon") else [key]
            for qy in [x for x in queries if x]:
                try:
                    lids += [str(g(as_dict(h), "line_id")) for h in self.catalog.search_lines(qy, limit=6) or []]
                except Exception:  # noqa: BLE001
                    pass
            for lid in dict.fromkeys(x for x in lids if x):
                try:
                    res += [as_dict(x) for x in fn(lid) or []]
                except Exception:  # noqa: BLE001
                    continue
            return res
        for oid in list(card_ids):
            try:
                d = deps.find(self._offer(oid), dialog_text, offers_of)
            except Exception as e:  # noqa: BLE001  the rule table never breaks the turn
                log.warning("dependency rule failed: %s", e)
                d = None
            if d is None:
                continue
            if d.base_id and d.base_id not in out:
                pr = price_offer(self.catalog, d.base_id, 1)
                if g(pr, "status") == "exact" and g(pr, "total") is not None and (ctx.picks.get(oid) or {}).get("total"):
                    b = as_dict(g(pr, "offer")) or self._offer(d.base_id)
                    ctx.picks[d.base_id] = {"quantity": g(pr, "quantity") or 1, "unit_price": str(g(pr, "unit_price")),
                                            "total": str(Decimal(str(g(pr, "total"))).quantize(Decimal("0.01"))),
                                            "covers": g(pr, "covers"), "unit": g(b, "price_unit"),
                                            "name": g(b, "display_name", "name")}
                    ctx.seen.add_offer(d.base_id, name=g(b, "display_name", "name"))
                    out.insert(out.index(oid), d.base_id)
                    total = Decimal(ctx.picks[d.base_id]["total"]) + Decimal(str(ctx.picks[oid]["total"]))
                    ctx.bundles.append({"ids": [d.base_id, oid], "total": str(total), "covers": []})
                    lines.append(prompts.DEP_BUNDLE_TEXT.format(
                        base=g(b, "display_name", "name"), dep=g(self._offer(oid), "display_name", "name"),
                        total=_money(total)))
                    self._log({"dialog_id": ctx.dialog_id, "tool": "dependency", "rule": d.rule, "base": d.base_id,
                               "part": oid})
                    continue
            if d.line and d.line not in lines:
                lines.append(d.line)
        names = [str(g(self._offer(o), "display_name", "name", default="")) for o in out]
        cl = deps.console_line(masked, names)
        if cl:
            lines.append(cl)
        if lines:
            state.setdefault("adds", []).extend(lines)
        return out

    def _private_only(self, oid: str) -> bool:
        """The feed sells this offer to private persons only (buyer «private», «Пользователь: Физлицо» alone): never a
        card for an organisation (wave 11, record 101836: Dr.Web Security Space packs for a school)."""
        o = self._offer(oid)
        types = list(g(o, "client_types", default=[]) or [])
        return str(g(o, "buyer", default="") or "") == "private" or types == ["Физлицо"]

    def catalog_has_code(self, code: str) -> bool:
        """The feed holds this article (an exact lookup)."""
        fn = getattr(self.catalog, "lookup", None)
        if not callable(fn):
            return True
        try:
            res = fn([code])
        except Exception:  # noqa: BLE001
            return True
        return any(str(g(as_dict(r), "status", default="")) not in ("not_found", "") for r in res or [])

    @staticmethod
    def _out_of_band(o: Any, q: Any) -> bool:
        """The quantity of a per-unit card is outside the offer's own band (band_from..band_to, qty_min..qty_max)."""
        try:
            q = int(q)
        except (TypeError, ValueError):
            return False
        if g(o, "price_unit") == "per_pack":
            return False
        lo = g(o, "qty_min") if g(o, "qty_min") not in (None, "") else g(o, "band_from")
        hi = g(o, "qty_max") if g(o, "qty_max") not in (None, "") else g(o, "band_to")
        try:
            return (lo not in (None, "") and q < int(lo)) or (hi not in (None, "") and q > int(hi))
        except (TypeError, ValueError):
            return False

    def _band_check(self, ctx: ToolContext, cards: list[dict], qty: Any, coupon: Any, dialog_id: str,
                    state: dict) -> list[dict]:
        out: list[dict] = []
        for c in cards:
            o = self._offer(c["offer_id"])
            if not c.get("price") or not self._out_of_band(o, c.get("quantity")):
                out.append(c)
                continue
            fixed = None
            for q in dict.fromkeys(x for x in (qty, g(o, "qty_min"), g(o, "band_from")) if x not in (None, "")):
                if self._out_of_band(o, q):
                    continue
                pr = price_offer(self.catalog, c["offer_id"], int(q))
                if g(pr, "status") == "exact" and g(pr, "total") is not None and str(q) == str(qty or q):
                    ctx.picks[c["offer_id"]] = {**(ctx.picks.get(c["offer_id"]) or {}), "quantity": g(pr, "quantity"),
                                                "covers": g(pr, "covers"), "unit_price": str(g(pr, "unit_price")),
                                                "total": str(Decimal(str(g(pr, "total"))).quantize(Decimal("0.01")))}
                    fixed = render_card(self.catalog, c["offer_id"], ctx.picks, None, coupon)
                    break
            self._log({"dialog_id": dialog_id, "turn": state.get("turn_no"), "tool": "band_check",
                       "offer_id": c["offer_id"], "quantity": c.get("quantity"), "fixed": bool(fixed)})
            if fixed:
                out.append(fixed)
        return out

    def _class_mates(self, ctx: ToolContext, line: dict, qty: Any) -> tuple[list[str], str]:
        """Up to 2 priced offers of the same software class as a catalog line with no price (outside.yaml classes:
        title_rx on the title, cat_rx on the category path), each priced by code for the client's quantity."""
        fn = getattr(self.catalog, "class_lines", None)
        if not callable(fn):
            return [], ""
        try:
            from app.catalog.outside import cat_rx, class_rx, exclude_rx, load_outside  # noqa: PLC0415
            title = str(line.get("title") or "")
            path = str(line.get("category_path") or "")
            cid = next((k for k in load_outside()["classes"] if class_rx(k).search(title)
                        and (cat_rx(k) is None or cat_rx(k).search(path))
                        and not (exclude_rx(k) is not None and exclude_rx(k).search(title))), None)
            if cid is None:
                return [], ""
            q = int(qty) if str(qty or "").isdigit() else None
            hits = fn(cid, quantity=q, limit=4)
        except Exception as e:  # noqa: BLE001  optional
            log.info("class mates failed: %s", e)
            return [], ""
        out: list[str] = []
        for h in hits or []:
            h = as_dict(h)
            if str(g(h, "line_id")) == str(line.get("line_id")) or len(out) >= 2:
                continue
            oid = g(h, "offer_for_quantity") or g(h, "cheapest_offer_id")
            if not oid:
                continue
            pr = price_offer(self.catalog, str(oid), q)
            if g(pr, "status") != "exact" or g(pr, "total") is None:
                continue
            d = as_dict(g(pr, "offer")) or self._offer(str(oid))
            ctx.picks[str(oid)] = {"quantity": g(pr, "quantity"), "unit_price": str(g(pr, "unit_price")),
                                   "total": str(Decimal(str(g(pr, "total"))).quantize(Decimal("0.01"))),
                                   "covers": g(pr, "covers"), "unit": g(d, "price_unit"),
                                   "name": g(d, "display_name", "name")}
            ctx.seen.add_offer(str(oid), name=g(d, "display_name", "name"))
            out.append(str(oid))
        from app.catalog.outside import load_outside  # noqa: PLC0415
        return out, str(load_outside()["classes"][cid].get("title") or "") if out else ""

    def _term_honesty(self, text: str, cards: list[dict], masked: str, dialog_id: str) -> str:
        """Wave 11, items 4 and 9: the term in the text comes from the offers of the cards, and a term the client
        named that the line lacks is said in the first sentence."""
        from app.agent import sums  # noqa: PLC0415
        terms: list[int | None] = []
        for c in cards:
            t = g(self._offer(c["offer_id"]), "term_months")
            try:
                terms.append(int(t) if t not in (None, "") else None)
            except (TypeError, ValueError):
                terms.append(None)
        out = sums.clean_terms(text, terms)
        try:
            want = codeflow.client_facts(masked).get("term_months")
            if want is None:
                want = codeflow.client_facts(" ".join(self._client_msgs(dialog_id))).get("term_months")
        except Exception:  # noqa: BLE001
            want = None
        if want is None or want in terms:
            return out
        line_terms: list[int | None] = []
        fn = getattr(self.catalog, "line_offers", None)
        for lid in dict.fromkeys(str(g(self._offer(c["offer_id"]), "line_id") or "") for c in cards):
            if not lid or not callable(fn):
                continue
            try:
                for o in fn(lid):
                    o = as_dict(o)
                    if g(o, "price") not in (None, "", 0, "0"):
                        t = g(o, "term_months")
                        line_terms.append(int(t) if t not in (None, "") else None)
            except Exception:  # noqa: BLE001
                continue
        head = sums.term_absent_line(int(want), terms, line_terms or terms)
        if head and not compose.near_dup(head, (compose.split(out) or [compose.Sent("", 0, False)])[0].text):
            out = compose.compose(head, [out])
        return out

    def _line_median_price(self, oid: str) -> Decimal | None:
        """Median unit price of the priced offers of the card's line (wave 11, item 11a)."""
        o = self._offer(oid)
        lid = g(o, "line_id")
        fn = getattr(self.catalog, "line_offers", None)
        if not lid or not callable(fn):
            return None
        try:
            prices = sorted(Decimal(str(g(as_dict(x), "price"))) for x in fn(str(lid))
                            if g(as_dict(x), "price") not in (None, "", 0, "0"))
        except Exception:  # noqa: BLE001
            return None
        return prices[len(prices) // 2] if len(prices) >= 3 else None

    def _drop_outliers(self, cards: list[dict], card_ids: list[str], text: str, answer: dict, adds: list[str],
                       handoff_if_empty: bool = True) -> tuple[list[dict], list[str], str, str | None]:
        """Wave 11, items 2 and 11a: cards that code never shows. A total above TOTAL_CEILING, a total more than 10
        times the other variant of the same answer, or a unit price more than 50 times the median of its own line.
        One variant left: one honest line. None left: the manager checks the sum (low_confidence)."""
        from app.agent import sums  # noqa: PLC0415
        bad = set(sums.outlier_cards(cards, TOTAL_CEILING))
        for c in cards:
            med = self._line_median_price(c["offer_id"])
            p = _dec_or_none(g(self._offer(c["offer_id"]), "price"))
            if med and p and p > med * 50:
                bad.add(c["offer_id"])
        if not bad:
            return cards, card_ids, text, None
        self._log({"tool": "outlier_cards", "dropped": sorted(bad)})
        worst = max((c for c in cards if c["offer_id"] in bad), key=lambda c: _dec_or_none(c.get("total")) or 0)
        text = strip_priced_sentences(text, bad)
        text = compose.drop_sentences(text, lambda x: any(f":{o}}}}}" in x for o in bad), keep_if_empty=False)
        kept = [c for c in cards if c["offer_id"] not in bad]
        ids = [c for c in card_ids if c not in bad]
        if kept:
            if len(cards) >= 2 and len(kept) == 1:
                adds.append(prompts.ONE_VARIANT_TEXT)
            return kept, ids, text, None
        if not handoff_if_empty:
            return kept, ids, text, None
        answer["_reason"] = (f"сумма {_money(worst.get('total') or 0)} руб. выглядит неверной: проверьте количество и "
                             "единицу лицензии")
        return kept, ids, text, "low_confidence"

    @staticmethod
    def _registry_words(text: str, sources: list[dict], cards: list[dict]) -> str:
        """«в реестре российского ПО» only when a source or card of this answer has a registry number (wave 7,
        item 18); otherwise the words become «от российского вендора»."""
        if not REESTR_RE.search(text or ""):
            return text
        numbered = [str(s.get("title") or "").split(":")[0] for s in sources if "запись №" in str(s.get("title") or "")]
        numbered += [str(c.get("name") or "") for c in cards if c.get("registry_number")]
        keys = {w[:6] for n in numbered for w in norm_tokens(n) if len(w) >= 4 and w not in GENERIC_WORDS
                and w not in GENERIC_LATIN}

        def fix(sent: str) -> str:
            if not REESTR_RE.search(sent) or keys & {w[:6] for w in norm_tokens(sent) if len(w) >= 4}:
                return sent  # the sentence names a product whose registry number the feed has
            return REESTR_RE.sub("от российского вендора", sent)
        return compose.join([compose.Sent(fix(x.text), x.line, x.list_item) for x in compose.split(text)])

    def _said_before(self, dialog_id: str, part: str) -> bool:
        return any(m.get("role") == "assistant" and part in (m.get("content") or "")
                   for m in self.store.messages(dialog_id)[:-1])

    def _real_budget(self, dialog_id: str, ctx: ToolContext, slot: Any) -> Any:
        """Wave 17 (R06 item 4): the budget slot counts only when the client wrote a money amount (codeflow.client_budget
        on his own messages); a model slot «2027» from «бюджет на 2027» is no budget."""
        texts = self._client_msgs(dialog_id) + [ctx.client_text or ""]
        b = codeflow.client_budget(" \n".join(texts))
        return b if b is not None else None

    @staticmethod
    def _over_budget(cards: list[dict], budget: Any) -> list[str]:
        """The client stated a budget: one plain line per card whose total is over it, by how much (code numbers)."""
        # wave 11, item 6: the model writes the slot as text («до 150 000», «150 тыс.»): the number by code
        raw = str(budget or "").replace(" ", " ").lower()
        m = re.search(r"(\d+(?:[ \d]*\d)?(?:[.,]\d+)?)\s*(тыс\w*|к\b|млн\w*)?", raw)
        if not m:
            return []
        try:
            b = Decimal(m.group(1).replace(" ", "").replace(",", "."))
        except Exception:  # noqa: BLE001  a budget in words: nothing to compare
            return []
        if m.group(2):
            b *= Decimal(1000000) if m.group(2).startswith("млн") else Decimal(1000)
        out = []
        for i, c in enumerate(cards, 1):
            total = c.get("total_after_coupon") or c.get("total")
            try:
                t = Decimal(str(total)) if total not in (None, "") else None
            except Exception:  # noqa: BLE001
                t = None
            if t is not None and t > b:
                out.append(prompts.BUDGET_OVER_ONE_TEXT if len(cards) == 1 else prompts.BUDGET_OVER_TEXT.format(n=i))
        return out

    def _names_match_cards(self, text: str, cards: list[dict], ctx: ToolContext) -> str:
        """Every product the text states as the offer is a card of this answer (wave 7, item 11). A sentence that
        names another product the tools returned (its distinctive words, with no «вместо / или / нет / аналог»)
        is rewritten from the card names."""
        generic = GENERIC_WORDS | GENERIC_LATIN

        def toks(s: str) -> set[str]:
            return {t for t in norm_tokens(s) if len(t) >= 3 and not t.isdigit() and t not in generic}
        card_ids = {c["offer_id"] for c in cards}
        card_tok: set[str] = set()
        card_lines: set[str] = set()
        for c in cards:
            card_tok |= toks(str(c.get("name") or ""))
            lid = str(g(self._offer(c["offer_id"]), "line_id", default="") or "")
            card_lines.add(lid)
            card_tok |= toks(str(g(self._line_of(c["offer_id"]), "title", default="") or ""))
        others: list[set[str]] = []
        for oid in list(ctx.seen.offer_ids)[:60]:
            if oid not in card_ids:
                others.append(toks(str(g(self._offer(oid), "display_name", "name", default="") or "")))
        get_line = getattr(self.catalog, "get_line", None)
        for lid in list(ctx.seen.line_ids)[:40]:
            if lid not in card_lines and callable(get_line):
                try:
                    others.append(toks(str(g(as_dict(get_line(lid)) or {}, "title", default="") or "")))
                except Exception:  # noqa: BLE001
                    pass

        def wrong(sent: str) -> bool:
            if COMPARE_RE.search(sent):
                return False
            st = toks(sent)
            for o in others:
                d = o - card_tok
                if d and d <= st and (o & card_tok & st or len(d) >= 2):
                    return True
            return False
        sents = compose.split(text)
        if not any(wrong(x.text) for x in sents):
            return text
        line = prompts.CARD_NAMES_TEXT.format(names=", ".join(f"«{c['name']}»" for c in cards[:2]))
        out = [compose.Sent(line if wrong(x.text) else x.text, x.line, x.list_item) for x in sents]
        return compose.join(compose.clean_sents(out))

    PACK_CLAIM_RE = re.compile(r"\bна\s+(\d{1,5})\s+(?:пользовател|пк\b|компьютер|устройств|рабоч\w*\s+мест|"
                               r"сотрудник|лиценз|мест[оа]?\b)", re.IGNORECASE)

    def _pack_claims(self, text: str, cards: list[dict], masked: str) -> str:
        """Wave 13, item 1: «линейка … на 3 пользователя» is stated only when an offer of the card's line sells that
        size (names.pack_claim_ok). A client's own count passes for a per-unit line; the sentence about a size that
        the line lacks goes (the answer keeps its other sentences)."""
        offer_dicts = getattr(self.catalog, "offer_dicts", None)
        if not cards or not callable(offer_dicts) or "линейк" not in (text or "").lower():
            return text
        lines = {str(g(self._offer(c["offer_id"]), "line_id", default="") or "") for c in cards} - {""}
        offers: list = []
        for lid in lines:
            try:
                offers += list(offer_dicts(lid) or [])
            except Exception:  # noqa: BLE001  an optional check never breaks the answer
                return text
        if not offers:
            return text
        client_nums = {int(n) for n in re.findall(r"\d{1,5}", masked or "")}

        def bad(sent: str) -> bool:
            if "линейк" not in sent.lower():
                return False
            for m in self.PACK_CLAIM_RE.finditer(sent):
                n = int(m.group(1))
                if not pack_claim_ok(offers, n, per_unit_ok=n in client_nums):
                    return True
            return False
        return compose.drop_sentences(text, bad, keep_if_empty=True)

    @staticmethod
    def _no_contradiction(text: str, cards: list[dict], unknown_ok: bool = False) -> str:
        """The text never says «нет цены / нельзя купить / нет в каталоге / такого вендора нет» about a product whose
        priced card is in the same answer. Such sentences go; an empty text is rewritten from the card names."""
        priced = [c for c in cards if c.get("price")]
        if not priced:
            return text
        unpriced = [c for c in cards if not c.get("price")]

        def names_priced(sent: str) -> bool:
            low = sent.lower()
            return any(w in low for c in priced for w in norm_tokens(str(c.get("name") or "")) if len(w) >= 5
                       and w not in GENERIC_WORDS and w not in GENERIC_LATIN)

        def bad(sent: str) -> bool:
            if not CONTRA_RE.search(sent):
                return False
            if unknown_ok and NOT_FOUND_RE.search(sent) and not names_priced(sent):
                return False  # code verified the client's vendor is unknown: the sentence is about it, not the card
            # a mixed answer may say that the unpriced card goes through the manager
            return not unpriced or names_priced(sent)
        if not any(bad(x.text) for x in compose.split(text)):
            return text
        out = compose.drop_sentences(text, bad, keep_if_empty=False)
        if not out.strip() or not names_priced(out) and not re.search(r"карточк", out, re.IGNORECASE):
            head = prompts.CARDS_FOUND_TEXT.format(names=", ".join(f"«{c['name']}»" for c in priced[:2]))
            out = compose.compose(head, [out]) if out.strip() else head
        return out

    def _made_up(self, ctx: ToolContext, masked: str, text: str) -> tuple[str, list[str], bool]:
        """A product that is not in the catalog. Returns (model text minus its own «нет» and supply sentences, code
        sentences, keep the hand-off). Known vendor: «у вендора … такого продукта нет» + up to 2 close real lines of
        that vendor, the manager prepares the КП. Unknown vendor: «такого вендора и продукта в каталоге нет», no
        hand-off, the operator is offered; never «Softline может поставить его через менеджера»."""
        fn = getattr(self.catalog, "vendor_known", None)
        if not callable(fn):
            return text, [], True
        try:
            hit = as_dict(fn(masked))
        except Exception:  # noqa: BLE001  optional method
            return text, [], True
        body = compose.drop_sentences(text, lambda x: bool(NOT_FOUND_RE.search(x) or SUPPLY_RE.search(x)),
                                      keep_if_empty=False)
        if hit and not self._client_vendor_word(hit, masked):
            # the catalog matched a product word («Backup» → BackupSolutions), not the client's own vendor word
            # («Veeam»): never name a vendor; «<what the client named> в каталоге нет» + the need sections + operator
            try:
                from app.catalog.search import cyr2lat  # noqa: PLC0415
            except Exception:  # noqa: BLE001
                cyr2lat = None
            # wave 10, items 1 and 10b: never the client's raw phrase (markup, filler words) in the answer
            what = pf.safe_product_name(pf.product_query(masked, self.vendors(), cyr2lat))
            adds: list[str] = []
            try:
                needs = [str(g(as_dict(h), "need", "title")) for h in (self.catalog.need_categories(masked) or [])][:2]
            except Exception:  # noqa: BLE001  optional
                needs = []
            if needs:
                adds.append(prompts.NEED_SECTIONS_TEXT.format(needs=", ".join(f"«{n}»" for n in needs)))
            keep: Any = False
            if self._generic_vendor_hit(hit) and self._unknown_brand(masked, ctx):
                # «softorbits video toolkit»: «video» matched ВидеоСофт, the client's brand is unknown: the operator
                # answers (wave 9, r-102960), the vendor is never named
                keep = ("unknown", prompts.UNKNOWN_VENDOR_HANDOFF)
            head = absent_text(what) if what else prompts.POSITION_NOT_IN_CATALOG_TEXT
            return compose.compose(head, [body]), adds, keep
        if not hit:
            if not self._unknown_brand(masked, ctx):
                return text, [], True  # not surely an unknown vendor: the generic line, no vendor claim
            # an unknown vendor: the plain fact first, then what the model found that is real; the operator answers
            # (the owner: «если не можем обслужить здесь, переключаем на оператора»); never a supply promise
            state_closing = prompts.UNKNOWN_VENDOR_HANDOFF
            return compose.compose(prompts.UNKNOWN_VENDOR_HEAD, [body]), [], ("unknown", state_closing)
        vendor = str(g(hit, "vendor") or "")
        adds = [prompts.VENDOR_NO_PRODUCT_TEXT.format(vendor=f"вендора «{vendor.strip('«»" ')}»")]
        titles: list[str] = []
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            cyr2lat = None
        phrase = pf.product_query(masked, self.vendors(), cyr2lat) or masked
        for name in ("newer_priced", "similar"):
            f = getattr(self.catalog, name, None)
            if not callable(f) or len(titles) >= 2:
                continue
            try:
                hits = [as_dict(h) for h in (f(phrase, limit=4) or [])]
            except Exception:  # noqa: BLE001
                hits = []
            for h in hits:
                if g(h, "vendor") == vendor and g(h, "n_priced") and g(h, "n_priced_new", default=1) and \
                        g(h, "title") not in titles:
                    titles.append(str(g(h, "title")))
        if titles:
            adds.append(prompts.VENDOR_CLOSE_TEXT.format(vendor="вендора", lines="; ".join(f"«{t}»" for t in titles[:2])))
        return body, adds, True

    VENDOR_GENERIC = {"backup", "replication", "total", "data", "mail", "antivirus", "office", "soft", "software",
                      "pro", "protect", "protection", "desktop", "remote", "analytics", "studio", "team", "teams", "video", "audio",
                      "media", "photo", "image", "toolkit", "tools", "suite"}

    def _after_purchase(self, dialog_id: str, masked: str) -> bool:
        """The dialog is about a product already bought (install, key, download) and no client message asks to buy or
        price something (wave 9, j-100859: «когда и откуда устанавливать» ended as a «нет цены» hand-off)."""
        msgs = self._client_msgs(dialog_id)
        if not msgs or msgs[-1] != masked:
            msgs = msgs + [masked]
        return any(AFTER_BUY_RE.search(m) for m in msgs) and not any(BUY_INTENT_RE.search(m) for m in msgs)

    def _card_sanity(self, ctx: ToolContext, masked: str, card_ids: list[str], qty: Any) -> list[str]:
        """Last card check of every answer (wave 9). (1) An add-on of the base licence that the client did not ask for
        («Additional Managed Devices (bundle of 100)») is never shown. (2) A private person or a self-employed client
        who buys ONE licence never sees a card whose unit price is more than 20 times the cheapest priced new offer
        of the line the client named (КриптоКлюч at 3 000 000 ₽ for «КриптоПро для физлица»): the cheapest fitting
        licence of that line is shown instead."""
        from app.agent.tools import addon_not_asked  # noqa: PLC0415
        out = [c for c in card_ids if not addon_not_asked(str(g(self._offer(c), "display_name", "name", default="")),
                                                          ctx)]
        if not out and card_ids:
            out = []  # only add-ons: no card; the model's text about them goes with the orphan prices
        try:
            q1 = qty in (None, "", 1, "1")
        except Exception:  # noqa: BLE001
            q1 = False
        if not out or not q1 or not self._is_private(ctx):
            return out
        cheap = self._named_line_cheapest(ctx, masked)
        if not cheap:
            return out
        floor = Decimal(str(cheap[1]))
        keep = []
        for c in out:
            try:
                p = Decimal(str(g(self._offer(c), "price") or 0))
            except Exception:  # noqa: BLE001
                keep.append(c)
                continue
            if p and p > floor * 20:
                continue
            keep.append(c)
        if len(keep) < len(out) and not keep:
            oid = cheap[0]
            try:
                pr = as_dict(self.catalog.price_offer(oid, quantity=1))
                if g(pr, "status") == "exact":
                    from app.agent.tools import _store_pick, _offer as tool_offer  # noqa: PLC0415
                    _store_pick(ctx, pr, tool_offer(g(pr, "offer"), ctx))
                    keep = [oid]
            except Exception:  # noqa: BLE001
                pass
        return keep

    def _named_line_cheapest(self, ctx: ToolContext, masked: str) -> tuple[str, Any] | None:
        """(offer id, price) of the cheapest priced new licence of the vendor the client named, in the lines whose
        title shares a word with the client's text; None when the client named no vendor."""
        vendor = self._named_vendor(" ".join(self._client_msgs(ctx.dialog_id) + [masked]))
        if not vendor:
            return None
        from app.catalog.variants import NEW_KINDS  # noqa: PLC0415
        try:
            hits = [as_dict(h) for h in (self.catalog.search_lines(masked, limit=8) or [])]
        except Exception:  # noqa: BLE001
            return None
        best = None
        for h in hits:
            if str(g(h, "vendor", default="") or "") != vendor:
                continue
            try:
                offers = self.catalog._offers_of(str(g(h, "line_id")))
            except Exception:  # noqa: BLE001
                continue
            for o in offers:
                d = as_dict(o)
                if g(d, "price") in (None, "", 0) or str(g(d, "license_kind", default="") or "") not in NEW_KINDS:
                    continue
                if ADDON_NAME_RE.search(str(g(d, "name", default=""))):
                    continue
                p = Decimal(str(g(d, "price")))
                if best is None or p < best[1]:
                    best = (str(g(d, "id", "offer_id")), p)
        return best

    @staticmethod
    def _latin_words(masked: str) -> list[str]:
        text = re.sub(r"https?://\S+", " ", masked or "")
        return [t for t in re.findall(r"[A-Za-z][A-Za-z0-9+]{3,}", text)
                if t.lower() not in COMMON_LATIN and t.lower() not in EN_COMMON
                and t.lower() not in GENERIC_LATIN and not any(ch.isdigit() for ch in t)]

    def _second_product_scan(self, masked: str, ctx: ToolContext, cards: list | None = None) -> list:
        """Wave 16 (R06 R5): before any absence claim, the client's product words that no tool result holds
        («Password Manager» next to KES Cloud Plus) are searched over the whole feed with the client's vendor word.
        A priced line whose title holds every such word is a real product: its words join the seen vocabulary (so no
        rule calls them absent) and the line is kept for one code line with its price. Runs once per turn."""
        if ctx.second_lines is not None and cards is None:
            return ctx.second_lines
        ctx.second_lines = []
        vend_hit = None
        try:
            vend_hit = as_dict(self.catalog.vendor_known(masked)) if hasattr(self.catalog, "vendor_known") else None
        except Exception:  # noqa: BLE001
            vend_hit = None
        vword = str(g(vend_hit, "matched", default="") or "") if vend_hit else ""
        miss = self._missing_words(masked, ctx)
        if cards and vword:
            # the client's product words that no shown card holds (a page read may have put them in the vocabulary)
            ctoks = {t for c in cards for t in norm_tokens(str(c.get("name") or ""))}
            miss += [w for w in self._latin_words(masked) if w.lower() not in ctoks and w.lower() != vword.lower()
                     and w not in miss]
            miss = list(dict.fromkeys(miss))[:3]
        if not miss or not hasattr(self.catalog, "search_lines"):
            return ctx.second_lines
        query = " ".join([vword, *miss]).strip()
        try:
            hits = self.catalog.search_lines(query, priced_only=True, limit=5, retry=False)
        except Exception:  # noqa: BLE001
            return ctx.second_lines
        for h in (as_dict(x) for x in hits or []):
            title = str(g(h, "title", default="") or "").lower()
            toks = set(norm_tokens(title))
            # every missing word is a whole word of the title («repairit» is not «iTunes Repair»)
            if not title or not all(w.lower() in toks or _stem(w.lower()) in toks for w in miss):
                continue
            if vend_hit and str(g(h, "vendor", default="") or "") != str(g(vend_hit, "vendor", default="") or ""):
                continue
            ctx.second_lines.append(h)
            for t in norm_tokens(title):
                ctx.seen.vocab.add(t)
            for w in miss:
                ctx.seen.vocab.add(w.lower())
            break
        return ctx.second_lines

    def _kp_made(self, dialog_id: str) -> set | None:
        """The offer ids of the dialog's newest КП draft, or None when the dialog has no КП."""
        fn, full = getattr(self.store, "kps", None), getattr(self.store, "get_kp", None)
        if not callable(fn):
            return None
        try:
            rows = [k for k in fn() if k.get("dialog_id") == dialog_id]
            if not rows:
                return None
            items = (full(rows[0]["id"]) or {}).get("items") if callable(full) else rows[0].get("items")
            items = json.loads(items) if isinstance(items, str) else (items or [])
            return {str(i.get("offer_id")) for i in items if isinstance(i, dict)}
        except Exception:  # noqa: BLE001
            return None

    RENEW_ASK_RE = re.compile(r"продл\w*|продолж\w*|renew\w*|подписк\w+\s+(?:закончил|истек)|истека\w*", re.I)

    def _bad_substitutes(self, masked: str, ctx: ToolContext, cards: list, dialog_id: str) -> set:
        """Wave 16 (R06): cards that stand in for a product word the catalog does not hold (no card name holds the
        client's missing word) and break the substitute rule: an empty reason line, or a renewal offered when the
        client did not ask to renew (new is the default). Cards of a line the client's words found are never cut."""
        self._second_product_scan(masked, ctx)
        miss = [w.lower() for w in self._missing_words(masked, ctx)]
        own = [w.lower() for w in self._latin_words(masked)]
        said = " ".join(self._client_msgs(dialog_id) + [masked])
        renew_ok = bool(self.RENEW_ASK_RE.search(said)) or str(ctx.dialog_slots.get("license_kind") or "") == "renewal"
        bad = set()
        for c in cards:
            toks = set(norm_tokens(str(c.get("name") or "")))
            lid = str(g(self._offer(c["offer_id"]), "line_id", default="") or "")
            if lid and lid in ctx.exact_lines:
                continue
            named = any(w in toks for w in own)  # the card holds a product word of the client
            kind = str(g(self._offer(c["offer_id"]), "license_kind", default="") or "")
            if kind == "renewal" and not renew_ok and not named:
                bad.add(c["offer_id"])
            elif self._named_priced_line(masked, ctx, c):
                # wave 19: a priced card of the line the catalog search returned for the product the client named
                # («крипто про ксп … астра линукс» → КриптоПро CSP для Astra Linux SE) is the answer, not a stand-in
                continue
            elif miss and not any(w in toks for w in miss) and not str(c.get("why") or "").strip():
                bad.add(c["offer_id"])
        return bad

    def _named_vendor_only(self, ans: dict | None, masked: str) -> dict | None:
        """Wave 19 (r-101845): the code answer after the deadline never shows cards of another vendor than the one
        the client named («Р7-Офис» → Dr.Web cards of a need search). No card of that vendor left → None (the named
        product's own state follows: no price, not in the catalog)."""
        if not ans or not ans.get("cards"):
            return ans
        try:
            hit = as_dict(self.catalog.vendor_known(masked)) if hasattr(self.catalog, "vendor_known") else None
        except Exception:  # noqa: BLE001
            return ans
        vendor = str(g(hit, "vendor", default="") or "") if hit else ""
        if not vendor:
            return ans
        ids = [c if isinstance(c, str) else str(g(c, "offer_id")) for c in ans["cards"]]
        from app.catalog.search import cyr2lat  # noqa: PLC0415
        matched = cyr2lat(str(g(hit, "matched", default="") or "").lower())
        if matched and any(matched in cyr2lat(str(g(self._offer(oid), "name", default="")).lower()) for oid in ids):
            return ans  # «Astra» of «КриптоПро CSP для Astra Linux» is a platform word, not the client's vendor
        keep = [c for c, oid in zip(ans["cards"], ids) if str(g(self._offer(oid), "vendor", default="")) == vendor]
        if not keep:
            return None
        return ans if len(keep) == len(ans["cards"]) else {**ans, "cards": keep}

    def _named_priced_line(self, masked: str, ctx: ToolContext, card: dict) -> bool:
        """Wave 19: the card has a price, its line came from a tool of this dialog (catalog search, line variants),
        the line title shares a product word with the client's message (Cyrillic or Latin spelling), and the vendor
        is the client's vendor when the client named one. Such a card is never a stand-in of another line."""
        oid = str(card.get("offer_id") or "")
        o = self._offer(oid)
        lid = str(g(o, "line_id", default="") or "")
        price = card.get("price") if card.get("price") not in (None, "") else g(o, "price")
        if not lid or lid not in ctx.seen.line_ids or price in (None, "", 0, "0"):
            return False
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            return False
        try:
            hit = as_dict(self.catalog.vendor_known(masked)) if hasattr(self.catalog, "vendor_known") else None
        except Exception:  # noqa: BLE001
            hit = None
        title = str(g(self._line_of(oid), "title", default="") or "")
        ttoks = {cyr2lat(t) for t in norm_tokens(title)}
        matched = {cyr2lat(t) for t in norm_tokens(str(g(hit, "matched", default="") or ""))}
        same_vendor = not hit or str(g(hit, "vendor") or "") == str(g(o, "vendor", default="") or "")
        if not same_vendor and not (matched and matched <= ttoks):
            return False  # another vendor the client named; a platform word in the title («Astra») is no vendor
        # whole words only (a prefix makes «repairit» the line «iTunes Repair»); the vendor's words never count
        vend = {cyr2lat(t) for t in norm_tokens(str(g(o, "vendor", default="") or ""))} | (matched if same_vendor
                                                                                          else set())
        stop = GENERIC_WORDS | GENERIC_LATIN | LINE_STOP

        def keys(text: str) -> set:
            return {cyr2lat(t) for t in norm_tokens(text) if len(t) >= 4 and t not in stop
                    and not t.isdigit() and cyr2lat(t) not in stop and cyr2lat(t) not in vend}

        return bool(title and keys(title) & keys(masked))

    def _second_product_line(self, ctx: ToolContext, cards: list) -> str | None:
        """One code line for a found second product that has no card: its title and the lowest price of the line."""
        lines = ctx.second_lines or []
        if not lines:
            return None
        h = lines[0]
        card_lines = {str(g(self._offer(c if isinstance(c, str) else g(c, "offer_id")), "line_id", default=""))
                      for c in cards or []}
        if str(g(h, "line_id")) in card_lines:
            return None
        price = g(h, "price_min")
        if price in (None, "", 0):
            return None
        return prompts.SECOND_PRODUCT_TEXT.format(title=g(h, "title"), price=_money(price))

    def _missing_words(self, masked: str, ctx: ToolContext) -> list[str]:
        """The client's Latin product words that no tool result of this dialog holds («Quantum Shield»)."""
        codes = {c.lower() for c in article_codes(masked)}
        out = [t for t in self._latin_words(masked) if t.lower() not in ctx.seen.vocab
               and _stem(t.lower()) not in ctx.seen.vocab and t.lower() not in codes]
        seen_l: set[str] = set()
        uniq = [t for t in out if not (t.lower() in seen_l or seen_l.add(t.lower()))]
        return uniq[:3]  # «veeam veeam» once (batch 2, D)

    def _vendor_priced_seen(self, ctx: ToolContext, masked: str) -> bool:
        """A priced offer of the vendor the client named is among the offers the tools returned in this dialog."""
        vendor = self._named_vendor(" ".join(self._client_msgs(ctx.dialog_id) + [masked]))
        if not vendor:
            return False
        ids = set(ctx.seen.offer_ids) | {s.split(":", 1)[1] for s in ctx.seen.sources if str(s).startswith("offer:")}
        for oid in list(ids)[:60]:
            o = self._offer(oid)
            if o and str(g(o, "vendor", default="") or "") == vendor and g(o, "price") not in (None, "", 0, "0"):
                return True
        return False

    def _generic_vendor_hit(self, hit: dict) -> bool:
        """vendor_known() matched only generic product words («video», «backup»), not a brand."""
        matched = str(g(hit, "matched", default="") or "").lower().strip()
        if not matched:
            return False
        generic = GENERIC_WORDS | GENERIC_LATIN | self.VENDOR_GENERIC
        mw = [w for w in norm_tokens(matched) if len(w) >= 2]
        return not mw or all(w in generic for w in mw)

    def _client_vendor_word(self, hit: dict, masked: str) -> bool:
        """True when vendor_known() matched the client's OWN vendor word: not a generic product word, and the first
        brand word of the client's product phrase (a Latin or Cyrillic brand word)."""
        matched = str(g(hit, "matched", default="") or "").lower().strip()
        if not matched:
            return True  # an older catalog with no `matched`: keep the old behaviour
        generic = GENERIC_WORDS | GENERIC_LATIN | self.VENDOR_GENERIC
        mw = [w for w in norm_tokens(matched) if len(w) >= 2]
        if not mw or all(w in generic for w in mw):
            return False
        hosts = " ".join(re.findall(r"https?://([^/\s]+)", masked or "")).lower()
        if hosts and any(len(w) >= 4 and w in hosts for w in mw):
            return True  # the client's link is the vendor's own site (kaspersky.ru, wave 9 r-102413)
        toks = norm_tokens(masked)
        if len(mw) >= 2 and any(toks[i:i + len(mw)] == mw for i in range(len(toks))):
            return True  # a vendor of two words typed apart («крипто про» = КриптоПро, wave 9 j-102972)
        try:
            from app.catalog.search import cyr2lat  # noqa: PLC0415
        except Exception:  # noqa: BLE001
            cyr2lat = None
        phrase = pf.product_query(masked, self.vendors(), cyr2lat) or masked
        first = next((w for w in norm_tokens(phrase) if len(w) >= 3 and not w.isdigit() and w not in generic), None)
        if first is None:
            return True
        forms = {first[:4]} | ({cyr2lat(first)[:4]} if cyr2lat and re.match(r"[а-я]", first) else set())
        return any(w[:4] in forms or (cyr2lat and cyr2lat(w)[:4] in forms) for w in mw)

    def _how_to_buy(self, ctx: ToolContext, masked: str) -> tuple[str, str] | None:
        """(source id, short steps) from the knowledge base for a «how to buy / pay» question."""
        try:
            hits = [as_dict(h) for h in (self.kb.search(masked, k=3) or [])]
            hit = next((h for h in hits if str(g(h, "id")) in HOW_BUY_IDS), None)
            if hit is None:
                hit = next((as_dict(h) for h in (self.kb.search("Как оформить заказ на сайте?", k=1) or [])), None)
        except Exception:  # optional: the answer stays as it is
            return None
        if not hit:
            return None
        sid = f"kb:{g(hit, 'id')}"
        body = " ".join(str(g(hit, "answer", "text", default="")).split())
        sents = [x.text for x in compose.split(body)]
        short = compose.clean(" ".join(sents[:2])) if sents else body[:300]
        ctx.seen.add_source(sid, g(hit, "source_title", default=g(hit, "question", "title", default=sid)),
                            g(hit, "source_url", "url"))
        return sid, short
