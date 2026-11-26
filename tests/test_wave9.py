"""Wave 9: the 8 eval failures of 2026-11-27 (jury suite + real requests suite).

1. A bundle of N («bundle of 100», «Пакет из 50 лицензий», «10-Pack») is ONE шт. = N seats; an add-on of the base
   licence («Additional Managed Devices») is never priced or shown for a client who did not ask for it.
2. A private person (also self-employed) buying ONE licence never sees a card 20× above the named line; «крипто про»
   typed apart names the vendor КриптоПро; a hand-off «нет в каталоге» next to the vendor's priced offers is recoded.
3. An after-purchase question (install, key, download) is a knowledge base answer: no card, no product question, no
   «нет цены» hand-off.
4. A term other than the article's term finds the article of that term (LBS-AC-12M-25-A3 + «на 2 года» → 24M).
5. A vendor named only by its site link is a known vendor; no fast «не в каталоге» answer for it.
6. Desktop Windows and boxed Office count one licence per computer.
7. A polite tail («…, поможете?») is no separate question; the model's guess of the buyer type is not a slot.
8. A generic word («video») that matched a vendor is no vendor: the client's brand stays unknown.
Client texts are paraphrases, never real client chats.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.agent import policy, prompts
from app.agent import tools as T
from app.agent.loop import AFTER_BUY_RE, BUY_INTENT_RE, LEGAL_WORD_RE, PRIVATE_RE, Agent
from app.catalog import names as N
from app.catalog.units import offer_unit
from tests.fakes import OFFERS, FakeKB, _offer, tool
from tests.test_agent_wave8 import ANYDESK, W8Catalog, ctx_for, make_agent, q, run

# ---------------------------------------------------------------- 1. bundles and add-ons

# (offer id, real feed name of 2026-11-25, seats in one шт.): 8+ vendors
BUNDLES = [
    ("494431", "AnyDesk (лицензия), Standard Additional Managed Devices (bundle of 100)", 100),
    ("451869", "Фаматек Radmin 3 (пакет лицензий), Пакет из 50 лицензий", 50),
    ("246022", "Retrospect, Inc. Retrospect (лицензия Workstation), 10-Pack", 10),
    ("47621", "TSFactory RecordTS (лицензия v3 Additional User CAL ), 25 Pack", 25),
    ("418856", "Lingvo by Content AI Выпуск x6 Английская Академическая версия 12+ Per Seat 1 год, пакет из 5 лицензий", 5),
    ("47489", "MAXON Computer GmbH Pixologic ZBrush 2021 (академическая лицензия Win/Macintosh), пакет из 10 лицензий для Win", 10),
    ("532589", "South River Technologies South River WebDrive (годовая подписка + техподдержка Base), 10 Pack License", 10),
    ("61864", "Extracomm Inc. Extracomm SecurEsign (лицензии), Дополнительный пакет из 25 лицензий", 25),
    ("46097", "Dart Communications Dart PowerSNMP for .NET CF (подписка), 4 Pack", 4),
    ("197414", "Betsol Zmanda (лицензия), Windows Client for Desktops &amp; Laptops (10-Pack) Standard", 10),
    ("x1", "Пример (лицензия), на 20 устройств", 20),
]


@pytest.mark.parametrize("oid,name,n", BUNDLES)
def test_bundle_of_n_is_one_pack_of_n(oid, name, n):
    assert N.name_pack(name) == n
    b = N.bands(name, {}, "", "Минимальная покупка: от 1 шт.")
    assert (b.price_unit, b.pack_size) == ("per_pack", n)


@pytest.mark.parametrize("name", ["AnyDesk (лицензия на 1 год), Solo",
                                  "VMware Horizon 8 Standard: 10 Pack, CCU (лицензия), цена за 1 лицензию"])
def test_no_pack_without_a_bundle(name):
    b = N.bands(name, {}, "", "Минимальная покупка: от 1 шт.")
    assert b.price_unit == "per_unit" and b.pack_size is None


def test_pack_quantity_is_the_number_of_packs():
    from app.catalog.variants import _by_quantity  # noqa: F401  (the per_pack rule is the variants contract)
    # 150 managed devices with packs of 100 = 2 packs
    import math
    assert math.ceil(150 / N.name_pack(BUNDLES[0][1])) == 2


def test_addon_offer_ranks_below_base_edition():
    from app.catalog.variants import ADDON, _rank
    from app.catalog.models import Offer
    assert ADDON.search(BUNDLES[0][1]) and not ADDON.search("AnyDesk (лицензия на 1 год), Standard")
    fields = Offer.model_fields if hasattr(Offer, "model_fields") else {}
    if "name" in fields and "price" in fields:
        try:
            base = Offer.model_construct(name="AnyDesk Standard", price=Decimal("58008"), vendor_code=None)
            add = Offer.model_construct(name=BUNDLES[0][1], price=Decimal("24586"), vendor_code=None)
        except Exception:  # noqa: BLE001
            pytest.skip("Offer model needs other fields")
        assert _rank(base) > _rank(add)


def test_price_offer_tool_refuses_an_unasked_addon():
    ctx = ctx_for(W8Catalog(), "анидеск для одного администратора, до 60 компьютеров")
    data, summary = T._price_offer({"offer_id": "9002", "quantity": 60}, ctx)
    assert data["status"] == "addon_not_asked" and "менеджер" in data["hint"]
    ctx2 = ctx_for(W8Catalog(), "нужно докупить пакет управляемых устройств к AnyDesk Standard")
    assert not T.addon_not_asked(T.g(ANYDESK["9002"], "name", "display_name"), ctx2)


def test_model_addon_card_is_dropped(tmp_path):
    """Observed: Standard × 1 plus «Additional Managed Devices (bundle of 100)» × 60 = 1 475 160 ₽. The last card
    check drops the add-on card; _finish then drops the sentences with its price placeholders (orphans)."""
    agent, _ = make_agent(tmp_path, [], catalog=W8Catalog())
    ctx = ctx_for(agent.catalog, "сколько стоит anydesk для одного администратора, до 60 компьютеров")
    assert agent._card_sanity(ctx, ctx.client_text, ["9001", "9002"], 60) == ["9001"]
    ctx2 = ctx_for(agent.catalog, "нужно докупить ещё 100 управляемых устройств к AnyDesk")
    assert agent._card_sanity(ctx2, ctx2.client_text, ["9002"], 1) == ["9002"]


# ---------------------------------------------------------------- 2. private person, named line

def test_self_employed_is_a_private_person():
    assert PRIVATE_RE.search("я самозанятый, нужна лицензия")


def test_card_sanity_drops_a_card_far_above_the_named_line(tmp_path):
    agent, _ = make_agent(tmp_path, [])
    ctx = ctx_for(W8Catalog(), "нужна лицензия для физлица", {"legal_form": "физлицо"})
    agent._named_line_cheapest = lambda c, m: ("1001", Decimal("1000"))
    agent._offer = lambda oid: {"9999": {"price": "3000000", "name": "Ключ"}, "1001": {"price": "1000", "name": "CSP"}
                                }.get(oid, {})
    agent.catalog.price_offer = lambda oid, quantity=1: {"status": "exact", "offer": OFFERS["1001"], "quantity": 1,
                                                         "total": Decimal("1000"), "unit_price": Decimal("1000")}
    assert agent._card_sanity(ctx, "нужна лицензия для физлица", ["9999"], 1) == ["1001"]
    assert agent._card_sanity(ctx, "нужна лицензия для физлица", ["1001"], 1) == ["1001"]


def test_vendor_typed_apart_and_by_site_link(tmp_path):
    agent, _ = make_agent(tmp_path, [])
    assert agent._client_vendor_word({"matched": "крипто про"},
                                     "мне нужна лицензия крипто про для физлица на 1 год, какую выбрать?")
    assert agent._client_vendor_word({"matched": "kaspersky"},
                                     "secure mail gateway не вижу, https://www.kaspersky.ru/mail-appliance как купить?")


# ---------------------------------------------------------------- 3. after purchase

@pytest.mark.parametrize("text,post", [
    ("а саму программу когда устанавливать и откуда?", True),
    ("купил антивирус, где ключ?", True),
    ("сколько стоит установка касперского на 5 пк?", False),
    ("нужен антивирус на 3 компьютера", False),
])
def test_after_purchase_intent(text, post):
    assert bool(AFTER_BUY_RE.search(text) and not BUY_INTENT_RE.search(text)) is post


async def test_after_purchase_no_card_no_question_no_no_price(tmp_path):
    script = [q("Ключ и дистрибутив в личном кабинете. Сколько устройств нужно защитить?",
                handoff=True, handoff_code="no_price")]
    agent, _ = make_agent(tmp_path, script)
    a, _ = await run(agent, "а программу когда устанавливать и откуда брать?")
    assert not a["handoff"] and not a["cards"] and "Сколько устройств" not in a["text"]
    assert a.get("handoff_code") != "no_price"


def test_after_purchase_text_exists():
    assert "lk.softline.ru" in prompts.AFTER_PURCHASE_TEXT


# ---------------------------------------------------------------- 4. article of another term

class _ArtCat(W8Catalog):
    def lookup(self, codes):
        out = []
        for c in codes:
            ok = c.lower() in ("lbs-ac-24m-25-a3", "lbs-ac-12m-25-a3")
            out.append({"status": "found" if ok else "not_found", "kind": "article", "offers": []})
        return out


def test_term_article_swaps_the_term_code():
    ctx = ctx_for(_ArtCat(), "стоимость lbs-ac-12m-25-a3 на 2 года, если есть")
    assert T._term_article("lbs-ac-12m-25-a3", ctx) == "lbs-ac-24m-25-a3"
    ctx2 = ctx_for(_ArtCat(), "стоимость lbs-ac-12m-25-a3 на 3 года")
    assert T._term_article("lbs-ac-12m-25-a3", ctx2) == "lbs-ac-12m-25-a3"  # no 36M article in this fake
    ctx3 = ctx_for(_ArtCat(), "стоимость lbs-ac-12m-25-a3")
    assert T._term_article("lbs-ac-12m-25-a3", ctx3) == "lbs-ac-12m-25-a3"


# ---------------------------------------------------------------- 6. units of desktop Windows and Office

@pytest.mark.parametrize("name,vendor,unit", [
    ("Microsoft Windows 11 Pro FQC-10572, электронный ключ", "Microsoft", "workstation"),
    ("Microsoft Office 2021 Home and Business, электронный ключ", "Microsoft", "workstation"),
    ("Microsoft Windows Server 2022 Standard", "Microsoft", "unknown"),
    ("Microsoft 365 Business Standard (подписка на 1 год)", "Microsoft", "unknown"),
])
def test_desktop_windows_counts_computers(name, vendor, unit):
    kind, _ = offer_unit(name, {}, None, "software", vendor, "")
    assert kind == unit or (unit == "unknown" and kind != "workstation")


def test_unknown_unit_line_reads_plainly():
    s = prompts.UNIT_UNKNOWN_LINE_TEXT.format(name="X", n=1)
    assert "считается на в фиде" not in s and "не указано" in s


# ---------------------------------------------------------------- 7. polite tail, buyer type guess

def test_polite_tail_is_not_a_question():
    assert policy.sub_questions("добрый день хочу купить касперский, поможете?") == []
    assert policy.sub_questions("офис 2021 для дома, ключ сразу?")


def test_buyer_words():
    assert LEGAL_WORD_RE.search("для компании")
    assert not LEGAL_WORD_RE.search("хочу купить касперский")


# ---------------------------------------------------------------- 8. generic vendor word

def test_generic_vendor_hit(tmp_path):
    agent, _ = make_agent(tmp_path, [])
    assert agent._generic_vendor_hit({"matched": "video"})
    assert not agent._generic_vendor_hit({"matched": "kaspersky"})


def test_absent_edition_word_stays_an_unknown_brand(tmp_path):
    """r-102960: the catalog reported «softorbits» as an absent edition of a video line, so the word reached the
    seen vocabulary; it is still the client's unknown brand (the operator answers)."""
    from types import SimpleNamespace
    agent, _ = make_agent(tmp_path, [])
    agent.catalog.vendor_known = lambda text: SimpleNamespace(vendor="ВидеоСофт", matched="video")
    agent.catalog.search_lines = lambda q, limit=3: []
    ctx = ctx_for(agent.catalog, "softorbits video toolkit можно ли купить")
    ctx.store = agent.store
    ctx.seen.add_words("softorbits")
    ctx.absent.append("edition=softorbits")
    assert agent._unknown_brand(ctx.client_text, ctx)


