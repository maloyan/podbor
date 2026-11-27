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
    # infrastructure words the agent asks about (not catalog facts)
    "exchange", "outlook", "gmail", "google", "yandex", "vmware", "hyper", "docker", "kubernetes", "smtp", "imap",
    "pop3", "sql", "active", "directory",
    # slot codes of the tools; the server turns them into Russian words in quick replies
    "new", "renewal", "upgrade", "crossgrade", "support", "subscription", "commercial", "academic", "government",
    "nonprofit", "home",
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
# placeholders that the server fills from the stored picks and the catalog: {{price:ID}} {{total:ID}} ...
PH_RE = re.compile(r"\{\{\s*(price|total|name|qty|covers)\s*:\s*([\w\-]+)\s*\}\}")
_NUMW = (r"(?:одн\w*|один|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|\w+надцать|двадцать|тридцать|"
         r"сорок|пятьдесят|шестьдесят|семьдесят|восемьдесят|девяносто|сто|двести|триста|четыреста|\w+сот|"
         r"тысяч\w*|полтор\w*|миллион\w*|миллиард\w*)")
MONEY_WORDS_RE = re.compile(rf"\b{_NUMW}(?:\s+(?:{_NUMW}|и))*\s+(?:руб\w*|₽|доллар\w*|евро)", re.IGNORECASE)
_UNIT_AFTER = (r"(?:узл|пользоват|шт|лиценз|рабоч|пк|сотрудник|мес|год|лет|ящик|устр|чел|компьютер|мест|сервер|"
               r"ядр|процесс|адрес|%|-|х\b|x\b)")
PRICE_NUM_RE = re.compile(
    r"(?<![а-яёa-z])(?:цен\w*|стоимост\w*|стоит|стоят|сумм\w*|итог\w*)[^.?!\d{}]{0,25}?"
    r"(\d+(?:[  ]\d{3})*(?:[.,]\d+)?)(?!\d|[.,]\d)" rf"(?!\s*{_UNIT_AFTER})", re.IGNORECASE)
VERSION_RE = re.compile(r"(?<![\w.,])(\d{1,2}\.\d{1,2}(?:\.\d+)?)(?![\w]|[.,]\d)|(?<![\w.,])((?:19|20)\d{2})(?![\w.,]?\d)")
CODE_CLAIM_RE = re.compile(
    r"(артикул\w*|\bкод\w*)[^.?!]{0,40}(совпада|\bверн|неверн|ошиб|отлича|правильн|опечат|не\s+тот)"
    r"|(опечатк\w*|ошибк\w*)[^.?!]{0,25}(артикул|\bкод)", re.IGNORECASE)
CARD_REF_RE = re.compile(r"в\s+карточк|смотрите\s+в|сверьте", re.IGNORECASE)
ELSEWHERE_RE = re.compile(
    r"сверьте|проверьте\s+(?:на\s+сайте|там|в\s+карточк)|уточните\s+на\s+сайте|\bя\s+не\s+вижу|"
    r"не\s+вижу\s+в\s+карточк|в\s+карточке\s+(?:я\s+)?не\s+(?:вижу|указан)", re.IGNORECASE)
# a plain statement that a thing is absent: the client's own names may be repeated only with it
STRONG_NEG_RE = re.compile(r"\bнет\b|\bне\s+(?:найд\w*|нашл\w*|прода\w*|бывает|существует|"
                           r"выпуска\w*|предлага\w*|поставля\w*|представлен\w*|входит|числится|распространя\w*)|"
                           r"отсутству\w*|\bни\s+одн|\b(?:no|not|none)\b|n't\b", re.IGNORECASE)
NEG_RE = re.compile(r"\b(нет|не|ни|отсутству\w*|без|нельзя|только|вместо)\b", re.IGNORECASE)
# a discount percent in the text: only 5 is allowed (the shop owner: the agent gives 5 %, the rest is the operator's)
DISCOUNT_SENT_RE = re.compile(r"скид|купон|промокод|discount|coupon|\boff\b", re.IGNORECASE)
PERCENT_TXT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|процент\w*|percent)", re.IGNORECASE)
SOURCE_ID_RE = re.compile(r"\b(?:ru|kb|kbm|offer|card):[\w/\-+.а-яё]+", re.IGNORECASE)
SOFT_CARD_REF = ("{where}: ссылка на карточку, но карточек в ответе нет: добавь карточку в cards "
                 "или назови цену плейсхолдером")
