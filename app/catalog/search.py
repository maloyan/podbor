"""Text helpers for line search: tokens, transliteration, aliases, FTS5 queries, typo fix."""
from __future__ import annotations

import difflib
import re

_CYR2LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
    "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
_LAT2CYR_MULTI = [("sch", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("ts", "ц"), ("yu", "ю"),
                  ("ya", "я"), ("ph", "ф"), ("th", "т"), ("oo", "у"), ("ee", "и"), ("x", "кс"), ("qu", "кв")]
_LAT2CYR = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и",
    "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р",
    "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "y": "й", "z": "з",
}

# Brand words that clients type in another script or spelling. Key -> forms in the feed.
BRAND_ALIASES: dict[str, list[str]] = {
    "касперский": ["kaspersky"], "касперского": ["kaspersky"], "каспер": ["kaspersky"],
    "эндпоинт": ["endpoint"], "ендпоинт": ["endpoint"],
    "мдемон": ["mdaemon"], "мдаемон": ["mdaemon"], "эмдемон": ["mdaemon"], "mdemon": ["mdaemon"],
    "доктор": ["dr"], "др": ["dr"], "drweb": ["dr web"], "веб": ["web"], "доктервеб": ["dr web"],
    "астра": ["astra"], "astra": ["астра"], "линукс": ["linux"], "linux": ["линукс"],
    "мойофис": ["мойофис", "myoffice"], "myoffice": ["мойофис"],
    "р7": ["р7"], "r7": ["р7"], "ред": ["ред", "red"], "red": ["ред"], "ос": ["ос", "os"], "os": ["ос"],
    "альт": ["альт", "alt"], "alt": ["альт"], "базальт": ["basealt", "альт"],
    "криптопро": ["криптопро", "cryptopro"], "cryptopro": ["криптопро"],
    "майкрософт": ["microsoft"], "микрософт": ["microsoft"], "офис": ["офис", "office"],
    "виндовс": ["windows"], "винда": ["windows"], "автокад": ["autocad"], "адоб": ["adobe"],
    "коммунигейт": ["communigate"], "зум": ["zoom"], "тимвьюер": ["teamviewer"],
    "энидеск": ["anydesk"], "вимейл": ["vmail"], "акронис": ["acronis", "киберпротект"],
    "alse": ["astra linux special edition"], "алсе": ["astra linux special edition"],
    "компас": ["компас"], "нанокад": ["nanocad", "нанокад"], "nanocad": ["нанокад"],
    # edition and product-type words in English -> the Russian words of the feed titles
    "workstation": ["рабочая станция"], "desktop": ["рабочая станция"], "server": ["сервер"],
    "standard": ["стандарт"], "стандарт": ["standard"], "professional": ["профессиональн"],
    "enterprise": ["корпоративн"], "home": ["домашн", "для дома"], "office": ["офис"],
    "endpoint": ["endpoint"], "kasperskiy": ["kaspersky"], "kaspersky": ["касперский"],
    # Kaspersky business editions in English (kaspersky.com) = the Russian titles of the feed, both ways
    "select": ["стандартный"], "advanced": ["расширенный"], "стандартный": ["select"], "расширенный": ["advanced"],
    "kriptopro": ["криптопро"], "kripto": ["крипто"], "криптоарм": ["криптоарм", "kriptoarm"],
    "kriptoarm": ["криптоарм"], "family": ["семьи"], "семьи": ["family"],
    "kes": ["kaspersky endpoint security"], "кес": ["kaspersky endpoint security"],
    # short names clients use (wave 10, item 6; from the 495 real requests of the replay triage)
    "ksc": ["kaspersky security center"], "ксц": ["kaspersky security center"],
    "ksos": ["kaspersky small office security"], "ksws": ["kaspersky security для windows server"],
    "kesb": ["kaspersky endpoint security для бизнеса"], "kav": ["kaspersky anti-virus"],
    "crypto": ["крипто"], "se": ["special edition"], "devexpress": ["developer express"], "dx": ["developer express"], "cryptoarm": ["криптоарм"], "rhel": ["red hat enterprise linux"], "редхат": ["red hat"], "redhat": ["red hat"],
    "ms": ["microsoft"], "мс": ["microsoft"], "мелкософт": ["microsoft"],
    "ворд": ["word"], "эксель": ["excel"], "excell": ["excel"], "аутлук": ["outlook"], "визио": ["visio"],
    "винду": ["windows"], "виндоус": ["windows"], "вин": ["windows"], "win": ["windows"],
    "офиса": ["office"], "офис365": ["office 365"], "о365": ["office 365"], "m365": ["microsoft 365"],
    "1c": ["1с"], "1с": ["1c"], "эцп": ["электронной подписи"],
    "автокада": ["autocad"], "ревит": ["revit"], "солидворкс": ["solidworks"], "компаса": ["компас"],
    "астры": ["astra"], "астру": ["astra"], "доктора": ["dr"], "drweb": ["dr web"], "др.веб": ["dr web"],
    "континента": ["континент"], "випнет": ["vipnet"], "vipnet": ["випнет"],
    # wave 12 (record 102814): «конкурентные лицензии» = the feed's «Concurrent»
    "конкурентные": ["concurrent"], "конкурентных": ["concurrent"], "конкурентная": ["concurrent"],
    "конкурентной": ["concurrent"], "конкурентную": ["concurrent"], "конкурентный": ["concurrent"],
}
# Renamed vendors and products (batch 2, B): the client's name -> the catalog's successor, with the note shown to
# the client. Applied only when the client's own words find no line. Never silent: every hit carries the note.
SUCCESSORS: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"\bacronis\s+(?:cyber\s+)?(?:protect|backup|бэкап)\b|\bакронис\w*\s+(?:бэкап|backup)", re.I), "кибер бэкап",
     "преемник Acronis в России: Киберпротект «Кибер Бэкап» (российская версия)"),
    (re.compile(r"\bacronis\s+(?:cyber\s+)?files\b|\bacronis\s+access\b", re.I), "кибер файлы",
     "преемник Acronis в России: Киберпротект «Кибер Файлы» (российская версия)"),
    (re.compile(r"\bacronis\s+(?:cyber\s+)?infrastructure\b", re.I), "кибер инфраструктура",
     "преемник Acronis в России: Киберпротект «Кибер Инфраструктура» (российская версия)"),
    (re.compile(r"\bacronis\s+(?:cyber\s+)?storage\b", re.I), "кибер хранилище",
     "преемник Acronis в России: Киберпротект «Кибер Хранилище» (российская версия)"),
    (re.compile(r"\bacronis\b|\bакронис\w*", re.I), "кибер бэкап",
     "преемник Acronis в России: Киберпротект (российская версия)"),
    (re.compile(r"\bmyoffice\b|\bmy\s+office\b", re.I), "мойофис", "MyOffice = «МойОфис»"),
]


