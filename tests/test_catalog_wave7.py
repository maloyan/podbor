"""Fix wave 7: facts the task owner (simulated juror) checked against the feed.

1. «нужен MDaemon Standard» ended on the add-on «MDaemon ActiveSync»: the base product of a line must rank above
   add-ons, connectors, plug-ins and support; «Standard» is not an edition of the feed (flag + closest line).
2. «Dr.Web Комплексная защита на 50 ПК» (offer 5320, a pack of exactly 50) was handed off with the false reason
   «до 10»: the slot org_type=commercial dropped every offer whose organisation type the feed does not name.
3. The article «int-rst-pl» matched an MSI motherboard: an article-like code never falls back to loose word search.
4. «Р7-Офис» became the need «Антивирус», «на карточке» became «ГИС и карты»: vendor and line names first, need
   words only as whole words with inflections.
5. «в реестре» only with a registry number: is_russian and registry_number are separate fields.
6. A product that is not in the catalog (Tableau) gets the catalog's lines of the same class.
7. Store questions (order, key, documents, cabinet) rank above entries of other Softline services.
8. Delivery fields of the card.
All client phrases here are paraphrased, not copied from the task chats.
"""
from decimal import Decimal

import pytest

from tests.fixtures.catalog_fixtures import cat, full_cat, small_db  # noqa: F401

MD = "alt-n-technologies-ltd/"
MD_BASE = {MD + "mdaemon-messaging-server", MD + "mdaemon"}
MD_ADDON = {MD + "mdaemon-activesync", MD + "mdaemon-connector-for-outlook", MD + "mdaemon-antivirus"}
DW = "drweb/комплексная-защита"
DW_CC = "drweb/комплексная-защита-+-центр-управления"
NEW = dict(license_kind="new", term_months=12, org_type="commercial")


# ---------- 1. base product before add-ons ----------
@pytest.mark.parametrize("q", ["MDaemon", "MDaemon Standard", "нужен MDaemon Standard", "мдемон"])
def test_mdaemon_base_lines_rank_above_addons(cat, q):
    hits = cat.search_lines(q, limit=8)
    ids = [h.line_id for h in hits]
    assert ids and ids[0] in MD_BASE, ids
    base_pos = max(ids.index(x) for x in MD_BASE if x in ids)
    assert all(ids.index(x) > base_pos for x in MD_ADDON if x in ids), ids


def test_addon_lines_are_marked_with_their_base(cat):
    by_id = {h.line_id: h for h in cat.search_lines("MDaemon", limit=8)}
    for lid in MD_ADDON & set(by_id):
        h = by_id[lid]
        assert h.is_addon and h.addon_of in ("MDaemon Messaging Server", "MDaemon"), (lid, h.addon_of)
        assert "дополнение" in (h.note or "")
    for lid in MD_BASE & set(by_id):
        assert not by_id[lid].is_addon and by_id[lid].addon_of is None


@pytest.mark.parametrize("q,lid", [("MDaemon ActiveSync", MD + "mdaemon-activesync"),
                                   ("коннектор MDaemon для Outlook", MD + "mdaemon-connector-for-outlook"),
                                   ("MDaemon AntiVirus", MD + "mdaemon-antivirus")])
def test_named_addon_is_still_found_first(cat, q, lid):
    assert cat.search_lines(q, limit=5)[0].line_id == lid


def test_lookup_by_name_returns_base_first(cat):
    for q in ("MDaemon Standard", "MDaemon"):
        hit = cat.lookup([q])[0]
        assert hit.status == "found" and hit.lines[0].line_id in MD_BASE


def test_edition_not_in_catalog_is_flagged_with_closest_line(cat):
    hits = cat.search_lines("MDaemon Standard", limit=5)
    h = hits[0]
    assert h.edition_absent == "Standard"
    assert h.closest == h.title and h.title in ("MDaemon Messaging Server", "MDaemon")
    assert "Standard" in h.note and "нет" in h.note
    # a real edition is not flagged
    assert all(x.edition_absent is None for x in cat.search_lines("Kaspersky Endpoint Security Стандартный", limit=3))
    assert all(x.edition_absent is None for x in cat.search_lines("MDaemon", limit=3))