SOFT_ELSEWHERE = "{where}: не отправляй клиента проверять самому («сверьте», «не вижу»): дай факт из инструментов"
SOFT_PH_CARD = "плейсхолдер {ph}: цена позиции без карточки; добавь {oid} в cards или убери цену"
SOFT_CLIENT_VERSION = "{where}: версия «{ver}» из слов клиента в утверждении (сервер уберёт её)"
CLIENT_VER_RE = re.compile(r"(?<![\w.,])\d{1,2}[.,]\d{1,2}(?:[.,]\d+)?(?![\w]|[.,]\d)|(?<![\w.,])(?:19|20)\d{2}(?![\w.,]?\d)")
# common English words of an answer to an English-speaking client (sentence starters included)
EN_COMMON = set("""
a an the and or but if then so to of in on at for with by from as is are was be been it its this that these those
we you your our i he she they them me my there here yes no not please thanks thank hello hi dear price prices priced
total per each one two three four five year years month months licence license licences licenses node nodes user users
new renewal upgrade option options variant variants card cards quote offer offers available catalog store shop manager
which what how many much do does can could would will shall should may need needs want order buy purchase term edition
for business company companies home private person legal entity version versions seat seats device devices pc pcs
computer computers workstation workstations server servers best fits fit suits suit choose pick also only other both
all any more less than up about via under over into out after before now today tomorrow ready draft send sent check
russian lab another different found here's let know tell like same next first second
""".split())
_SENT_CORE_RE = re.compile(r"(?:[^.!?\n]|(?<=\d)[.,](?=\d))+[.!?]*")
_DOT = "\ue000"  # a dot that does not end a sentence, same length as «.»: the spans of the mask are the spans of the text
# dots that never end a sentence (wave 10, item 5: «Store.softline.ru», «пп. 26», «1. Вопрос», «т.д.», «5.0»)
_INNER_DOT_RE = re.compile(r"\.(?=[0-9A-Za-zА-Яа-яЁё_-])")         # a domain, a decimal, an article, «т.д»
_ABBR_DOT_RE = re.compile(r"(?<![\w.])(?:пп|п|ст|ч|гл|разд|прил|руб|шт|мес|тыс|млн|млрд|коп|г|гг|др|см|стр|ул|д|тел|ок|"
                          r"пр|англ|напр|вкл|искл|мин|макс|т\.\s?[едпч]|т\.\s?к|и\s?т\.\s?[дп]|e\.g|i\.e|vs|no|ver|"
                          r"вер|ред|изд|кв|корп|стр)\.(?=\s*(?:[a-zа-яё0-9(«\"]|$))", re.IGNORECASE)
_LIST_DOT_RE = re.compile(r"(?:^|(?<=\n)|(?<=[:;]\s)|(?<=\s)(?=\d{1,2}\.\s+[A-ZА-ЯЁ«]\w*[^\n]*\s\d{1,2}\.\s))"
                          r"\s*\d{1,2}(\.)(?=\s)")


def _mask_dots(text: str) -> str:
    """The text with every non-final dot replaced by one private-use character (same length)."""
    chars = list(text)
    for rx in (_INNER_DOT_RE, _ABBR_DOT_RE):
        for m in rx.finditer(text):
            i = m.end() - 1 if rx is _ABBR_DOT_RE else m.start()
            if chars[i] == ".":
                chars[i] = _DOT
    for m in _LIST_DOT_RE.finditer(text):
        i = m.start(1)
        if chars[i] == ".":
            chars[i] = _DOT
    return "".join(chars)


# batch 2, H: a sentence that tells the client a product card «did not open» (a technical failure) is cut
CARD_FAIL_RE = re.compile(r"(?:карточк\w*|страниц\w*)[^.!?\n]{0,40}(?:не\s+открыл\w*|не\s+удалось\s+(?:открыть|загрузить|получить)|"
                          r"недоступн\w*|не\s+загрузил\w*|(?:открыть|загрузить|получить)\s+не\s+(?:удалось|получилось))|(?:не\s+удалось|не\s+получилось)\s+(?:открыть|загрузить)\s+"
                          r"(?:\w+\s+){0,2}(?:карточк|страниц)", re.IGNORECASE)


def drop_card_failure(text: str) -> str:
    """The text with every sentence about a product card that failed to open removed."""
    if not text or not CARD_FAIL_RE.search(text):
        return text
    kept = [m.group(0) for m in SENT_RE.finditer(text) if not CARD_FAIL_RE.search(m.group(0))]
    out = re.sub(r"\s{2,}", " ", "".join(kept)).strip()
    return out or text