def successor(query: str | None) -> tuple[str, str] | None:
    """(rewritten query, note) when the query names a renamed vendor or product of SUCCESSORS, else None."""
    for rx, to, note in SUCCESSORS:
        if query and rx.search(query):
            return rx.sub(" " + to + " ", query, count=1), note
    return None


# Words a client adds that feed titles often lack («alt linux workstation» -> «Альт Рабочая станция»).
SOFT = {"linux", "линукс", "os", "ос", "software", "по", "программа", "лицензия", "license", "edition", "версия"}
# Licence words of a request («бессрочная на одно рабочее место»): they live in offer names, not in line titles,
# so a line search that finds nothing with them tries again without them.
LICENCE_WORDS = {"бессрочная", "бессрочную", "бессрочной", "бессрочный", "bessrochnaya", "годовая", "годовую",
                 "рабочее", "рабочее", "рабочих", "место", "места", "мест", "одно", "один", "одну", "одного",
                 "лицензия", "лицензию", "лицензии", "скзи", "perpetual", "annual", "rabochee", "mesto", "na",
                 "новая", "новую", "купить", "цена", "стоимость", "сколько", "стоит"}

# Index-side words for brands whose feed spelling differs from client words.
INDEX_ALIASES: dict[str, list[str]] = {
    "доктор": ["dr", "drweb", "доктервеб"], "касперского": ["kaspersky", "касперский"],
    "мойофис": ["myoffice"], "р7": ["r7"], "basealt": ["базальт", "альт"], "communigate": ["коммунигейт"],
    "mdaemon": ["мдемон", "мдаемон"], "криптопро": ["cryptopro"],
}
# Words that do not count as extra words of a line title.
GENERIC = {"для", "бизнеса", "business", "edition", "версия", "лицензия", "and", "for"}