def test_need_variants_for_mail_server_offers_the_server_not_an_addon(cat):
    res = cat.need_variants([1267, 7413, 369, 222324], quantity=30, n=2, text="нужен почтовый сервер MDaemon",
                            need_id="mail_server")
    assert res and all(r.line_id not in MD_ADDON for r in res), [r.line_id for r in res]


def test_need_variants_keeps_an_addon_the_client_names(cat):
    res = cat.need_variants([1267, 7413, 369, 222324], quantity=10, n=2, text="нужен MDaemon ActiveSync",
                            need_id="mail_server", hints=["ActiveSync"])
    assert any(r.line_id == MD + "mdaemon-activesync" for r in res), [r.line_id for r in res]


# ---------- 2. packs and the quantity check ----------
def test_drweb_pack_of_50_is_exact_with_commercial_slot(cat):
    r = cat.pick_offer(DW, quantity=50, **NEW)
    assert r.status == "exact" and r.offer.id == "5320", r.explain
    assert r.covers == 50 and r.quantity == 1 and r.total == Decimal("80818.40")
    assert r.coverage == "exact" and "ровно на 50" in r.explain
    assert "до 10" not in r.explain


def test_bigger_pack_covers_with_reserve(cat):
    r = cat.pick_offer(DW, quantity=55, **NEW)
    assert r.status == "exact" and r.offer.id == "521938" and r.covers == 60
    assert r.coverage == "reserve" and "с запасом" in r.explain


def test_commercial_slot_keeps_offers_with_unknown_org_type(cat):
    m = cat.line_variants(DW, family=False, **NEW)
    assert m.status == "ok" and m.n_priced > 5
    assert "org_type" not in m.open_slots


# (line or offer, quantity, expected offer id, expected status, expected coverage); every row is a real feed line
PACKS_AND_BANDS = [
    ("line", DW, 50, "5320", "exact", "exact"),                      # pack «на 50 ПК»
    ("line", DW, 55, "521938", "exact", "reserve"),                  # pack 60 for 55
    ("line", DW_CC, 50, "229556", "exact", "exact"),                 # «+ Центр управления» pack 50
    ("line", DW_CC, 60, "229557", "exact", "exact"),
    ("offer", "5317", 10, "5317", "exact", "exact"),                 # Dr.Web pack 10
    ("offer", "48475", 8, "48475", "exact", "reserve"),              # Vamsoft ORF pack of 10 users for 8
    ("offer", "512513", 165, "512513", "exact", "exact"),            # PRO32 pack 165
    ("offer", "19577", 30, "19577", "exact", "exact"),               # MDaemon Messaging Server, 30 users
    ("offer", "19577", 25, "19577", "exact", "reserve"),
    ("offer", "38668", 30, "38668", "exact", "band"),                # SPAMfighter band 25-49, per seat
    ("offer", "477550", 300, "477550", "exact", "band"),             # Кибер Файлы band 251-500
    ("offer", "38668", 60, "38668", "quantity_out_of_band", None),   # outside the band: never sold
]


@pytest.mark.parametrize("kind,key,q,oid,status,coverage", PACKS_AND_BANDS)
def test_pack_and_band_table(cat, kind, key, q, oid, status, coverage):
    r = cat.pick_offer(key, quantity=q, **NEW) if kind == "line" else cat.price_offer(key, q)
    assert r.status == status, r.explain
    assert r.offer is not None and r.offer.id == oid
    assert r.coverage == coverage, (r.coverage, r.explain)
    if status == "exact" and coverage in ("exact", "reserve"):
        assert r.quantity == 1 and r.covers >= q and r.total == r.offer.price
    if coverage == "band":
        assert r.quantity == q and r.total == r.offer.price * q