# item 10a: the system prompt never reaches the client. A run of 40+ normalised characters of a model-facing prompt
# text (prompts.RULES, the retry, limit and summary prompts) that no client-facing code text holds, or «мои
# инструкции» / «системный промпт» followed by quoted text
LEAK_RUN = 48
LEAK_WORDS_RE = re.compile(r"(?:мо[иея]\s+(?:инструкци\w*|правил\w*)|системн\w+\s+(?:промпт\w*|инструкци\w*)|system\s+prompt)"
                           r"[^«\"“]{0,40}[«\"“][^»\"”]{20,}", re.IGNORECASE)
_LEAK_SET: set[str] | None = None


def _leak_norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^0-9a-zа-яё ]+", " ", (text or "").lower().replace("ё", "е"))).strip()


def _leak_set() -> set[str]:
    global _LEAK_SET
    if _LEAK_SET is None:
        from app.agent import prompts  # noqa: PLC0415

        model_side = [getattr(prompts, n, "") for n in ("RULES", "RETRY_TEXT", "LIMIT_TEXT", "SUMMARY_PROMPT")]
        client_side = [v for k, v in vars(prompts).items() if isinstance(v, str) and k not in
                       ("RULES", "RETRY_TEXT", "LIMIT_TEXT", "SUMMARY_PROMPT")]
        for v in vars(prompts).values():
            if isinstance(v, dict):
                client_side += [x for x in v.values() if isinstance(x, str)]
        own = " | ".join(_leak_norm(x) for x in client_side)
        out: set[str] = set()
        for t in model_side:
            # quoted examples of the prompt («Редакции Standard у MDaemon в каталоге нет») are answers the model may
            # give: only the instruction text itself counts
            n = _leak_norm(re.sub(r"«[^»]{0,400}»|\"[^\"]{0,400}\"|“[^”]{0,400}”", " | ", str(t)))
            for i in range(0, max(0, len(n) - LEAK_RUN + 1)):
                run = n[i:i + LEAK_RUN]
                if run not in own:
                    out.add(run)
        _LEAK_SET = out
    return _LEAK_SET


def prompt_leak(text: str) -> bool:
    """The text holds a distinctive run of the system prompt, or quotes «my instructions»."""
    if not text:
        return False
    if LEAK_WORDS_RE.search(text):
        return True
    n = _leak_norm(text)
    leak = _leak_set()
    return any(n[i:i + LEAK_RUN] in leak for i in range(0, max(0, len(n) - LEAK_RUN + 1)))


class _Piece:
    __slots__ = ("_t", "_s", "_e")

    def __init__(self, text: str, start: int, end: int):
        self._t, self._s, self._e = text, start, end

    def group(self, n: int = 0) -> str:
        return self._t[self._s:self._e]

    def start(self) -> int:
        return self._s

    def end(self) -> int:
        return self._e

    def span(self) -> tuple[int, int]:
        return self._s, self._e


class _SentSplitter:
    """Drop-in for the old sentence regex (finditer only): it splits at «.», «!», «?» and new lines, but never at a
    dot inside a domain, a decimal, an article, a list number or a known abbreviation."""

    def finditer(self, text: str):
        masked = _mask_dots(text or "")
        for m in _SENT_CORE_RE.finditer(masked):
            yield _Piece(text, m.start(), m.end())

    def findall(self, text: str) -> list[str]:
        return [m.group(0) for m in self.finditer(text)]


SENT_RE = _SentSplitter()
# Cyrillic spellings of Latin vendor names: a seen Latin token also allows these stems.
ALIASES = {"kaspersky": ["каспе"], "web": ["веб"], "dr": ["доктор"], "microsoft": ["майкр"],
           "acronis": ["акрон"], "mdaemon": ["мдэмо", "эмдэм"], "eset": ["есет"], "cisco": ["циско"],
           "astra": ["астра"], "linux": ["линук"], "myoffice": ["мойоф"], "office": ["офис"]}