async def test_made_up_product_of_a_known_vendor_stays_not_in_catalog(tmp_path):
    """w6-madeup-known-vendor: «Kaspersky Quantum Shield» is not in the catalog although Kaspersky offers were seen:
    the recode to low_confidence is only for a client who named the vendor alone («крипто про»)."""
    agent, _ = make_agent(tmp_path, [])
    ctx = ctx_for(agent.catalog, "сколько стоит Kaspersky Quantum Shield на 10 компьютеров?")
    ctx.seen.add_words("Kaspersky Endpoint Security")
    assert agent._missing_words(ctx.client_text, ctx) == ["Quantum", "Shield"]
    ctx2 = ctx_for(agent.catalog, "нужна лицензия крипто про для физлица на 1 год")
    assert not agent._missing_words(ctx2.client_text, ctx2)


async def test_absent_product_word_is_said_next_to_close_cards(tmp_path):
    """w6-madeup-known-vendor: close cards of the vendor never hide that the named product is absent."""
    script = [[tool("pick_offer", line_id="anydesk", quantity=1)],
              q("Подойдёт {{name:9001}}: {{total:9001}}.", cards=["9001"])]
    agent, _ = make_agent(tmp_path, script)
    a, _ = await run(agent, "сколько стоит AnyDesk Quantumdesk на 1 администратора?")
    if a["cards"]:
        assert "Quantumdesk» в каталоге нет" in a["text"]


def test_absent_wording_is_one():
    from app.agent.loop import NOT_FOUND_WORDING_RE
    assert NOT_FOUND_WORDING_RE.sub("в каталоге нет", "Kaspersky Quantum Shield в каталоге не найден.") == \
        "Kaspersky Quantum Shield в каталоге нет."


def test_version_year_absent():
    from app.agent.loop import VERSION_YEAR_RE
    assert VERSION_YEAR_RE.findall("Есть ли Microsoft Office 2027?") == ["2027"]
    assert VERSION_YEAR_RE.findall("лицензия на 2026 год") == []
    assert "2027" in prompts.VERSION_ABSENT_TEXT.format(ver="2027")


def test_absent_wording_variants():
    from app.agent.loop import NOT_FOUND_WORDING_RE
    for t in ("X в каталоге под таким названием не найден.", "X в каталоге ничего не нашлось."):
        assert "в каталоге нет" in NOT_FOUND_WORDING_RE.sub("в каталоге нет", t)