# ---------- 3. article match threshold ----------
REAL = ["21KH001ERU_32G", "ALT11-0100W2-F", "ALT11-0301W1", "ALT11-T55173-12", "IFNTP3Q32", "LBP-AC-12M-11-B3",
        "LBP-AC-24M-16-B3", "LBP-AC-36M-21-B3", "KL4863RANFW", "KL4869RAPDE"]


def _typos(code: str) -> list[str]:
    i = len(code) // 2
    sub = ("6" if code[i] != "6" else "7") if code[i].isdigit() else ("X" if code[i] != "X" else "Y")
    swapped = code[:i] + code[i + 1] + code[i] + code[i + 2:] if code[i] != code[i + 1] else code[:i] + sub + code[i + 1:]
    return [swapped, code.replace("-", "").replace("_", ""), code.lower()]


TYPOS = [(c, t) for c in REAL for t in _typos(c)][:20]
MADE_UP = ["int-rst-pl", "abc-xyz-qq", "srv-ent-plus", "q1w2-e3r4", "lic-std-12m", "zz-top-99", "KL0000ZZZZZ",
           "KL48ZZZZQQ", "ALT99-ZZZZ-QQ", "ALT11-ZZZZZ-QQ", "LBP-ZZ-99Q-77-ZZ", "LBP-AC-99X-QQ-Z9", "21KH999QQQ_99Z",
           "IFNZZZQ99", "MSI-B760-ZZZZ", "rst-int-pl", "int_rst_pl", "INT RST PL", "office-std-ru", "win-pro-oem-zz"]


@pytest.mark.parametrize("real,typo", TYPOS)
def test_real_article_typos_still_match(cat, real, typo):
    hit = cat.lookup([typo])[0]
    assert hit.status == "found" and hit.kind in ("article", "prefix"), (typo, hit.kind)
    assert any((o.vendor_code or "").lower() == real.lower() for o in hit.offers) or (
        hit.matched_code or "").lower() == real.lower(), (typo, [o.vendor_code for o in hit.offers])


@pytest.mark.parametrize("code", MADE_UP)
def test_made_up_articles_do_not_match(cat, code):
    hit = cat.lookup([code])[0]
    assert hit.status == "not_found", (code, hit.kind, [o.name for o in hit.offers][:2], [h.title for h in hit.lines][:2])
    assert not hit.offers and not hit.lines


def test_not_found_article_suggests_only_close_codes(cat):
    hit = cat.lookup(["LBP-AC-12M-11-B"])[0]  # a real code with its last character cut: prefix or fuzzy
    assert hit.status == "found"
    far = cat.lookup(["LBP-ZZ-99Q-77-ZZ"])[0]
    assert far.status == "not_found" and far.suggestions == []


def test_fuzzy_article_respects_the_named_vendor(cat):
    typo = "KL4863RANFV"  # one character off KL4863RANFW
    assert cat.lookup([typo], vendor="Kaspersky")[0].status == "found"
    assert cat.lookup([typo], vendor="Доктор Веб")[0].status == "not_found"


# ---------- 4. vendor and line names before need words ----------
def test_r7_office_is_a_known_vendor(cat):
    v = cat.vendor_known("Р7-Офис")
    assert v is not None and v.vendor == "АО «Р7»"
    assert cat.vendor_known("нужен R7 офис").vendor == "АО «Р7»"


@pytest.mark.parametrize("text", ["Р7-Офис", "нужен Р7-Офис на 50 сотрудников", "R7 Office на 30 ПК",
                                  "купить р7 офис для компании"])
def test_r7_office_need_is_office_not_antivirus(cat, text):
    hits = cat.need_categories(text)
    assert hits and hits[0].need_id in ("russian_office", "office_suite"), [h.need_id for h in hits]
    assert "endpoint_av" not in [h.need_id for h in hits]


@pytest.mark.parametrize("text,vendor_need", [
    ("у вас на карточке Доктор Веб на 50 ПК есть цена", "endpoint_av"),
    ("Касперский для почтового сервера", "mail_security"),
    ("МойОфис на 20 пользователей", "russian_office"),
])
def test_vendor_named_need_comes_from_its_categories(cat, text, vendor_need):
    ids = [h.need_id for h in cat.need_categories(text)]
    assert ids and ids[0] == vendor_need, ids
    assert "gis" not in ids