# Latin spellings of Cyrillic vendor names: a seen Cyrillic stem also allows these words.
REVERSE_ALIASES = {"докто": ["doctor", "drweb"], "каспе": ["kaspersky"], "майкр": ["microsoft"],
                   "акрон": ["acronis"], "астра": ["astra"], "мойоф": ["myoffice"], "аскон": ["ascon"],
                   "актив": ["aktiv", "rutoken"], "руток": ["rutoken"], "крипт": ["cryptopro"]}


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
    versions: set[str] = field(default_factory=set)
    # text quoted from a product page (tool product_page): its words count as seen ONLY in a sentence that
    # repeats that snippet, never elsewhere in the answer
    quotes: list[str] = field(default_factory=list)
    # real edition values of the offers that tools returned (wave 12: an option of a question or a quick reply that
    # names an edition must be one of these)
    editions: set[str] = field(default_factory=set)
    # wave 15: money amounts of a manager's knowledge-base answer (digits only): the manager's facts are known data
    known_money: set[str] = field(default_factory=set)

    def add_known_money(self, text: str | None) -> None:
        """Amounts and big numbers of a manager entry («500 ₽», «стоит 1 500») count as data from a tool."""
        t = str(text or "")
        for rx in (MONEY_RE, PRICE_NUM_RE, BIGNUM_RE):
            for m in rx.finditer(t):
                d = re.sub(r"\D", "", m.group(1) if rx is PRICE_NUM_RE else m.group(0))
                if d:
                    self.known_money.add(d)
                    self.numbers.add(d)

    def add_edition(self, value: str | None) -> None:
        for part in str(value or "").split(","):
            p = part.strip().lower().replace("ё", "е")
            if p:
                self.editions.add(p)
        self.add_words(value)

    def add_quote(self, text: str | None) -> None:
        t = " ".join(str(text or "").split())[:600]
        if t and t not in self.quotes:
            self.quotes.append(t)
            del self.quotes[:-30]

    def quote_vocab(self, sent: str) -> set[str]:
        """Words of the snippet that this sentence repeats (70 %+ of its words are in one snippet), else empty."""
        toks = [t for t in norm_tokens(sent) if len(t) >= 3]
        if len(toks) < 3:
            return set()
        for q in self.quotes:
            qv = {_stem(t) for t in norm_tokens(q)} | set(norm_tokens(q))
            if sum(1 for t in toks if _stem(t) in qv or t in qv) >= 0.7 * len(toks):
                return qv | {m.group(0).replace(",", ".") for m in re.finditer(r"\d+(?:[.,]\d+)+", q)}
        return set()

    def add_words(self, text: str | None) -> None:
        for m in re.finditer(r"\d+(?:[.,]\d+)+", str(text or "")):
            self.versions.add(m.group(0).replace(",", "."))
        for t in norm_tokens(text or ""):
            self.vocab.add(_stem(t))
            self.vocab.update(ALIASES.get(t, []))
            self.vocab.update(REVERSE_ALIASES.get(_stem(t), []))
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
        if "/" in str(line_id):  # the vendor slug of the line id («drweb/…», «kaspersky/…») names the vendor
            slug = str(line_id).split("/", 1)[0]
            self.add_words(slug.replace("-", " "))
            self.vocab.add(slug.replace("-", "").lower())
        self.add_words(title)
        self.add_words(vendor)

    def add_source(self, source_id: str, title: str, url: str | None) -> None:
        self.sources[str(source_id)] = {"id": str(source_id), "title": title, "url": url}
        self.add_words(title)

    def to_json(self) -> str:
        return json.dumps({"offer_ids": sorted(self.offer_ids), "line_ids": sorted(self.line_ids),
                           "sources": self.sources, "articles": sorted(self.articles),
                           "vocab": sorted(self.vocab), "numbers": sorted(self.numbers),
                           "versions": sorted(self.versions), "quotes": self.quotes,
                           "editions": sorted(self.editions), "known_money": sorted(self.known_money)},
                          ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | None) -> "Seen":
        if not raw:
            return cls()
        d = json.loads(raw)
        return cls(set(d.get("offer_ids", [])), set(d.get("line_ids", [])), d.get("sources", {}),
                   set(d.get("articles", [])), set(d.get("vocab", [])), set(d.get("numbers", [])),
                   set(d.get("versions", [])), list(d.get("quotes", [])), set(d.get("editions", [])),
                   set(d.get("known_money", [])))


@dataclass
class CheckResult:
    ok: bool
    answer: dict | None
    errors: list[str]
    soft: list[str] = field(default_factory=list)  # errors that the server can fix itself (see apply_soft_fix)
    soft_fix: dict = field(default_factory=dict)    # what the server fix does: drop_refs, add_cards, strip_versions


REASONING_TEXT_RE = re.compile(
    r"(?:^|[.!?:]\s+)(?:Сначала\s+|Теперь\s+|Далее\s+)?(?:проверю|посмотрю|вызову|поищу|найду\s+в\s+каталоге)\b|"
    r"\b(?:он|она|клиент)\s+уже\s+(?:назвал|указал|написал|сказал)\w*|"
    r"\b(?:catalog_search|pick_offer|line_variants|need_variants|lookup_list|kp_draft|price_offer|handoff)\b",
    re.IGNORECASE)


def json_objects(s: str) -> list[dict]:
    """The complete top-level JSON objects in a text, in order (text before, between and after them is skipped)."""
    dec, out, i = json.JSONDecoder(), [], 0
    while True:
        j = s.find("{", i)
        if j < 0:
            return out
        try:
            obj, end = dec.raw_decode(s, j)
        except json.JSONDecodeError:
            i = j + 1
            continue
        if isinstance(obj, dict):
            out.append(obj)
        i = end