_TOKEN = re.compile(r"[0-9a-zа-я]+(?:[.+#][0-9a-zа-я]+)*", re.I)
_CAMEL = re.compile(r"(?<=[а-яa-z])(?=[А-ЯA-Z])")
STOP = {"для", "и", "на", "с", "по", "в", "the", "for", "of", "and", "or", "лицензия", "нужен", "нужна",
        "нужно", "хочу", "купить", "есть", "ли", "a", "an"}


_LAT_LOOK = "aceopxyktmhb"
_CYR_LOOK = "асеорхуктмнв"
_TO_CYR = str.maketrans(_LAT_LOOK, _CYR_LOOK)
_TO_LAT = str.maketrans(_CYR_LOOK, _LAT_LOOK)
_MIXED = re.compile(r"[0-9a-zа-яё]*(?:[a-z][0-9]*[а-яё]|[а-яё][0-9]*[a-z])[0-9a-zа-яё]*", re.I)


def fix_lookalikes(text: str) -> str:
    """Words that mix Cyrillic and Latin look-alike letters get one script.

    «Компaс» (Latin a) -> «Компас»; «KL4863RАQFS» (Cyrillic А) -> «KL4863RAQFS».
    The script with more letters in the word wins. Only look-alike letters change.
    """
    def one(m: re.Match) -> str:
        w = m.group(0)
        low = w.lower()
        n_cyr = len(re.findall("[а-яё]", low))
        n_lat = len(re.findall("[a-z]", low))
        table = _TO_CYR if n_cyr >= n_lat else _TO_LAT
        out = []
        for ch in w:
            c = ch.lower().translate(table)
            out.append(c.upper() if ch.isupper() else c)
        return "".join(out)
    return _MIXED.sub(one, text or "")


def tokens(text: str) -> list[str]:
    """Lowercase word tokens. Dots inside words split too (dr.web -> dr, web)."""
    t = _CAMEL.sub(" ", fix_lookalikes(text or ""))
    t = t.lower().replace("ё", "е")
    out: list[str] = []
    for m in _TOKEN.finditer(t):
        out.extend(p for p in re.split(r"[.]", m.group(0)) if p)
    return out


def cyr2lat(w: str) -> str:
    return "".join(_CYR2LAT.get(c, c) for c in w)


def lat2cyr(w: str) -> str:
    for a, b in _LAT2CYR_MULTI:
        w = w.replace(a, b)
    return "".join(_LAT2CYR.get(c, c) for c in w)


def has_cyr(w: str) -> bool:
    return bool(re.search("[а-я]", w))


def has_lat(w: str) -> bool:
    return bool(re.search("[a-z]", w))


def alias_text(*parts: str) -> str:
    """Extra index words: transliteration, joined camel words, joined neighbour pairs."""
    raw = " ".join(p for p in parts if p)
    toks = tokens(raw)
    extra: list[str] = []
    for w in toks:
        if has_cyr(w) and not has_lat(w):
            extra.append(cyr2lat(w))
        elif has_lat(w) and not has_cyr(w) and len(w) > 2:
            extra.append(lat2cyr(w))
    # joined words: «МойОфис» -> мойофис, «Dr.Web» -> drweb
    for a, b in zip(toks, toks[1:]):
        if len(a) <= 8 and len(b) <= 8:
            extra.append(a + b)
    for w in re.findall(r"\S+", (raw or "").lower().replace("ё", "е")):
        j = re.sub(r"[^0-9a-zа-я]", "", w)
        if j and j not in toks:
            extra.append(j)
    for t in list(toks):
        extra.extend(INDEX_ALIASES.get(t, []))
    if "alse" in toks:
        extra.extend(["astra", "linux", "special", "edition", "астра", "линукс"])
    return " ".join(dict.fromkeys(extra))


def alias_of(tok: str) -> list[str]:
    """Brand aliases of a token, also with a version glued to it («rhel7» = rhel + 7, «win10» = win + 10)."""
    if tok in BRAND_ALIASES:
        return BRAND_ALIASES[tok]
    m = re.fullmatch(r"([a-zа-я]{2,})(\d{1,2})", tok)
    if m and m.group(1) in BRAND_ALIASES:
        return [f"{a} {m.group(2)}" for a in BRAND_ALIASES[m.group(1)]] + [m.group(1)]
    return []