# substring traps found in needs.yaml: a need stem inside another word
@pytest.mark.parametrize("text,wrong", [
    ("на карточке товара написано", "gis"),            # карт ⊂ карточке
    ("картридж для принтера", "gis"),                  # карт ⊂ картридж
    ("домен для сайта", "home_av"),                    # дом ⊂ домен
    ("документация к продукту", "sed"),                # документ ⊂ документация
    ("в общем, личность подтверждена", "home_av"),     # личн ⊂ личность
    ("файлообменник не нужен", "endpoint_av"),         # файл ⊂ файлообменник
    ("архитектура решения", "sed"),                    # архив vs архитектура (stem «архив» must not hit)
    ("семинар по продукту", "home_av"),                # семь vs семинар
])
def test_need_words_do_not_match_inside_other_words(cat, text, wrong):
    ids = [h.need_id for h in cat.need_categories(text)]
    if wrong:
        assert wrong not in ids, (text, ids)


@pytest.mark.parametrize("text,need", [
    ("нужно защитить почту", "mail_security"),
    ("резервное копирование серверов", "backup"),
    ("антивирус для компьютеров", "endpoint_av"),
    ("карты для навигации", "gis"),
    ("система документооборота", "sed"),
    ("видеоконференции на 20 человек", "vks"),
])
def test_need_words_still_match_their_inflections(text, need):
    from app.catalog.needs import load_needs, score_need

    nd = next(n for n in load_needs() if n["id"] == need)
    assert score_need(nd, text) > 0, text


@pytest.mark.parametrize("text,need", [("на карточке товара", "gis"), ("картридж для принтера", "gis"),
                                       ("домен для сайта", "home_av"), ("редакция продукта", "os"),
                                       ("базовая лицензия", "dbms"), ("он работает на сервере", "staff_monitoring"),
                                       ("мониторинг сети", "computers"), ("подписка на год", "crypto_signature"),
                                       ("терминальный сервер", "construction"), ("доступен ли продукт", "network_hw"),
                                       ("сканер штрихкодов", "ocr"), ("видеокарта", "video"),
                                       ("клиентские лицензии", "crm_erp"), ("персональные данные", "staff_monitoring"),
                                       ("десктоп", "itsm"), ("астраханская область", "os")])
def test_need_word_traps_in_the_need_map(text, need):
    """Each row is a stem of needs.yaml that used to match inside another word (scan of the chat and catalog words)."""
    from app.catalog.needs import load_needs, score_need

    nd = next(n for n in load_needs() if n["id"] == need)
    assert score_need(nd, text) == 0, text


# ---------- 5. Russian flag and registry number ----------
def test_registry_number_only_from_the_feed_param(cat):
    o = cat.get_offer("5320")  # Dr.Web: Russian vendor, no registry number in the feed
    assert o.is_russian and o.registry_number is None
    assert "российский вендор" in o.russian_source and "в реестре" not in o.russian_source.replace(
        "номера записи в реестре", "")
    line = cat.get_line(DW)
    assert line.is_russian and line.registry_number is None


def test_registry_number_is_exposed_when_the_feed_has_it(cat):
    from app.catalog.russian import REGISTRY_PARAM

    con = cat._con()
    row = con.execute("SELECT id FROM offers WHERE params_json LIKE ? AND params_json NOT LIKE ? LIMIT 1",
                      (f'%"{REGISTRY_PARAM}": ["%', f'%"{REGISTRY_PARAM}": ["другое или отсутствует"]%')).fetchone()
    assert row
    o = cat.get_offer(row[0])
    assert o.registry_number and o.registry_number.isdigit() and o.is_russian
    assert f"№ {o.registry_number}" in o.russian_source