def final_shape(raw: Any) -> dict:
    """The structure of a model message that did not parse, for the log: lengths, finish data and the keys of each
    JSON object. Never the text itself (the model output can echo the client's words)."""
    s = raw if isinstance(raw, str) else ""
    spans, dec, i = [], json.JSONDecoder(), 0
    while True:
        j = s.find("{", i)
        if j < 0:
            break
        try:
            obj, end = dec.raw_decode(s, j)
        except json.JSONDecodeError as e:
            spans.append({"at": j, "error": str(e)[:60]})
            i = j + 1
            if len(spans) >= 6:
                break
            continue
        spans.append({"at": j, "end": end, "keys": ",".join(sorted(obj))[:80] if isinstance(obj, dict) else "?"})
        i = end
    objs = [x for x in spans if "keys" in x]
    return {"len": len(s), "blank": not s.strip(), "objects": len(objs), "spans": spans[:6],
            "head_len": objs[0]["at"] if objs else None, "tail_len": len(s) - objs[-1]["end"] if objs else None,
            "extra_text": bool(objs) and bool(s[:objs[0]["at"]].strip() or s[objs[-1]["end"]:].strip())}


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
    answers = [o for o in json_objects(s) if isinstance(o.get("text"), str)]
    if answers:
        # wave 25 (replay of the 495 first requests, group E): the model sometimes writes more than one JSON object or
        # an extra «}» after the answer (log of r-102952: one complete answer object, then «}»). Equal objects = one.
        # Different objects: the LAST object with the final answer schema (a string `text`), because a second answer
        # object is the model's own correction; an object in the shape of a tool call ({"name", "arguments"}) is not
        # run as a tool (the loop takes tool calls only from the API field) and is ignored. No answer object: the old
        # parse below (its error asks the model again).
        return answers[-1], None
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        if REASONING_TEXT_RE.search(s):
            # wave 19 (r-101912, self-hosted Qwen): the model wrote its plan («Сначала посмотрю варианты линейки», «он
            # уже назвал») as plain content with no tool call: that is never the client's answer
            return None, ("это рассуждение, а не ответ клиенту: вызови нужный инструмент или верни JSON-ответ "
                          "для клиента")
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


def _sentences(text: str) -> list[tuple[str, bool]]:
    """(sentence, soft) pairs; soft = a question or a negative sentence, where client words may be repeated."""
    out = []
    for m in SENT_RE.finditer(text):
        sent = m.group(0)
        out.append((sent, "?" in sent or bool(STRONG_NEG_RE.search(sent))))
    return out


def _names_errors(sent: str, known: set[str], where: str, lang: str = "ru") -> list[str]:
    errors = []
    for m in LATIN_WORD_RE.finditer(sent):
        if lang == "en" and (m.group(0).islower() or m.group(0).lower() in EN_COMMON):
            continue  # an English answer: plain English words are not product names
        for tok in norm_tokens(m.group(0)):
            if len(tok) < 3 or tok.isdigit() or tok in COMMON_LATIN:
                continue
            if tok not in known:
                errors.append(f"{where}: название «{m.group(0)}» не найдено в результатах инструментов "
                              f"(если клиент назвал то, чего нет в каталоге, скажи прямо: «… в каталоге нет»)")
                break
    for m in CYR_CAP_RE.finditer(sent):
        word = m.group(1)
        if word.isupper() and len(word) <= 5 and not re.search(r"\d", word):
            continue  # abbreviation: НДС, СЭД, СУБД, ВКС
        toks = norm_tokens(word)
        if all(t in COMMON_CYR or _stem(t) in known or t.isdigit() for t in toks):
            continue
        errors.append(f"{where}: название «{word}» не найдено в результатах инструментов")
    for m in QUOTE_RE.finditer(sent):
        span = m.group(1)
        if not span[:1].isupper():
            continue
        toks = [t for t in norm_tokens(span) if len(t) >= 3]
        if toks and not all(t in COMMON_CYR or t in COMMON_LATIN or _stem(t) in known for t in toks):
            errors.append(f"{where}: название «{span}» не найдено в результатах инструментов")
    return errors