def variants(tok: str) -> list[str]:
    """Search forms of one query token."""
    out = [tok]
    out.extend(alias_of(tok))
    if has_cyr(tok) and not has_lat(tok):
        out.append(cyr2lat(tok))
    elif has_lat(tok) and not has_cyr(tok) and len(tok) > 2:
        out.append(lat2cyr(tok))
    res: list[str] = []
    for v in out:
        for p in v.split():
            if p and p not in res:
                res.append(p)
    return res


def _stem(w: str) -> str:
    """Cut a Russian ending so that «станции» finds «станция»."""
    if has_cyr(w) and len(w) > 5:
        return re.sub(r"(ами|ями|ого|его|ому|ему|ыми|ими|ой|ей|ий|ый|ая|яя|ое|ее|ые|ие|ах|ях|ов|ев|ам|ям|ы|и|а|я|у|ю|е|о)$", "", w)
    return w


def fts_term(v: str) -> str:
    v = _stem(v)
    v = v.replace('"', "")
    if len(v) >= 3:
        return f'"{v}"*'
    return f'"{v}"'


# Conversational words of a client message that never name a product (wave 10, item 1): «хотела» must not reach the
# index, where its transliteration «hotela» matches a hotel module.
FILLER = set("""хотел хотела хотели хотелось хотим хотелосьбы хочется хотят пока только сейчас данный момент меня нас
нам мне вам вас наш наша нашей нашего нашу ваш ваша вашей нашем свой своей своего свою свои это эта
этот эту этой такой такая такую такие также тоже прошу просим подскажите подскажи скажите пожалуйста пожлуйста
здравствуйте здраствуйте добрый день вечер утро спасибо можно можете могли бы будет будут было были был быть
достаточно нужен нужна нужно нужны надо требуется интересует интерисует интересуют интересно вопрос вопросу вопросы
консультация консультацию консультации помощь помочь получить приобрести приобрести приобести приобритении
приобретении приобретение приобретения приобретаем купить закупить закупки закупка заказать заказа оформить
выставить выслать прислать узнать уточнить хотелось какой какая какую какие каким каких который которая которые
сколько стоит стоимость цена цену цены почем стоить будет если чтобы когда где куда как так уже еще ещё очень
именно прямая прямую прямой конкретной конкретный выбору выбор поставку поставка поставки использование
использования пользование пользования организацию организации компании компанию фирму фирмы год года лет
месяц месяца месяцев штук шт один одна одну одно два две три чем что это как где при без под над или но да нет все
вот тут там его ее её их им они она оно мы вы ты он кто зачем почему какой у к о а я""".split())


# Phrases of the client that the feed writes with other words (wave 12, R04b item 6, record 102168: «установочный пакет»
# = the feed's «установочный комплект»). Applied to the query only, never to the index.
PHRASE_SYNONYMS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"установочн\w*\s+(?:пакет|набор|диск|дистрибутив)\w*", re.I), "установочный комплект"),
    (re.compile(r"(?:пакет|набор|дистрибутив)\w*\s+(?:для\s+)?установк\w*", re.I), "установочный комплект"),
]


def normalize_query(query: str) -> str:
    out = query or ""
    for rx, rep in PHRASE_SYNONYMS:
        out = rx.sub(rep, out)
    return out


def query_tokens(query: str) -> list[str]:
    query = normalize_query(query)
    toks = [t for t in tokens(query) if t not in STOP]
    core = [t for t in toks if t not in FILLER]
    return core or toks or tokens(query)


def build_match(toks: list[str], mode: str = "and") -> str:
    """FTS5 MATCH string. Each token is an OR group of its forms; groups join by AND or OR."""
    groups = []
    for t in toks:
        forms = [fts_term(v) for v in variants(t)]
        groups.append("(" + " OR ".join(dict.fromkeys(forms)) + ")")
    return (" AND " if mode == "and" else " OR ").join(groups)


class Speller:
    """Typo fix for query tokens against the index vocabulary."""

    def __init__(self, vocab: list[str]):
        self.by_key: dict[tuple[str, int], list[str]] = {}
        self.vocab = set(vocab)
        for w in vocab:
            if len(w) < 4:
                continue
            self.by_key.setdefault((w[0], len(w)), []).append(w)

    def fix(self, tok: str) -> str | None:
        if tok in self.vocab or len(tok) < 4:
            return None
        cands: list[str] = []
        for d in (-2, -1, 0, 1, 2):
            cands.extend(self.by_key.get((tok[0], len(tok) + d), []))
        m = difflib.get_close_matches(tok, cands, n=1, cutoff=0.75)
        return m[0] if m else None