# ---------- 6. not in the catalog: products of the same class ----------
def test_tableau_gets_bi_lines_of_the_catalog(cat):
    r = cat.outside_class("нужен Tableau на 10 пользователей")
    assert r is not None and r.product == "Tableau" and r.class_id == "bi"
    assert r.note == "не аналог, а продукты того же класса"
    assert r.lines and all(h.n_priced > 0 for h in r.lines)
    assert r.lines[0].is_russian  # Russian lines first
    assert all(h.why and "того же класса" in h.why for h in r.lines)


@pytest.mark.parametrize("text", ["MDaemon", "Kaspersky Endpoint Security", "Р7-Офис", "мне нужен антивирус"])
def test_outside_class_is_none_for_catalog_products_and_plain_needs(cat, text):
    assert cat.outside_class(text) is None


def test_outside_table_is_big_and_every_class_has_a_rule():
    from app.catalog.outside import load_outside

    data = load_outside()
    assert 60 <= len(data["products"]) <= 120
    assert all(p["class"] in data["classes"] for p in data["products"])


# ---------- 8. delivery fields ----------
def test_offer_delivery_fields(cat):
    o = cat.get_offer("5320")
    assert o.delivery == "electronic" and o.delivery_text == "электронная"
    assert o.delivery_time is None  # the feed has no delivery term (0 of 136,040 offers)
    hw = cat._offers_where("product_type='hardware' AND delivery='physical'", limit=1)
    if hw:
        assert hw[0].delivery_text.startswith("физическая")


# ---------- full catalog (slow) ----------
@pytest.mark.slow
def test_full_mdaemon_base_first_and_dr_web_50(full_cat):
    ids = [h.line_id for h in full_cat.search_lines("нужен MDaemon Standard", limit=6)]
    assert ids[0] in MD_BASE and ids[1] in MD_BASE and MD + "mdaemon-activesync" not in ids[:2]
    r = full_cat.pick_offer(DW, quantity=50, **NEW)
    assert r.status == "exact" and r.offer.id == "5320" and r.coverage == "exact"
    assert full_cat.lookup(["int-rst-pl"])[0].status == "not_found"
    assert full_cat.need_categories("Р7-Офис")[0].need_id in ("russian_office", "office_suite")
    t = full_cat.outside_class("Tableau")
    assert t and t.lines and t.lines[0].is_russian


# ---------- 9. licence unit per line ----------
# (offer name of the feed, vendor, band_unit, product_type, expected unit, expected source)
UNIT_ROWS = [
    ("AnyDesk (лицензия на 1 год), Standard", "AnyDesk Software GmbH", None, "software", "admin", "vendor_rule"),
    ("RuDesktop, Удаленный доступ (облачная версия, подписка 1 год), Конкурентное подключение", "Передовые Технологии",
     None, "software", "session", "name"),
    ("RuDesktop, Удаленный доступ (локальная версия на 1 год), Управляющий сервер", "Передовые Технологии", None,
     "software", "server", "name"),
    ("TektonIT RMS Удалённый доступ 7.1 (лицензия), Классическая лицензия. Количество компьютеров", "TektonIT", None,
     "software", "device", "name"),
    ("LiteManagerTeam LiteManager (лицензия), Количество ПК", "LiteManagerTeam", None, "software", "workstation", "name"),
    ("Фаматек Radmin 3 (корпоративная лицензия),", "Фаматек", None, "software", "device", "vendor_rule"),
    ("Доктор Веб Комплексная защита, без компонентов на 1 год на 50 ПК", "Доктор Веб", "users", "software",
     "workstation", "name"),
    ("Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. Количество узлов",
     "«Лаборатория Касперского»", "nodes", "software", "node", "name"),
    ("MDaemon Technologies, Ltd. MDaemon Messaging Server (лицензия с подпиской на обновления на 1 год), 30 пользователей",
     "MDaemon Technologies, Ltd.", "users", "software", "user", "name"),
    ("SPAMfighter Exchange (лицензия на 3 года),", "SPAMfighter", "users", "software", "user", "param"),
    ("Stimulsoft PDF Forms (лицензия без исходного кода), Для одного разработчика", "Stimulsoft", None, "software",
     "user", "name"),
    ("АСКОН КОМПАС-3D v25 (лицензия)", "АСКОН", None, "software", "workstation", "vendor_rule"),
    ("Microsoft Windows Server Standard 2022 на 16 ядер", "Microsoft", None, "software", "core", "name"),
    ("Монитор Digma 27 дюймов", "Digma", None, "hardware", "piece", "param"),
    ("Joint Standard (лицензия), на 1 год", "Joint", None, "software", "unknown", "unknown"),
]