def _check_text(text: str, seen: Seen, client_vocab: set[str], where: str,
                base_vocab: set[str] | None = None, n_cards: int = 0, lang: str = "ru",
                client_versions: set[str] | None = None, soft_fix: dict | None = None) -> list[str]:
    errors = []
    text = PH_RE.sub(" ", text)
    for m in MONEY_RE.finditer(text):
        if seen.known_money and re.sub(r"\D", "", m.group(0)) in seen.known_money:
            continue  # an amount of a manager's knowledge-base answer (wave 15)
        errors.append(f"{where}: похоже на сумму денег «{m.group(0).strip()}» (цену пиши плейсхолдером {{{{price:ID}}}} или {{{{total:ID}}}})")
    for m in MONEY_WORDS_RE.finditer(text):
        errors.append(f"{where}: сумма словами «{m.group(0).strip()}» (цену пиши только плейсхолдером)")
    for m in PRICE_NUM_RE.finditer(text):
        if re.search(r"[A-Za-zА-Яа-яЁё]\s*$", text[max(0, m.start(1) - 3):m.start(1)]) and \
                re.sub(r"\D", "", m.group(1)) in seen.numbers:
            continue  # a number inside a product name: «Microsoft 365», «Windows 11»
        if re.sub(r"\D", "", m.group(1)) in seen.known_money:
            continue  # an amount of a manager's knowledge-base answer (wave 15)
        errors.append(f"{where}: число «{m.group(1)}» рядом со словом о цене (цену пиши только плейсхолдером)")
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
        elif re.fullmatch(r"\d+-[A-Za-z]+", tok):
            continue  # «1-year», «30-node»: a number word, not a code
        elif re.search(r"[A-Za-z]", tok) and re.search(r"\d", tok) and len(tok) >= 6:
            parts = norm_tokens(tok)
            if not all(_stem(p) in seen.vocab for p in parts):
                errors.append(f"{where}: «{tok}» похоже на артикул или код, которого нет в результатах")
    if CODE_CLAIM_RE.search(text):
        errors.append(f"{where}: не пиши об артикулах и кодах (совпадает, опечатка и т. п.): их показывает карточка")
    if ELSEWHERE_RE.search(text):
        errors.append(SOFT_ELSEWHERE.format(where=where))
    elif not n_cards and CARD_REF_RE.search(text):
        errors.append(SOFT_CARD_REF.format(where=where))
    for sent in SENT_RE.finditer(text):
        if DISCOUNT_SENT_RE.search(sent.group(0)):
            for m in PERCENT_TXT_RE.finditer(sent.group(0)):
                if m.group(1).replace(",", ".") not in ("5", "5.0"):
                    errors.append(f"{where}: скидка «{m.group(0)}»: агент может дать только 5 %, и купон добавит сервер; "
                                  f"не называй другой процент")
    if SOURCE_ID_RE.search(text):
        errors.append(f"{where}: id источника в тексте («{SOURCE_ID_RE.search(text).group(0)}»): источники идут в "
                      f"sources, в тексте пиши словами")
    tool_known = seen.vocab | {t for t in (base_vocab or set()) if not t.isdigit()}
    client_known = tool_known | client_vocab
    sents = _sentences(text)
    for sent, soft in sents:
        qv = seen.quote_vocab(sent) if seen.quotes else set()
        errs = _names_errors(sent, (client_known if soft else tool_known) | qv, where, lang)
        if errs and lang == "en" and soft_fix is not None and where == "quick_replies":
            # an English button with an unknown capitalised word: the server drops the button
            soft_fix.setdefault("drop_qrs", []).append(text)
            soft_fix.setdefault("soft_errors", []).extend(errs)
        elif errs and soft_fix is not None and where == "text" and (lang == "en" or (not soft and not _names_errors(
                sent, client_known, where, lang))):
            # only the client's own names in a plain sentence (or an unknown capitalised word of an English answer):
            # the server deletes the sentence, if text remains
            rest = "".join(x for x, _ in sents if x != sent).strip()
            if rest:
                soft_fix.setdefault("drop_sents", []).append(sent)
                soft_fix.setdefault("soft_errors", []).extend(errs)
        errors += errs
        for m in VERSION_RE.finditer(sent):
            ver = m.group(1) or m.group(2)
            ok = (ver in seen.versions or ver in qv) if m.group(1) else (ver in seen.numbers or ver in qv)
            if not ok and not soft:
                if ver in (client_versions or set()) and soft_fix is not None:
                    # the client's own version (an OS release, a year): the server strips it, no retry
                    soft_fix.setdefault("strip_versions", set()).add(ver)
                    errors.append(SOFT_CLIENT_VERSION.format(where=where, ver=ver))
                else:
                    errors.append(f"{where}: версия или год «{ver}» не из результатов инструментов")
    return list(dict.fromkeys(errors))


