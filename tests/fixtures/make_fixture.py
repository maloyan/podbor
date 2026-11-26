"""Build tests/fixtures/feed_small.xml from the full feed.

Usage: uv run python tests/fixtures/make_fixture.py data/feed.xml tests/fixtures/feed_small.xml

Copies the shop header with the full <categories> block, then real offers
of some named lines (all offers) and samples of others. Deterministic.
"""
import re
import sys
import xml.etree.ElementTree as ET

# (bucket, regex on vendor + name, max offers; None = all)
BUCKETS = [
    ("mdaemon_server", r"^MDaemon Technologies.*MDaemon (Messaging Server )?\(", None),
    ("mdaemon_sgw", r"^MDaemon Technologies.*Security Gateway", 15),
    ("kes_std", r"Kaspersky Endpoint Security для бизнеса Стандартный", None),
    ("kes_ext", r"Kaspersky Endpoint Security для бизнеса Расширенный(?! Плюс)", None),
    ("ks_mail", r"Kaspersky Security для почтовых серверов", 30),
    ("drweb_kz", r"^Доктор Веб .*Комплексная защита", 40),
    ("drweb_home", r"^Доктор Веб .*Security Space", 8),
    ("redos", r"^РЕД СОФТ .*РЕД ОС", 30),
    ("alt_ws", r"^BaseALT .*Альт Рабочая станция", 25),
    ("myoffice", r"^МойОфис ", 30),
    ("r7", r"^АО «Р7» ", 20),
    ("astra", r"^Группа Астра .*Astra Linux", 30),
    ("communigate", r"CommuniGate", 15),
    ("ms_office", r"Microsoft Office", 10),
    # fix wave 2 (price unit, family, editions, search, analogs)
    ("ms_visio", r"Microsoft Visio", 12),
    ("astra_18", r"^Группа Астра Astra Linux Special Edition»? 1\.8, [xх]86-64, .*(Орел|Воронеж)", 140),
    ("ksos", r"Kaspersky Small Office Security", 60),
    ("kes_ext_q", r"KL4867RAQ", None),
    ("kompas_v25", r"КОМПАС-График V25", 40),
    ("rutoken", r"^Актив .*Рутокен", 30),
    ("worksdpad", r"WorksPad", 8),
    ("r7_office", r"Р7-Офис", 20),
    ("myoffice_std", r"МойОфис Стандартный", 20),
    ("bitrix24", r"Битрикс24", 10),
    ("cryptopro_csp", r"КриптоПро CSP", 15),
    ("autocad", r"Autodesk AutoCAD(?! LT)", 10),
    ("win11", r"Windows 11", 15),
    ("red_os_ws", r"РЕД ОС.*(Рабоч|рабоч)", 30),
    ("alt_ws_11", r"Альт Рабочая станция 11", 30),
]
# Single offers named by the jurors and the price unit study (docs/PRICE_UNIT.md).
IDS = {
    "473586", "473568", "228244", "38645", "356893", "5317", "48475", "512513", "345753", "488805",
    "489916", "489917", "489918", "489919", "489920", "489921", "534943", "534944", "19577", "477652",
    "503609", "503614", "248970", "4857", "434393", "434394", "286232", "224311", "413847", "477550", "229556",
}
EXTRA = {"hardware": 20, "price0": 20, "cut": 20}
# Fix wave 4 (eval/TRIAGE.md): checked only for offers that no rule above takes, so the older content stays the same.
BUCKETS_W4 = [
    ("csp_all", r"КриптоПро CSP", None),
    ("kriptoarm", r"КриптоАРМ", 20),
    ("drweb_ac", r"Доктор Веб Антивирус \+ Центр Управления", None),
    ("drweb_sss", r"Dr\.Web Server Security Suite", 40),
    ("kes_cloud", r"Kaspersky Endpoint Security Cloud", None),
    ("kts_biz", r"Kaspersky Total Security для бизнеса", 10),
    ("kes_ext_plus", r"Kaspersky Endpoint Security для бизнеса Расширенный Плюс", 20),
    ("photoshop", r"Adobe Photoshop", 30),
    ("ksos_all", r"Kaspersky Small Office Security", None),
]
IDS_W4: set[str] = set()
# Fix wave 6 (owner-juror facts): taken only when no rule above takes the offer, so older content stays the same.
BUCKETS_W6 = [
    ("spamfighter_exch", r"SPAMfighter Exchange", None),  # per-seat ladder 5-9 .. 1750-2499 + open top «от 2500 шт.»
    ("flashback_sdk5", r"Blueberry Software FlashBack SDK 5 \(лицензия Commercial\)", None),  # price falls with users
    ("solar_webproxy", r"Solar webProxy версии 4", 12),  # open top tier «от 20001 шт.» + registry number
    ("maxpatrol_epp", r"MaxPatrol Endpoint Protection Platform", None),  # renewal only
    ("ms_win_srv_2019", r"Windows Server Standard 2019", None),
    ("ms_office_2019_2024", r"Microsoft Office (?:Standard|Professional Plus|для дома(?: и бизнеса)?) (?:2019|2024)", None),
    ("kts_biz_all", r"Kaspersky Total Security для бизнеса", None),
]
IDS_W6 = {"377116", "353874", "380385", "380389", "503755", "490128", "490129", "490130"}
# Fix wave 7 (owner-juror facts): MDaemon add-on lines next to the server, Dr.Web packs for 50 and 60 seats.
BUCKETS_W7 = [
    ("mdaemon_activesync", r"^MDaemon Technologies.*MDaemon ActiveSync \(лицензия на 1 год\)", 6),
    ("mdaemon_connector", r"^MDaemon Technologies.*MDaemon Connector for Outlook \(лицензия на 1 год\)", 6),
    ("mdaemon_av", r"^MDaemon Technologies.*MDaemon AntiVirus \(лицензия на \d года?\)", 6),
    ("msi_board", r"Материнская плата MSI", 3),
]
IDS_W7 = {"229556", "229557", "521938", "5320", "535670", "411567", "298568", "313567", "439345",
          # items 9-15: remote access units, school antivirus for 150 seats, Revit with no price
          "402265", "402266", "402267", "173820", "173821", "173822", "487234", "518158", "518159", "451862",
          "5004", "413709", "229562", "5322", "4926", "4939", "4940", "4995", "4996", "11680", "11681", "528081"}