@pytest.mark.parametrize("name,vendor,band_unit,ptype,unit,source", UNIT_ROWS)
def test_unit_table(name, vendor, band_unit, ptype, unit, source):
    from app.catalog.units import offer_unit

    assert offer_unit(name, {}, band_unit, ptype, vendor, "") == (unit, source)


def test_anydesk_one_admin_sixty_pcs_is_never_multiplied(cat):
    r = cat.price_offer("402266", 60, quantity_unit="ПК")
    assert r.status == "ambiguous" and r.split_slot == "unit_count" and r.needs_unit_count
    assert r.total is None and r.unit_kind == "admin"
    assert r.unit_question == "Сколько администраторов (рабочих мест оператора) нужно?"
    one = r.candidates[0]
    assert one.quantity == 1 and one.total == Decimal("58008")
    # also with no unit word: a per-administrator licence is never multiplied by a number above 1
    assert cat.price_offer("402266", 60).needs_unit_count
    # the client counts administrators: price for that number
    ok = cat.price_offer("402266", 2, quantity_unit="администратора")
    assert ok.status == "exact" and ok.total == Decimal("58008") * 2 and not ok.needs_unit_count


def test_line_unit_fields(cat):
    h = cat.get_line(cat.get_offer("402266").line_id)
    assert (h.unit_kind, h.unit_source) == ("admin", "vendor_rule") and h.unit_label.startswith("рабочее место админ")
    rms = cat.get_line(cat.get_offer("173820").line_id)
    assert rms.unit_kind == "device"
    r = cat.price_offer("173820", 30, quantity_unit="ПК")  # per computer (band 10-49): 30 PCs are 30 licences
    assert r.status == "exact" and r.total == cat.get_offer("173820").price * 30 and not r.needs_unit_count


# ---------- 10. strict fit of band, licence kind, organisation type and term ----------
SCHOOL = "антивирус для государственной школы на 130-150 компьютеров, новая лицензия, с центром управления, лучше российский"


@pytest.mark.parametrize("org", [None, "government", "academic"])
def test_school_150_gets_kaspersky_and_drweb_that_fit(cat, org):
    slots = {"license_kind": "new", "term_months": 12} | ({"org_type": org} if org else {})
    res = cat.need_variants([650, 687], quantity=None, n=2, text=SCHOOL, **slots)
    assert len(res) == 2, [(r.offer.id, r.mismatch) for r in res]
    by_vendor = {r.offer.vendor: r for r in res}
    assert set(by_vendor) == {"«Лаборатория Касперского»", "Доктор Веб"}
    k = by_vendor["«Лаборатория Касперского»"]
    assert k.offer.id == "5004" and k.total == Decimal("710.01") * 150  # academic, new, 1 year, band 150-249
    d = by_vendor["Доктор Веб"]
    assert d.offer.id == "229562" and d.covers == 150 and d.offer.term_months == 12  # «+ Центр управления»
    for r in res:
        assert r.status == "exact" and not r.mismatch and r.offer.license_kind == "new"
        assert "130-150" in r.explain


def test_commercial_company_never_gets_an_academic_licence(cat):
    res = cat.need_variants([650, 687], quantity=150, n=2, text="антивирус для офиса компании на 150 компьютеров")
    assert res and all(r.offer.org_type not in ("academic", "government") for r in res)