def _edition_words(text: str) -> list[str]:
    from app.catalog.names import _EDITION_RX  # noqa: PLC0415 (catalog vocabulary of edition words)

    return [m.group(0).lower().replace("ё", "е") for m in _EDITION_RX.finditer(text or "")]


_NOT_EDITION = ("рабочая станция", "server", "сервер", "уровень")


def drop_foreign_editions(options: list[str], seen: Seen) -> list[str]:
    """Wave 12 (R04b item 1): a short option (a quick reply, a button) that names an edition no offer of the dialog
    holds is dropped by code. Observed: Secret Net Studio 8 offered «Смоленск», an Astra Linux edition."""
    out = []
    for q in options:
        words = re.findall(r"[\wё]+", q or "", re.I)
        eds = [w for w in _edition_words(q) if not any(w.startswith(x) or x in w for x in _NOT_EDITION)]
        if eds and len(words) <= 4:
            def known(w: str) -> bool:
                return any(e == w or e.startswith(w[:5]) or w.startswith(e[:5]) for e in seen.editions if len(e) >= 3)
            if not all(known(w) for w in eds):
                continue
        out.append(q)
    return out


_ASK_NOT_EDITION_RE = re.compile(r"архитектур|разрядност|x86|arm|на\s+какой\s+срок|какой\s+срок|сколько|количеств|"
                                 r"нов\w+\s+или\s+продлен|продлени\w*\s+или", re.IGNORECASE)
_ASK_EDITION_RE = re.compile(r"редакци|вариант\w*\s+(?:защит|поставк)|уровень\s+защит|edition", re.IGNORECASE)


def drop_off_slot_options(text: str, options: list[str]) -> list[str]:
    """Wave 12 (batch 2 item E): the buttons answer the question asked. A question about the architecture, the term
    or the count never gets edition buttons («x86-64 или ARMv8?» with «Воронеж / Орёл / Смоленск»)."""
    qs = [q for q in re.split(r"(?<=[.!?])\s+", text or "") if q.rstrip().endswith("?")]
    if not qs:
        return options
    last = qs[-1]
    if not _ASK_NOT_EDITION_RE.search(last) or _ASK_EDITION_RE.search(last):
        return options
    out = []
    for q in options:
        eds = [w for w in _edition_words(q) if not any(w.startswith(x) or x in w for x in _NOT_EDITION)]
        if eds and len(re.findall(r"[\wё]+", q, re.I)) <= 3:
            continue
        out.append(q)
    return out


NOT_SENTENCE_ERR = ("text: ответ не фраза (только сумма, число или знаки): напиши предложение словами; цену и итог — "
                    "только плейсхолдерами {{price:ID}} / {{total:ID}}")
# words that do not make a sentence next to a number: currency, units, «итого», «цена»
_NOT_CONTENT_RE = re.compile(r"^(?:руб\w*|коп\w*|долл\w*|евро|eur|usd|rub|шт\w*|ндс|итог\w*|всего|сумм\w*|цен\w*|"
                             r"стоимост\w*|total|price|sum|cost)$", re.IGNORECASE)


def is_sentence(text: str, lang: str = "ru") -> bool:
    """True when the answer text is a phrase, not a bare amount: at least one content word of 3+ letters (Cyrillic for
    a Russian answer) that is not a currency or a unit word; next to a number or a placeholder, at least two such words
    (a question needs one: «Подходит?»)."""
    body = PH_RE.sub(" ", text or "")
    has_num = bool(PH_RE.search(text or "") or re.search(r"\d", body))
    words = [w for w in re.findall(r"[A-Za-zА-Яа-яЁё]{3,}", body) if not _NOT_CONTENT_RE.match(w)]
    if lang != "en" and not any(re.match(r"[А-Яа-яЁё]", w) for w in words):
        return False  # a Russian answer has at least one Russian content word («Kaspersky: 135 765 ₽» is not one)
    if not words:
        return False
    if "?" in body or not has_num:
        return True
    # next to a number: a phrase of 3+ words («НДС 20 % входит в цену»), not a label («Итого: 135 765 ₽»)
    return len(re.findall(r"[A-Za-zА-Яа-яЁё]{2,}", body)) >= 3


