"""Mask personal data before any model call. The original text stays in the dialog store.

Masks: e-mail [email] (also spelled out: «ivanov собака mail точка ru», «ivanov at mail dot ru»), phone [тел],
passport series and number [паспорт], postal address [адрес] (index, city, street, house, flat), ИНН [инн], КПП [кпп],
ОГРН/ОГРНИП [огрн], other long numbers [номер], company names with a legal form [компания], person names, signature
lines and job titles [имя].
Product and vendor names stay: an allow-list of brand words comes from the catalog vendors (table `lines`,
column `vendor`, read once from CATALOG_PATH or var/catalog.sqlite) plus a small built-in list.
The rules are conservative: a pair of capitalised words is a name only with a known first name or a surname ending.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<!\w)(?:\+7|\+374|8)[\s\-]*\(?\d{3}\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
                      r"|(?<!\w)\+\d{10,14}(?!\d)")
# a phone with any other country code: «+374 91 123456», «+1 212 555 0100», «+49 30 1234567» (8-15 digits)
INTL_PHONE_RE = re.compile(r"(?<![\w+])\+[1-9]\d{0,2}(?:[\s\-]*\(?\d{1,4}\)?){1,5}(?![\w-])")
# СНИЛС: «123-456-789 01», «123 456 789 01», «123-456-789-01», or «СНИЛС 12345678901»
SNILS_RE = re.compile(r"(?<![\w-])\d{3}[- ]\d{3}[- ]\d{3}[- ]\d{2}(?![\w-])")
SNILS_LABEL_RE = re.compile(r"(СНИЛС\s*[:№]?\s*)\d{11}(?!\d)", re.I)
# a bank card: 16 digits, plain or in groups of 4; masked only when the Luhn check passes (articles stay)
CARD_RE = re.compile(r"(?<![\w-])\d{4}([ -]?)\d{4}\1\d{4}\1\d{4}(?![\w-])")
# a Telegram nick: «@ivan_petrov» (an e-mail is masked before this rule)
NICK_RE = re.compile(r"(?<![\w.@])@[A-Za-z][A-Za-z0-9_]{3,31}(?!\w|@|\.\w)")
NUMBER_RE = re.compile(r"(?<![\w.])\d{10,20}(?![\w])")


def luhn_ok(digits: str) -> bool:
    d = [int(c) for c in re.sub(r"\D", "", digits)][::-1]
    if len(d) < 13:
        return False
    s = sum(x if i % 2 == 0 else (2 * x - 9 if 2 * x > 9 else 2 * x) for i, x in enumerate(d))
    return s % 10 == 0


def _intl_phone(m: re.Match) -> str:
    n = len(re.sub(r"\D", "", m.group(0)))
    return "[тел]" if 8 <= n <= 15 else m.group(0)


def _card(m: re.Match) -> str:
    return "[карта]" if luhn_ok(m.group(0)) else m.group(0)
KPP_RE = re.compile(r"(КПП\s*[:№]?\s*)\d{9}(?!\d)", re.I)
INN_RE = re.compile(r"(ИНН\s*[:№]?\s*)(?:\d{12}|\d{10})(?!\d)", re.I)
OGRN_RE = re.compile(r"(ОГРН(?:ИП)?\s*[:№]?\s*)(?:\d{15}|\d{13})(?!\d)", re.I)
INN_KPP_RE = re.compile(r"(?<![\w.])(?:\d{12}|\d{10})\s*/\s*\d{9}(?!\d)")
# an e-mail spelled out in words: «ivanov собака mail точка ru», «ivanov at mail dot ru», «petrov(at)yandex(dot)ru»
SPELLED_EMAIL_RE = re.compile(
    r"[\w.+-]{2,}\s*(?:\(at\)|\[at\]|\{at\}|\s(?:at|собака|собачка|эт)\s)\s*[\w-]{2,}"
    r"(?:\s*(?:\(dot\)|\[dot\]|\{dot\}|\s(?:dot|точка)\s|\.)\s*[\w-]{2,})+", re.IGNORECASE)
# passport: «паспорт 45 10 123456», «серия и номер 4510 123456», «Паспорт: 4510 № 123456», a bare «4510 123456»
PASSPORT_RE = re.compile(
    r"(?:паспорт\w*|серия(?:\s+и\s+номер)?|сер\.)\s*(?:рф\s*)?[:№-]?\s*(?:серия\s*)?"
    r"(?<!\d)\d{2}\s?\d{2}\s*(?:№|номер|n)?\s*\d{6}(?!\d)"
    r"|(?<![\d/])(?:\d{2}\s\d{2}|\d{4})(?:\s+|\s*№\s*)\d{6}(?![\d/])", re.IGNORECASE)
_STREET = (r"(?:ул\.|улица|пр-т|пр\.|проспект|пер\.|переулок|ш\.|шоссе|наб\.|набережная|бул\.|бульвар|б-р|"
           r"пл\.|площадь|мкр\.?|микрорайон|проезд|тупик|аллея)")
# a postal address: [index,] [г. City,] street + name, house [, building] [, flat / office]
ADDRESS_RE = re.compile(
    r"(?:(?<!\d)\d{6}(?!\d)\s*,?\s*)?(?:(?:г\.|город)\s*[А-ЯЁ][\w-]+\s*,?\s*)?"
    + _STREET + r"\s*[А-ЯЁA-Z0-9][\w .-]{0,40}?\s*,?\s*(?:д\.|дом)\s*\d+[а-яА-Я]?(?:/\d+)?"
    r"(?:\s*,?\s*(?:корп\.|корпус|к\.|стр\.|строение)\s*\d+)?"
    r"(?:\s*,?\s*(?:кв\.|квартира|оф\.|офис|пом\.|помещение)\s*\d+)?", re.IGNORECASE)
INDEX_CITY_RE = re.compile(r"(?<!\d)\d{6}(?!\d)\s*,\s*(?:г\.|город)?\s*[А-ЯЁ][а-яё-]+", re.IGNORECASE)

# ---------------------------------------------------------------- word lists
_FIRST_NAMES = """
Александр Алексей Анатолий Андрей Антон Аркадий Арсений Артём Артем Артур Богдан Борис Вадим Валентин Валерий
Василий Виктор Виталий Владимир Владислав Вячеслав Георгий Глеб Григорий Давид Даниил Данил Денис Дмитрий Евгений
Егор Елисей Ефим Захар Иван Игорь Илья Иосиф Кирилл Константин Лев Леонид Максим Марат Марк Матвей Мирон Михаил
Назар Никита Николай Олег Павел Пётр Петр Платон Роберт Роман Ростислав Руслан Савелий Святослав Семён Семен Сергей
Станислав Степан Тарас Тимофей Тимур Фёдор Федор Феликс Филипп Эдуард Эльдар Эмиль Эрик Юрий Яков Ярослав Альберт
Вениамин Всеволод Геннадий Герман Рафаэль Ринат Рустам Айдар Азат Ильдар Тагир Рамиль Шамиль Мурат Магомед Нарек
Арам Ашот Армен Тигран Гамлет Карен Давит Самвел Гурген Ваган Левон Аркадий Афанасий Демид Лука Прохор Родион
Саша Саня Шура Лёша Леша Алёша Алеша Андрюша Антоша Боря Вадик Валера Вася Витя Вова Володя Влад Слава Гоша Жора
Гриша Даня Дима Женя Ваня Илюша Кирюша Костя Лёва Лёня Леня Макс Миша Коля Паша Петя Рома Серёжа Сережа Стас Стёпа
Тёма Тема Федя Юра Ярик Толя Гена Эдик Сёма Сеня Тимоша Миля
Александра Алёна Алена Алина Алиса Алла Анастасия Ангелина Анжела Анна Антонина Арина Валентина Валерия Варвара
Вера Вероника Виктория Галина Дарья Диана Ева Евгения Екатерина Елена Елизавета Жанна Зинаида Злата Зоя Инна Ирина
Карина Кира Клавдия Кристина Ксения Лариса Лидия Лилия Любовь Людмила Маргарита Марина Мария Милана Надежда Наталья
Наталия Нина Оксана Олеся Ольга Полина Раиса Регина Светлана София Софья Таисия Тамара Татьяна Ульяна Эльвира Эмилия
Юлия Яна Ярослава Василиса Майя Мила Нелли Римма Снежана Стефания Эвелина Эльмира Ася Аля Гаяне Анаит Ани Лусине
Ануш Луиза Нонна Фаина Элина Элла Динара Гульнара Альбина Асель Камила Лейла Зарина Мадина Мариам Анжелика Эмма
Аня Катя Лена Маша Наташа Настя Оля Света Таня Юля Ира Даша Галя Люда Надя Вика Лиза Ксюша Соня Поля Валя Лера
Рита Тоня Зина Лида Люба Тома Нюра Варя Ульяша Алёнка Маруся Катюша Танюша Леночка Анечка Олечка
"""
FIRST_NAMES = {w.lower() for w in _FIRST_NAMES.split()}

# capitalised words that are never a name in a shop chat: greetings, asks, places, months, product words
_COMMON = """
Добрый Доброе Доброй День Вечер Утро Здравствуйте Здравствуй Привет Приветствую Спасибо Благодарю Пожалуйста
Нужен Нужна Нужно Нужны Подскажите Скажите Помогите Хотим Хочу Хотел Хотела Есть Можно Какой Какая Какие Какое
Сколько Цена Цены Стоимость Срок Купить Куплю Заказать Интересует Прошу Просим Уточните Вопрос Ответ Здесь Тут
Москва Россия Санкт Петербург Казань Новосибирск Екатеринбург Ереван Самара Ростов Краснодар Пермь Уфа Омск Минск
Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь Января Февраля Марта Апреля Мая
Июня Июля Августа Сентября Октября Ноября Декабря Понедельник Вторник Среда Четверг Пятница Суббота Воскресенье
Лицензия Лицензии Антивирус Сервер Офис Стандартный Расширенный Профессиональный Корпоративный Базовый Продление
Защита Подписка Ключ Магазин Админ Плагин Домен Логин Компания Организация Отдел Город Область Край Республика
Линукс Виндовс Касперский Касперского Битрикс Астра Доктор Веб Яндекс Сбер Контур Гарда Солар Континент
"""
COMMON = {w.lower() for w in _COMMON.split()}

# brand words kept with no catalog (and always): vendors and products the shop sells
_BUILTIN_BRANDS = """
касперского касперский kaspersky лаборатория доктор веб dr.web drweb 1с 1с-битрикс битрикс битрикс24 астра
астра-линукс криптопро криптоком мойофис р7 р7-офис р7-офис. microsoft windows exchange office софтлайн softline
яндекс сбер контур код безопасности инфотекс vipnet positive гарда солар ред альт базальт росплатформа
"""
LEGAL_FORMS = ("ФГБОУ", "ФГАОУ", "ФГБУ", "ФГУП", "ФКУ", "ГБОУ", "ГБУЗ", "ГАУЗ", "ГБУ", "ГУП", "ГКУ", "ГАУ", "МБОУ",
               "МАОУ", "МКОУ", "МБДОУ", "МАДОУ", "МБУ", "МКУ", "МАУ", "МУП", "ООО", "ОАО", "ЗАО", "ПАО", "НАО", "АО",
               "ИП", "АНО", "НКО", "ТОО", "ЧУ", "ОДО")
_GENERIC = {f.lower() for f in LEGAL_FORMS} | set("""
группа компания компании корпорация центр системы система технологии технология решения плюс софт сервис сервисы
сервисные лаборатория разработка программы лицензии и the of inc inc. ltd ltd. llc llc. corp corp. corporation
co co. gmbh ag sa pty limited group software systems solutions technologies design development computers company
international, international ранее россия россии рус ру
""".split()) - {"лаборатория"}

SURNAME_RE = re.compile(r"(?:ов|ев|ёв|ова|ева|ёва|ин|ина|ын|ына|ский|цкий|ская|цкая|ян|янц|енко|ук|юк|швили|дзе)$")
ADJ_RE = re.compile(r"(?:ый|ий|ой|ая|яя|ое|ее|ые|ие)$")

CAP = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
INIT = r"[А-ЯЁ]\."

# ---------------------------------------------------------------- allow-list from the catalog
_allow: set[str] | None = None
_allow_lock = threading.Lock()


def _tokens(text: str) -> list[str]:
    return [t.strip(".,;:()«»\"'“”").lower() for t in re.findall(r"[\w.\-]+", text or "")]


def _load_allow() -> set[str]:
    words = set(_BUILTIN_BRANDS.split())
    try:
        path = os.getenv("CATALOG_PATH") or "var/catalog.sqlite"
        if os.path.exists(path):
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                rows = con.execute("SELECT DISTINCT vendor FROM lines WHERE vendor IS NOT NULL").fetchall()
            finally:
                con.close()
            for (vendor,) in rows:
                v = str(vendor).strip()
                if not v or v.upper().startswith("ИП "):  # a person's name, not a brand
                    continue
                for t in _tokens(v):
                    if len(t) >= 2 and t not in _GENERIC and t not in FIRST_NAMES and not t.isdigit():
                        words.add(t)
    except Exception:  # noqa: BLE001  no catalog: the built-in list is enough
        pass
    return words


def allow_words() -> set[str]:
    global _allow
    if _allow is None:
        with _allow_lock:
            if _allow is None:
                _allow = _load_allow()
    return _allow


def reset_allow() -> None:
    """Forget the cached allow-list (tests, catalog refresh)."""
    global _allow
    _allow = None


def _is_brand(word: str) -> bool:
    return word.lower().strip(".,;:«»\"'") in allow_words()


def _never_name(word: str) -> bool:
    w = word.lower()
    return w in COMMON or _is_brand(word)


# ---------------------------------------------------------------- numbers
def _number(m: re.Match) -> str:
    n = len(m.group(0))
    return "[инн]" if n in (10, 12) else "[огрн]" if n in (13, 15) else "[номер]"


def _mask_numbers(text: str) -> str:
    text = KPP_RE.sub(r"\1[кпп]", text)
    text = INN_RE.sub(r"\1[инн]", text)
    text = OGRN_RE.sub(r"\1[огрн]", text)
    text = INN_KPP_RE.sub("[инн]/[кпп]", text)
    return NUMBER_RE.sub(_number, text)


# ---------------------------------------------------------------- companies
_FORM = "|".join(LEGAL_FORMS)
_QUOTED = r"\\?\"[^\"\\\n]{1,80}\\?\"|«(?:[^«»\n]|«[^«»\n]*»){1,80}»+|“[^”\n]{1,80}”|'[^'\n]{1,80}'"
_TOKEN = r"(?:№\s?\d+|[А-ЯЁ]\.\s?[А-ЯЁ]\.|[A-ZА-ЯЁ0-9][\w\-]*\.?)"
COMPANY_RE = re.compile(rf"(?<![\w«\"])(?:{_FORM})(?![\w])\s*(?:(?P<q>{_QUOTED})|(?P<u>{_TOKEN}(?:[ \t]{_TOKEN}){{0,3}}))")


def _company(m: re.Match) -> str:
    name = m.group("q") or m.group("u") or ""
    toks = [t for t in _tokens(name) if t]
    if any(t in allow_words() for t in toks):
        return m.group(0)
    if m.group("u") and not m.group("q"):
        # an unquoted name: the first token must look like a name, not a placeholder or a plain number
        if not re.match(r"[A-ZА-ЯЁ0-9]", name) or name.isdigit():
            return m.group(0)
    return "[компания]"


# ---------------------------------------------------------------- names
FIO_PATR_RE = re.compile(rf"(?:\b(?P<lead>{CAP})\s+)?\b(?P<n>{CAP})\s+"
                         rf"(?P<p>[А-ЯЁ][а-яё]+(?:ович|евич|ьич)(?:а|у|ем|е)?|[А-ЯЁ][а-яё]+(?:овн|евн|ичн)(?:а|ы|е|у|ой))\b(?:\s+(?P<s>{CAP})\b)?")
SURNAME_INIT_RE = re.compile(rf"\b(?P<s>{CAP})\s+(?P<i>{INIT}\s?(?:{INIT})?)(?![\w])")
INIT_SURNAME_RE = re.compile(rf"(?<![\w.])(?P<i>{INIT}\s?(?:{INIT}\s?)?)(?P<s>{CAP})\b")
PAIR_RE = re.compile(rf"\b(?P<a>{CAP})\s+(?P<b>{CAP})\b")
CALLED_RE = re.compile(r"(?i)(меня\s+зовут\s+|моё\s+имя\s+|мое\s+имя\s+)"
                       r"([A-Za-zА-ЯЁа-яё][\w\-]*(?:\s+[A-ZА-ЯЁ][\w\-]*){0,2}|(?:" + INIT + r"\s?){1,2}" + CAP + r")")
# a single first name after «это»: «это Ольга», «Здравствуйте, это Дмитрий» (only a known first name)
ETO_RE = re.compile(rf"(?i:(?<![\w])это)\s+(?P<n>{CAP})(?![\w-])")
# a single first name after a sign-off on the same line: «С уважением, Сергей»
SIGN_NAME_RE = re.compile(rf"(?i:с\s+уважением)\s*,?[ \t]*(?P<n>{CAP})(?![\w-])")
CONTACT_RE = re.compile(r"(?i)(контактное\s+лицо\s*[:\-–—]?\s*)([^,;\n\[]+)")
SIGN_RE = re.compile(r"(?i)с\s+уважением\s*,?")
TITLE_RE = re.compile(r"(?i)^(?:главн|ведущ|старш|младш|генеральн|финансов|коммерческ|техническ|исполнительн|"
                      r"заместител|зам\b|помощник|руководител|начальник|менеджер|специалист|инженер|бухгалтер|"
                      r"директор|администратор|юрист|экономист|закупщик|аналитик|ит[- ]?директор|системн|отдел|"
                      r"head|manager|director|cio|cto|ceo|cfo)")


def _surname_like(w: str) -> bool:
    return len(w) >= 4 and bool(SURNAME_RE.search(w.lower())) and not _never_name(w)


def _fio_patr(m: re.Match) -> str:
    """Name + patronymic, with a surname before or after it: «Иванов Иван Иванович», «Иван Иванович Иванов»."""
    lead, n, tail = m.group("lead"), m.group("n"), m.group("s")
    if _is_brand(n) or n.lower() in COMMON:
        return m.group(0)
    left = lead + " " if lead and (_never_name(lead) or not _surname_like(lead)) else ""
    right = " " + tail if tail and (_never_name(tail) or not _surname_like(tail)) else ""
    return left + "[имя]" + right


def _surname_init(m: re.Match) -> str:
    s, i = m.group("s"), m.group("i")
    if _never_name(s) or not (i.count(".") == 2 or _surname_like(s)):
        return m.group(0)
    return "[имя]"


def _init_surname(m: re.Match) -> str:
    s, i = m.group("s"), m.group("i")
    if _never_name(s) or not (i.count(".") == 2 or _surname_like(s)):
        return m.group(0)
    return "[имя]"


def _pair(m: re.Match) -> str:
    a, b = m.group("a"), m.group("b")
    if _never_name(a) or _never_name(b):
        return m.group(0)
    al, bl = a.lower(), b.lower()
    if al in FIRST_NAMES or bl in FIRST_NAMES and _surname_like(a):
        return "[имя]"
    if _surname_like(b) and not ADJ_RE.search(al):
        return "[имя]"
    return m.group(0)


def _called(m: re.Match) -> str:
    words = m.group(2).split()
    if _is_brand(words[0]):
        return m.group(0)
    return m.group(1) + "[имя]"


def _contact(m: re.Match) -> str:
    val = m.group(2).rstrip()
    tail = m.group(2)[len(val):]
    if not val or val.startswith("["):
        return m.group(0)
    return m.group(1) + "[имя]" + tail


def _name_line(line: str) -> bool:
    words = line.split()
    if not 1 <= len(words) <= 4:
        return False
    for w in words:
        w = w.strip(",.")
        if not w or _never_name(w):
            return False
        if not (re.fullmatch(r"[A-ZА-ЯЁ][\w\-]*", w) or re.fullmatch(r"(?:[A-ZА-ЯЁ]\.){1,2}", w)):
            return False
    return True


def _mask_signature(text: str) -> str:
    m = SIGN_RE.search(text)
    if not m:
        return text
    head, rest = text[:m.end()], text[m.end():]
    lines = rest.split("\n")
    out, stopped = [], False
    for k, line in enumerate(lines):
        s = line.strip()
        if stopped or k > 7:
            out.append(line)
            continue
        if not s:
            out.append(line)
            continue
        if TITLE_RE.match(s) and len(s.split()) <= 8:
            out.append(line[:len(line) - len(line.lstrip())] + "[имя]")
        elif _name_line(s):
            out.append(line[:len(line) - len(line.lstrip())] + "[имя]")
        elif re.search(r"\[(?:тел|email|инн|кпп|огрн|номер|компания|имя|адрес|паспорт)\]|https?://|www\.|тел|моб|e-?mail|почта",
                       s, re.I) or COMPANY_RE.search(s):
            out.append(line)
        else:
            out.append(line)
            stopped = True
    return head + "\n".join(out)


def _first_name_only(m: re.Match) -> str:
    n = m.group("n")
    if n.lower() not in FIRST_NAMES or _never_name(n):
        return m.group(0)
    return m.group(0)[:m.start("n") - m.start(0)] + "[имя]"


def _mask_names(text: str) -> str:
    text = CALLED_RE.sub(_called, text)
    text = CONTACT_RE.sub(_contact, text)
    text = _mask_signature(text)
    text = FIO_PATR_RE.sub(_fio_patr, text)
    text = SURNAME_INIT_RE.sub(_surname_init, text)
    text = INIT_SURNAME_RE.sub(_init_surname, text)
    text = PAIR_RE.sub(_pair, text)
    # single first names last, so a full name «Наталья Орлова» goes as one [имя] through the rules above
    text = ETO_RE.sub(_first_name_only, text)
    return SIGN_NAME_RE.sub(_first_name_only, text)


def mask_pii(text: str) -> str:
    text = EMAIL_RE.sub("[email]", text or "")
    text = SPELLED_EMAIL_RE.sub("[email]", text)
    text = NICK_RE.sub("[ник]", text)
    text = CARD_RE.sub(_card, text)
    text = PHONE_RE.sub("[тел]", text)
    text = INTL_PHONE_RE.sub(_intl_phone, text)
    text = SNILS_LABEL_RE.sub(r"\1[снилс]", text)
    text = SNILS_RE.sub("[снилс]", text)
    text = ADDRESS_RE.sub("[адрес]", text)
    text = INDEX_CITY_RE.sub("[адрес]", text)
    text = PASSPORT_RE.sub("[паспорт]", text)
    text = _mask_numbers(text)
    text = COMPANY_RE.sub(_company, text)
    return _mask_names(text)