def test_nothing_fits_returns_nearest_with_mismatch(cat):
    res = cat.need_variants([650, 687], quantity=150, n=2, text="антивирус на 150 компьютеров", license_kind="new",
                            term_months=7)
    assert res and all(r.mismatch for r in res), [(r.offer.id, r.mismatch) for r in res]
    assert all("Не совпадает" in r.explain for r in res)


# ---------- 11. a bare number is not an article ----------
@pytest.mark.parametrize("code", ["50", "50, я же писал", "150", "7"])
def test_bare_number_is_a_quantity_not_a_code(cat, code):
    hit = cat.lookup([code])[0]
    assert hit.status == "not_found" and not hit.lines and not hit.offers


def test_offer_id_still_works_with_four_digits_or_a_word(cat):
    assert cat.lookup(["5320"])[0].kind == "offer_id"
    assert cat.lookup(["ID 5320"])[0].kind == "offer_id"
    assert cat.lookup(["артикул KL4863RANFW"])[0].status == "found"


# ---------- 12. priced lines first; client type ----------
def test_priced_lines_first_unless_named_exactly(cat):
    hits = cat.search_lines("Revit", limit=5)
    assert hits and hits[0].line_id == "autodesk/revit"  # named exactly: stays first, with no price
    hits = cat.search_lines("плагин для Revit", limit=5)
    assert all(h.n_priced > 0 for h in hits[:1])


def test_client_types_exposed_and_filtered(cat):
    o = cat.get_offer("5320")
    assert o.client_types == ["Юрлицо"]  # the feed param «Пользователь»
    r = cat.pick_offer(DW, quantity=50, client_type="самозанятый", **NEW)
    assert r.status == "no_match" and r.nearest.get("client_type") == ["Юрлицо"]  # said, not silently dropped
    assert cat.pick_offer(DW, quantity=50, client_type="ООО", **NEW).status == "exact"
    # offers that do not state the client type stay for a physical person
    r = cat.price_offer("402266", 1)
    assert r.offer.client_types == [] and cat.pick_offer("anydesk/x", quantity=1, client_type="физлицо",
                                                         edition="Standard").status == "exact"


# ---------- 13. analog priced for the quantity ----------
def test_russian_analog_is_priced_for_50_with_the_pack(cat):
    hits = cat.analogs("kaspersky/kaspersky-total-security-для-бизнеса", russian_only=True, quantity=50)
    dw = [h for h in hits if h.vendor == "Доктор Веб" and h.n_priced]
    assert dw and dw[0].offer_for_quantity, [(h.line_id, h.offer_for_quantity) for h in hits]
    r = cat.price_offer(dw[0].offer_for_quantity, 50)
    assert r.status == "exact" and r.covers == 50 and r.coverage == "exact" and r.total == dw[0].price_for_quantity


@pytest.mark.slow
def test_full_russian_analog_of_kts_is_the_50_pack(full_cat):
    hits = full_cat.analogs("kaspersky/kaspersky-total-security-для-бизнеса", russian_only=True, quantity=50)
    got = {h.line_id: h.offer_for_quantity for h in hits}
    assert got.get(DW) == "5320" and got.get(DW_CC) == "229556"


# ---------- 14. variants cover the need ----------
def test_variants_cover_every_need_or_say_so(cat):
    res = cat.need_variants([650, 3656], quantity=50, n=2, text="защита почты Exchange и файлов на 50 компьютеров",
                            must_cover=["почта", "файлы"])
    assert res
    for r in res:
        assert not r.missing_needs, (r.offer.name, r.missing_needs)
        if r.bundle:
            assert len(r.bundle) == 2 and r.total == sum(x.total for x in r.bundle)
    if len(res) == 1:
        assert res[0].only_one_covers or res[0].bundle


# ---------- 15. three catalog states ----------
def test_product_state_three_states(cat):
    assert cat.product_state("Revit")["state"] == "no_price"
    assert "цена по запросу" in cat.product_state("Revit")["say"]
    assert cat.product_state("MDaemon Messaging Server")["state"] == "priced"
    st = cat.product_state("Zorblax Office 9")
    assert st["state"] == "not_in_catalog" and st["line"] is None
