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
]
EXTRA = {"hardware": 20, "price0": 20, "cut": 20}


def main(src: str, dst: str) -> None:
    head = []
    with open(src, encoding="utf-8") as f:
        for line in f:
            head.append(line)
            if "<offers>" in line:
                break
    pats = [(b, re.compile(rx, re.I), cap) for b, rx, cap in BUCKETS]
    counts = {b: 0 for b, _, _ in BUCKETS} | {k: 0 for k in EXTRA}
    out = []
    for _, el in ET.iterparse(src, events=("end",)):
        if el.tag != "offer":
            continue
        name = el.findtext("name") or ""
        vendor = el.findtext("vendor") or ""
        text = vendor + " " + name
        take = None
        for b, rx, cap in pats:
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