def main(src: str, dst: str) -> None:
    head = []
    with open(src, encoding="utf-8") as f:
        for line in f:
            head.append(line)
            if "<offers>" in line:
                break
    pats = [(b, re.compile(rx, re.I), cap) for b, rx, cap in BUCKETS]
    pats_w4 = [(b, re.compile(rx, re.I), cap) for b, rx, cap in BUCKETS_W4]
    pats_w6 = [(b, re.compile(rx, re.I), cap) for b, rx, cap in BUCKETS_W6]
    pats_w7 = [(b, re.compile(rx, re.I), cap) for b, rx, cap in BUCKETS_W7]
    counts = ({b: 0 for b, _, _ in BUCKETS + BUCKETS_W4 + BUCKETS_W6 + BUCKETS_W7} | {k: 0 for k in EXTRA}
              | {"ids": 0, "ids_w4": 0, "ids_w6": 0, "ids_w7": 0})
    out = []
    for _, el in ET.iterparse(src, events=("end",)):
        if el.tag != "offer":
            continue
        name = el.findtext("name") or ""
        vendor = el.findtext("vendor") or ""
        text = vendor + " " + name
        take = "ids" if el.get("id") in IDS else None
        for b, rx, cap in ([] if take else pats):
            if rx.search(text) and (cap is None or counts[b] < cap):
                take = b
                break
        if take is None:
            ptype = ""
            for p in el.findall("param"):
                if p.get("name") == "Тип продукта":
                    ptype = p.text or ""
            price = float(el.findtext("price") or 0)
            if ptype == "электроника" and counts["hardware"] < EXTRA["hardware"] and int(el.get("id")) % 7 == 0:
                take = "hardware"
            elif name.rstrip().endswith(",") and counts["cut"] < EXTRA["cut"] and int(el.get("id")) % 5 == 0:
                take = "cut"
            elif price == 0 and counts["price0"] < EXTRA["price0"] and int(el.get("id")) % 11 == 0:
                take = "price0"
        if take is None:
            take = "ids_w4" if el.get("id") in IDS_W4 else None
            for b, rx, cap in ([] if take else pats_w4):
                if rx.search(text) and (cap is None or counts[b] < cap):
                    take = b
                    break
        if take is None:
            take = "ids_w6" if el.get("id") in IDS_W6 else None
            for b, rx, cap in ([] if take else pats_w6):
                if rx.search(text) and (cap is None or counts[b] < cap):
                    take = b
                    break
        if take is None:
            take = "ids_w7" if el.get("id") in IDS_W7 else None
            for b, rx, cap in ([] if take else pats_w7):
                if rx.search(text) and (cap is None or counts[b] < cap):
                    take = b
                    break
        if take:
            counts[take] += 1
            out.append(ET.tostring(el, encoding="unicode"))
        el.clear()
    with open(dst, "w", encoding="utf-8") as f:
        f.writelines(head)
        for o in out:
            f.write(o.strip() + "\n")
        f.write("</offers>\n\t</shop>\n</yml_catalog>\n")
    print(counts, "total", len(out))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