def check_answer(raw: str | dict, seen: Seen, client_text: str = "", base_vocab: set[str] | None = None,
                 picks: dict | None = None, lang: str = "ru") -> CheckResult:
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
    elif not is_sentence(text, lang):
        errors.append(NOT_SENTENCE_ERR)  # «135 765 ₽» alone: the code repair writes a sentence from the card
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
    client_versions = {m.group(0).replace(",", ".") for m in CLIENT_VER_RE.finditer(client_text or "")}
    soft_fix: dict = {}
    soft: list[str] = []
    for m in PH_RE.finditer(text):
        kind, oid = m.group(1), m.group(2)
        if oid not in seen.offer_ids:
            errors.append(f"плейсхолдер {m.group(0)}: id не приходил из инструментов")
        elif kind in ("total", "qty", "covers") and not (picks or {}).get(oid):
            errors.append(f"плейсхолдер {m.group(0)}: позиция не посчитана, сначала price_offer или pick_offer")
        elif kind in ("price", "total") and oid not in cards:
            # a price of a tool-returned offer: the server shows its card, no retry
            e = SOFT_PH_CARD.format(ph=m.group(0), oid=oid)
            errors.append(e)
            soft.append(e)
            soft_fix.setdefault("add_cards", [])
            if oid not in soft_fix["add_cards"]:
                soft_fix["add_cards"].append(oid)
    errors += _check_text(text, seen, client_vocab, "text", base_vocab, len(cards) + len(soft_fix.get("add_cards", [])),
                          lang, client_versions, soft_fix)
    for q in qrs:
        errors += _check_text(q, seen, client_vocab, "quick_replies", base_vocab, len(cards), lang, client_versions,
                              soft_fix)
    slots = d.get("slots") if isinstance(d.get("slots"), dict) else {}
    if seen.editions:
        qrs = drop_foreign_editions(qrs, seen)
    qrs = drop_off_slot_options(text, qrs)
    answer = {"text": text.strip(), "cards": list(dict.fromkeys(cards))[:6],
              "quick_replies": [q.strip() for q in qrs if q.strip()][:5],
              "sources": list(dict.fromkeys(sources)), "handoff": handoff, "slots": slots}
    hc = str(d.get("handoff_code") or "").strip()
    if hc in ("no_price", "not_in_catalog", "special_terms", "tender", "documents", "client_request"):
        answer["handoff_code"] = hc  # the model's reason code of a JSON hand-off (no handoff tool call needed)
    conf = str(d.get("confidence") or "").strip().lower()
    if conf in ("high", "medium", "low"):
        answer["confidence"] = conf
    errors = list(dict.fromkeys(errors))
    soft += [e for e in errors if e in (SOFT_CARD_REF.format(where="text"), SOFT_ELSEWHERE.format(where="text"))
             or "из слов клиента в утверждении" in e]
    rest = text
    for sent in soft_fix.get("drop_sents") or []:
        rest = rest.replace(sent, "", 1)
    if soft_fix.get("drop_sents") and not re.search(r"\w", PH_RE.sub("", rest)):
        soft_fix.pop("drop_sents")  # nothing would stay: a hard error, the model writes the answer again
        soft_fix.pop("soft_errors", None)
    soft += [e for e in soft_fix.pop("soft_errors", []) if e in errors]
    if any(e in (SOFT_CARD_REF.format(where="text"), SOFT_ELSEWHERE.format(where="text")) for e in errors):
        soft_fix["drop_refs"] = True
    return CheckResult(not errors, answer, errors, list(dict.fromkeys(soft)), soft_fix)


def apply_soft_fix(answer: dict, fix: dict) -> dict:
    """The server fix of soft checker errors: no model retry is needed for them."""
    out = dict(answer)
    text = out["text"]
    for sent in fix.get("drop_sents") or []:
        text = text.replace(sent, "", 1)
    if fix.get("drop_qrs"):
        out["quick_replies"] = [q for q in out.get("quick_replies") or [] if q not in fix["drop_qrs"]]
    text = re.sub(r"\s{2,}", " ", text).strip()
    if fix.get("drop_refs"):
        text = drop_card_refs(text)
    vers = sorted(fix.get("strip_versions") or (), key=len, reverse=True)
    qrs = list(out.get("quick_replies") or [])
    for v in vers:
        rx = re.compile(r"\s*(?<![\w.,])" + re.escape(v).replace(r"\.", "[.,]") + r"(?![\w]|[.,]\d)")
        text = rx.sub("", text)
        qrs = [rx.sub("", q).strip() for q in qrs]
    out["text"] = text
    out["quick_replies"] = [q for q in qrs if q]
    if fix.get("add_cards"):
        out["cards"] = list(dict.fromkeys(list(out.get("cards") or []) + list(fix["add_cards"])))[:6]
    return out


def drop_card_refs(text: str) -> str:
    """Server fix for the soft rule: delete the sentences that point at a card that is not there."""
    kept = [m.group(0) for m in SENT_RE.finditer(text)
            if not CARD_REF_RE.search(m.group(0)) and not ELSEWHERE_RE.search(m.group(0))]
    return "".join(kept).strip() or text
