"""Licence unit of an offer and of a product line: what ONE шт. of the price counts. No model.

Sources, in this order (unit_source):
- «param»: the band params of the feed («К-во узлов» -> node, «К-во пользователей до» -> user) and «Модель
  лицензирования» = ПК / Мобильное устройство;
- «name»: words of the offer name («Конкурентное подключение» -> session, «Количество компьютеров» -> device,
  «на 50 ПК» -> workstation, «почтовых ящиков» -> mailbox, «на 1 сервер» -> server, «на ядро» -> core);
- «vendor_rule»: VENDOR_RULES below, for lines whose names do not say it (AnyDesk, TeamViewer: per administrator seat;
  Radmin: per remote computer; CAD and design tools: per workstation or user);
- «unknown»: no source. Then the agent asks what the licence counts and gives no total for another unit.
The feed says the unit rarely: «Модель лицензирования» is empty for 127,530 of 127,828 offers (2026-11-25).
"""
from __future__ import annotations

import re

UNIT_LABEL = {
    "workstation": "рабочее место (ПК)", "node": "узел (защищаемое устройство)", "user": "пользователь",
    "mailbox": "почтовый ящик", "server": "сервер", "core": "ядро или процессор", "device": "устройство (компьютер)",
    "admin": "рабочее место администратора (оператора)", "session": "одновременное подключение (сессия)",
    "organization": "организация (площадка)", "piece": "штука (товар)", "unknown": "в фиде не указано",
}
UNIT_QUESTION = {
    "server": "Сколько серверов (или узлов серверной части) нужно? Обычно серверная часть одна, состав подтвердит менеджер.",
    "core": "Сколько ядер (процессоров) на серверах, где будет работать продукт?",
    "organization": "Лицензия считается на организацию (сайт или портал): нужна одна лицензия?",
    "admin": "Сколько администраторов (рабочих мест оператора) нужно?",
    "session": "Сколько одновременных подключений (сессий) нужно?",
    "unknown": "Сколько лицензий нужно и на что считается лицензия: на пользователя, на компьютер или на сервер?",
}
# Units that a count of computers or people does NOT give: the client's number for another unit is never multiplied.
ASK_UNITS = {"admin", "session"}
# Units of the server side (wave 11): the client's count of people, PCs or client licences is never their quantity.
SERVER_SIDE_UNITS = {"server", "core", "organization"}
# Units that count the same thing for the client's number.
GROUPS = [{"workstation", "device", "node"}, {"user", "mailbox"}, {"admin"}, {"session"}, {"server"}, {"core"},
          {"organization"}, {"piece"}]

NAME_RULES: list[tuple[re.Pattern, str]] = [
    # wave 11 (record 102605): the server side of a VDI or a gateway product is ONE licence per server, never × users
    (re.compile(r"балансировщик\w*|load[ -]balancer|брокер\w* (?:подключ|соединен)|сервер\w* управлени|"
                r"серверн\w* част|server part", re.I), "server"),
    (re.compile(r"конкурентн\w* (?:подключ|лиценз)|одновременн\w* (?:подключ|сесси|соединен)|concurrent|"
                r"\bсесси[йяи]\b|\bsessions?\b", re.I), "session"),
    (re.compile(r"администратор\w*|\bоператор(?:а|ов|ы)?\b|\bтехник(?:ов|ам)?\b|technicians?\b|рабоч\w* мест\w* оператор", re.I), "admin"),
    (re.compile(r"почтов\w* (?:ящик|адрес)|mailbox", re.I), "mailbox"),
    (re.compile(r"\bядр|\bядер\b|\bпроцессор|\bсокет|\bcpu\b|\bcores?\b|\bsockets?\b|per processor", re.I), "core"),
    (re.compile(r"на (?:\d+ |один |одном )?сервер|за сервер|per server|количеств\w* серверов|серверн\w* лиценз|"
                r"управляющ\w* сервер", re.I), "server"),
    (re.compile(r"количеств\w* компьютеров|устройств|\bdevices?\b|компьютер", re.I), "device"),
    (re.compile(r"\bпк\b|рабоч\w* (?:мест|станц)|workstations?|\bарм\b", re.I), "workstation"),
    (re.compile(r"\bузл|\bузел|\bnodes?\b", re.I), "node"),
    (re.compile(r"пользовател|\busers?\b|сотрудник|учетн\w* запис|per user|разработчик|developer", re.I), "user"),
    (re.compile(r"на организацию|site licen[cs]e|на предприятие|на площадку|холдинг|управлени\w* сайт\w*|"
                r"корпоративн\w* портал", re.I), "organization"),
]

# (regex on «vendor title», unit): lines whose offer names do not say the unit (checked on the feed, 2026-11-26).
VENDOR_RULES: list[tuple[re.Pattern, str]] = [
    # 1С-Битрикс site and portal editions (Старт, Бизнес, Enterprise): one licence = one site or portal (wave 11,
    # «Notion на 20 человек» gave 1С-Битрикс Enterprise × 20); the cloud Битрикс24 tariffs are not this rule
    (re.compile(r"^(?!.*битри[кc]с?24).*1с-битри[кc]", re.I), "organization"),
    (re.compile(r"anydesk|teamviewer|тимвьюер", re.I), "admin"),            # licence = user seat of the operator
    (re.compile(r"radmin|litemanager|rms удал", re.I), "device"),          # per remote computer
    (re.compile(r"rudesktop", re.I), "session"),
    (re.compile(r"компас|nanocad|нанокад|autocad|renga|t-flex|solidworks|revit|archicad|bricscad|zwcad", re.I), "workstation"),
    (re.compile(r"vmix|adobe|corel|pixso|movavi|affinity|davinci", re.I), "user"),
    # desktop Windows and boxed Office: one licence = one computer (wave 9, r-101103 «Windows 11 Pro для 20 ПК»)
    (re.compile(r"^(?!.*(?:server|сервер|\bcal\b|\brds\b|365)).*\bwindows (?:10|11)\b", re.I), "workstation"),
    (re.compile(r"^(?!.*(?:server|сервер|\bcal\b|365)).*\boffice (?:20(?:16|19|21|24)|ltsc|home|для дома)", re.I),
     "workstation"),
]


def unit_from_text(text: str | None) -> str | None:
    """The unit a text names (an offer name, or the client's word: «ПК», «администраторов», «сессий»), else None."""
    for rx, kind in NAME_RULES:
        if text and rx.search(text):
            return kind
    return None


def offer_unit(name: str, params: dict[str, list[str]] | None, band_unit: str | None, product_type: str | None,
               vendor: str = "", title: str = "") -> tuple[str, str]:
    """(unit_kind, unit_source) of one offer."""
    if product_type == "hardware":
        return "piece", "param"
    model = " ".join((params or {}).get("Модель лицензирования", [])).lower()
    if "пк" in model.split():
        return "workstation", "param"
    if "мобильн" in model:
        return "device", "param"
    kind = unit_from_text(name)
    if kind:
        return kind, "name"
    if band_unit == "nodes":
        return "node", "param"
    if band_unit == "users":
        return "user", "param"
    for rx, k in VENDOR_RULES:
        if rx.search(f"{vendor} {title} {name}"):
            return k, "vendor_rule"
    return "unknown", "unknown"


def same_unit(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return a == b or any(a in g and b in g for g in GROUPS)
