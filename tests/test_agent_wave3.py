"""Wave 3 rules of the loop and the tools, each from a failing eval case (scripted fake model, no network)."""
from decimal import Decimal

from app.agent.checker import Seen, apply_soft_fix, check_answer
from app.agent.loop import Agent, detect_lang
from app.agent.memory import DialogStore
from app.agent.tools import CONSENT_RE, ToolContext, run_tool
from tests.fakes import OFFERS, FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool


def make_agent(tmp_path, script, catalog=None):
    llm = ScriptedLLM(script)
    agent = Agent(llm=llm, catalog=catalog or FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    return agent, llm


async def collect(agent, did, msg, page_url=None):
    return [e async for e in agent.run_turn(did, msg, page_url)]


def answer(ev):
    return [e.data for e in ev if e.type == "answer"][0]


def done(ev):
    return [e.data for e in ev if e.type == "done"][0]


def q(text, **kw):
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, **kw}


def ctx_for(catalog, text="", tmp_path=None, **kw):
    store = DialogStore(tmp_path / "d.sqlite") if tmp_path else None
    did = store.create(None, None) if store else "d1"
    return ToolContext(catalog=catalog, kb=FakeKB(), kp_builder=None, store=store, dialog_id=did, seen=Seen(),
                       picks={}, client_text=text, **kw)


# ---- r-102734: a wildcard article split only by node band, quantity unknown: ask the quantity, no cards
async def test_band_split_without_quantity_is_a_question_not_cards(tmp_path):
    script = [[tool("lookup_list", items=["kl4863ra*fs"])],
              q("Цена зависит от числа узлов: диапазоны 10-14 и 50-99. Сколько узлов нужно защитить?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "kl4863ra*fs какая цена"))
    assert ans["cards"] == [] and ans["text"].endswith("?")


async def test_band_split_with_quantity_keeps_the_card(tmp_path):
    script = [[tool("lookup_list", items=[{"code": "kl4863ra*fs", "quantity": 60}])],
              q("Для 60 узлов подходит диапазон 50-99.", cards=["1002"])]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "kl4863ra*fs на 60 узлов"))
    assert [c["offer_id"] for c in ans["cards"]] == ["1002"]


# ---- r-102928: the client's own version («Astra Linux 1.8») is stripped by the server, not a safe fallback
async def test_client_version_is_stripped_with_no_retry(tmp_path):
    script = [[tool("price_offer", offer_id="7001", quantity=1)],
              q("Для ОС версии 1.8 подойдёт {{name:7001}}, цена {{price:7001}}.")]  # one final call only
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "нужен рутокен lite для ОС версии 1.8"))
    assert "1.8" not in ans["text"] and ans["handoff"] is False
    assert [c["offer_id"] for c in ans["cards"]] == ["7001"]  # the price in text brings its card


def test_soft_fix_adds_card_and_strips_version():
    s = Seen()
    s.add_offer("7001", "Рутокен Lite")
    r = check_answer(q("Для версии 1.8 есть {{name:7001}} за {{price:7001}}."), s, client_text="версия 1.8")
    assert not r.ok and set(r.errors) <= set(r.soft)
    fixed = apply_soft_fix(r.answer, r.soft_fix)
    assert fixed["cards"] == ["7001"] and "1.8" not in fixed["text"]


def test_invented_version_stays_a_hard_error():
    s = Seen()
    s.add_offer("7001", "Рутокен Lite")
    r = check_answer(q("Есть Рутокен Lite версии 3.2."), s, client_text="рутокен")
    assert not r.ok and not set(r.errors) <= set(r.soft)


# ---- c-english: a КП only after consent; «коммерческая организация» is not consent
def test_org_type_answer_is_not_kp_consent():
    assert CONSENT_RE.search("Нужно на 30. Срок: 1 год. Организация: коммерческая.") is None
    assert CONSENT_RE.search("оформите коммерческое предложение")
    assert CONSENT_RE.search("yes, please prepare the quote")


def test_language_detection():
    assert detect_lang("Hi, I need Kaspersky Endpoint Security for Business Select, 30 nodes, 1 year. Price?") == "en"
    assert detect_lang("nuzhen kriptopro csp 5.0 bessrochnaya na 1 rabochee mesto, skolko stoit?") == "ru"
    assert detect_lang("нужен MDaemon Standard") == "ru"
    assert detect_lang("30") is None


def test_english_answer_words_are_not_product_names():
    s = Seen()
    s.add_offer("1002", "Kaspersky Endpoint Security для бизнеса Стандартный")
    text = "The Kaspersky Endpoint Security price for 30 nodes is in the card. Do you need a renewal or a new licence?"
    assert check_answer(q(text, cards=["1002"]), s, lang="en").ok
    assert not check_answer(q("We also have ESET NOD32.", cards=["1002"]), s, lang="en").ok


async def test_english_client_gets_english_instruction(tmp_path):
    agent, llm = make_agent(tmp_path, [q("How many nodes do you need?")])
    await collect(agent, None, "Hi, I need Kaspersky for my company, what is the price?")
    ctx_msg = llm.seen[0][1]["content"]
    assert "по-английски" in ctx_msg


# ---- r-100646: a sibling line title of the family («MDaemon Messaging Server») is not an absent edition
class FamilyCatalog(FakeCatalog):
    def family_lines(self, line_id):
        return [{"line_id": "mdaemon", "title": "MDaemon"}, {"line_id": "mdaemon-ms", "title": "MDaemon Messaging Server"}]

    def line_variants(self, line_id, **slots):
        vm = super().line_variants(line_id, **slots)
        vm["line"] = {**vm["line"], "title": "MDaemon"}
        vm["offers"] = []
        return vm


async def test_family_title_word_is_not_absent(tmp_path):
    ctx = ctx_for(FamilyCatalog(), "mdaemon messaging server бессрочные лицензии есть?")
    res = await run_tool("line_variants", {"line_id": "mdaemon"}, ctx)
    assert not any("messaging" in a.lower() for a in ctx.absent), res.content


# ---- r-102689: org_type=home is the client's legal form, not an edition of the line
async def test_home_org_type_picks_again_without_it(tmp_path):
    ctx = ctx_for(FakeCatalog(), "рутокен для физлица")
    res = await run_tool("pick_offer", {"line_id": "kiber", "quantity": 1, "slots": {"org_type": "home"}}, ctx)
    assert '"status": "exact"' in res.content and not ctx.absent


# ---- r-102917: an org_type split the client did not ask about defaults to a commercial organisation
class OrgSplitCatalog(FakeCatalog):
    def pick_offer(self, line_id, *, quantity=None, **slots):
        if slots.get("org_type") is None:
            return {"status": "ambiguous", "offer": None, "split_slot": "org_type",
                    "split_values": ["commercial", "academic"], "open_slots": ["org_type"], "nearest": {},
                    "candidates": []}
        return super().pick_offer(line_id, quantity=quantity, **{k: v for k, v in slots.items() if k != "org_type"})


async def test_org_split_defaults_to_commercial():
    ctx = ctx_for(OrgSplitCatalog(), "KES стандартный на 60 узлов, новая")
    res = await run_tool("pick_offer", {"line_id": "kes-std", "quantity": 60, "slots": {"license_kind": "new"}}, ctx)
    assert '"status": "exact"' in res.content and "коммерческая" in res.content


async def test_org_split_is_asked_for_a_university():
    ctx = ctx_for(OrgSplitCatalog(), "KES стандартный на 60 узлов для университета")
    res = await run_tool("pick_offer", {"line_id": "kes-std", "quantity": 60, "slots": {"license_kind": "new"}}, ctx)
    assert '"status": "ambiguous"' in res.content


# ---- c-qty-above-band: a quantity above the largest band goes to the manager
class BandCatalog(FakeCatalog):
    def pick_offer(self, line_id, *, quantity=None, **slots):
        if quantity and quantity > 99:
            return {"status": "no_match", "offer": None, "quantity": quantity, "open_slots": [],
                    "nearest": {"band": ["10–14 узлов", "50–99 узлов"]},
                    "candidates": [{"status": "exact", "offer": OFFERS["2002"], "quantity": 14,
                                    "total": Decimal("1131457.60")}]}
        return super().pick_offer(line_id, quantity=quantity, **slots)


async def test_quantity_above_largest_band_hands_off(tmp_path):
    offer_small = {"text": "Диапазона на 700 узлов нет. Могу предложить 50-99 узлов?", "cards": [],
                   "quick_replies": [], "sources": [], "handoff": False}
    script = [[tool("pick_offer", line_id="kes-std", quantity=700, slots={"license_kind": "new"})],
              offer_small, offer_small, offer_small]
    agent, _ = make_agent(tmp_path, script, catalog=BandCatalog())
    ev = await collect(agent, None, "KES стандартный на 700 узлов, новая")
    ans = answer(ev)
    assert ans["handoff"] is True and ans["cards"] == []
    assert "700" in agent.store.get(done(ev)["dialog_id"])["handoff_summary"]


async def test_volume_price_request_is_special_terms(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Вот позиция на 60 узлов.", cards=["1002"])]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "KES стандартный 60 узлов, нужна специальная цена за объём"))
    assert ans["handoff"] is True and "менеджер" in ans["text"].lower()


# ---- speed: a loose manager promise next to a card is cut by the server, no second model call
async def test_promise_next_to_card_is_cut_without_retry(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Вот позиция на 60 узлов. Менеджер уточнит сроки поставки.", cards=["1002"])]
    agent, llm = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "KES стандартный 60 узлов новая"))
    assert ans["handoff"] is False and "Менеджер" not in ans["text"] and ans["cards"]
    assert not llm.script


# ---- the first proposal for a need passes the client's answers as hints to need_variants
class HintCatalog(FakeCatalog):
    def __init__(self):
        super().__init__()
        self.nv_calls = []

    def need_variants(self, category_ids, quantity=None, n=2, text=None, hints=None, **slots):
        self.nv_calls.append({"text": text, "hints": hints})
        return [self.price_offer("1002", quantity), self.price_offer("2001", quantity)]


async def test_need_variants_gets_client_answers_as_hints(tmp_path):
    cat = HintCatalog()
    script = [q("Какая у вас почта?"),
              [tool("need_variants", category_ids=[10], quantity=50, query="Exchange")],
              q("Два варианта: {{name:1002}} и {{name:2001}}. Вы писали про Exchange.", cards=["1002", "2001"])]
    agent, _ = make_agent(tmp_path, script, catalog=cat)
    did = done(await collect(agent, None, "хотим защитить почту и файлы на 50 сотрудников"))["dialog_id"]
    await collect(agent, did, "у нас Exchange")
    call = cat.nv_calls[0]
    assert call["text"].startswith("Exchange")  # wave 8: the client's own words follow the model's
    assert call["hints"][-1] == "у нас Exchange" and "50 сотрудников" in call["hints"][0]


# ---- known product, vendor-level request: catalog_search(quantity) prices the default pick in code
class QtyCatalog(FakeCatalog):
    def search_lines(self, query=None, *, quantity=None, **kw):
        hits = super().search_lines(query, **kw)
        for h in hits:
            if h["line_id"] == "kes-std" and quantity:
                h["fits_quantity"], h["offer_for_quantity"] = True, "1002"
        return hits


async def test_catalog_search_with_quantity_prices_default_pick():
    ctx = ctx_for(QtyCatalog(), "касперский на 60 компьютеров")
    res = await run_tool("catalog_search", {"query": "Kaspersky", "quantity": 60}, ctx)
    assert '"default_pick"' in res.content and ctx.picks["1002"]["total"] == "159000"
    assert ctx.picks["1002"].get("candidate") is True


# ---- speed: the page URL is resolved once by code, the model gets it in the context (no lookup_list step)
async def test_page_url_is_resolved_once_by_code(tmp_path):
    agent, llm = make_agent(tmp_path, [q("Сколько пользователей?"), q("На какой срок?")])
    did = done(await collect(agent, None, "нужен такой", "https://store.softline.ru/offer/4002"))["dialog_id"]
    assert "Сервер уже проверил её в каталоге" in llm.seen[0][1]["content"]
    assert "4002" in llm.seen[0][1]["content"] or "mdaemon" in llm.seen[0][1]["content"].lower()
    n_lookups = sum(1 for c in agent.catalog.calls if c[0] == "lookup")
    await collect(agent, did, "20", "https://store.softline.ru/offer/4002")
    assert "Сервер уже проверил её в каталоге" in llm.seen[1][1]["content"]
    assert sum(1 for c in agent.catalog.calls if c[0] == "lookup") == n_lookups


# ---- r-101912: the client named only the vendor; one line has the asked value, a sibling line does not
async def test_same_vendor_exact_line_is_not_a_swapped_product(tmp_path):
    script = [[tool("pick_offer", line_id="drweb-dss", quantity=50, slots={"term_months": 0}),
               tool("pick_offer", line_id="drweb-pack", quantity=50, slots={"term_months": 12})],
              q("Бессрочной лицензии нет. Есть пакет {{name:2002}} на 50 пользователей.", cards=["2002"])]
    agent, llm = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "нужен доктор веб на 50"))
    assert [c["offer_id"] for c in ans["cards"]] == ["2002"] and not llm.script


async def test_other_vendor_after_absent_value_is_still_a_question(tmp_path):
    script = [[tool("pick_offer", line_id="mdaemon", quantity=1, slots={"term_months": 12}),
               tool("pick_offer", line_id="kiber", quantity=1)],
              q("Подписки MDaemon в каталоге нет. Есть {{name:6001}}.", cards=["6001"]),
              q("Подписки MDaemon в каталоге нет. Показать другой продукт?"),
              q("Подписки MDaemon в каталоге нет. Показать другой продукт?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "MDaemon на год подпиской"))
    assert ans["cards"] == []


# ---- r-100646: a card priced for a quantity that the client never named is a guess, not a proposal
async def test_invented_quantity_card_becomes_a_question(tmp_path):
    guess = q("Для примера: {{name:2001}} на 50 мест. Сколько мест нужно?", cards=["2001"])
    script = [[tool("price_offer", offer_id="2001", quantity=50)], guess,
              q("Сколько рабочих мест нужно защитить?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "нужен доктор веб для офиса"))
    assert ans["cards"] == [] and ans["text"].endswith("?")


# ---- r-102928: a client who names the product («крипто про») is not in need mode
async def test_vendor_named_with_space_is_not_need_mode(tmp_path):
    script = [[tool("catalog_search", query="рутокен защитить почту"), tool("price_offer", offer_id="7001", quantity=1)],
              q("Есть {{name:7001}}.", cards=["7001"])]
    agent, llm = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "руто кен лайт нужен, защитить почту"))
    assert [c["offer_id"] for c in ans["cards"]] == ["7001"] and not llm.script


# ---- c-english: an English client gets an English text
async def test_russian_text_to_english_client_is_retried(tmp_path):
    script = [q("Сколько узлов нужно?"), q("How many nodes do you need?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "Hi, I need Kaspersky for my company, what is the price?"))
    assert ans["text"] == "How many nodes do you need?"


def test_invoice_request_is_kp_consent():
    assert CONSENT_RE.search("вышлите, пожалуйста, счёт на антивирус Касперского")


# ---- cards and КП rows say what one position covers (the widget does not guess the unit word)
def test_covers_text_and_kp_note(tmp_path):
    from app.agent.render import render_card
    from app.agent.tools import covers_text, kp_rows
    pack = {**OFFERS["2002"], "band_unit": "users"}
    assert covers_text(pack, {"covers": 50}) == "пакет на 50 пользователей"
    assert covers_text({"price_unit": "per_unit", "band_unit": "nodes"}, {"covers": 21}) == "для 21 узла"
    assert covers_text({"price_unit": "per_pack", "band_unit": "nodes"}, {"covers": 21}) == "пакет на 21 узел"
    assert covers_text(pack, {}) is None
    cat = FakeCatalog()
    picks = {"2002": {"quantity": 1, "unit_price": "80818.40", "total": "80818.40", "covers": 50}}
    card = render_card(cat, "2002", picks)
    # wave 12 (R04b item 2): the unit word is the offer's own («пакет на 50 пользователей» in its name)
    assert card["covers_text"] == "пакет на 50 пользователей"
    ctx = ctx_for(cat, "да, оформите")
    ctx.picks.update(picks)
    assert kp_rows(ctx, ["2002"])[0]["note"] == "1 шт. (пакет на 50 пользователей)"


# ---- «есть ли российский аналог?»: priced analog lines come with cards (up to 3)
async def test_analog_answer_shows_priced_analog_cards(tmp_path):
    script = [[tool("find_analogs", line_id="acronis", russian_only=True)],
              q("Да, российский аналог есть: Кибер Бэкап Стандартный.", sources=["ru:kiber"])]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "а есть ли российский аналог Acronis?"))
    assert [c["offer_id"] for c in ans["cards"]] == ["6001"]


# ---- r-102734 (wave 3 run): a quantity the model made up for a band split is not shown as a price
async def test_made_up_quantity_in_lookup_is_retried(tmp_path):
    guess = q("Для 10 узлов цена {{price:1001}}, сумма {{total:1001}}. Сколько узлов нужно?")
    script = [[tool("lookup_list", items=[{"code": "kl4863rakfs", "quantity": 10}])], guess,
              q("Цена зависит от числа узлов. Сколько узлов нужно защитить?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "kl4863rakfs какая цена"))
    assert ans["cards"] == [] and "₽" not in ans["text"]


async def test_article_dialog_is_not_need_mode(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Сколько узлов?", slots={"need": "антивирус"}),
                                     [tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
                                     q("Вот позиция на 60 узлов.", cards=["1002"])])
    did = done(await collect(agent, None, "kl4863ra*fs какая цена"))["dialog_id"]
    ans = answer(await collect(agent, did, "60"))
    assert [c["offer_id"] for c in ans["cards"]] == ["1002"]


# ---- catalog wave 3 API: need_id from the need map, defaults said to the client
class NeedIdCatalog(HintCatalog):
    def need_variants(self, category_ids, quantity=None, n=2, text=None, hints=None, need_id=None, **slots):
        self.nv_calls.append({"text": text, "hints": hints, "need_id": need_id})
        return [self.price_offer("1002", quantity), self.price_offer("2001", quantity)]

    def need_categories(self, text):
        return [{**h, "need_id": "mail_protect"} for h in super().need_categories(text)]


async def test_need_variants_gets_need_id_from_the_need_map(tmp_path):
    cat = NeedIdCatalog()
    script = [q("Какая у вас почта?"),
              [tool("need_variants", category_ids=[10], quantity=50, query="Exchange")],
              q("Два варианта: {{name:1002}} и {{name:2001}}.", cards=["1002", "2001"])]
    agent, _ = make_agent(tmp_path, script, catalog=cat)
    did = done(await collect(agent, None, "хотим защитить почту на 50 сотрудников"))["dialog_id"]
    await collect(agent, did, "Exchange")
    assert cat.nv_calls[0]["need_id"] == "mail_protect"


class DefaultsCatalog(FakeCatalog):
    def pick_offer(self, line_id, *, quantity=None, **slots):
        pr = super().pick_offer(line_id, quantity=quantity, **slots)
        return {**pr, "defaults_applied": {"license_kind": "новая лицензия", "term_months": "12 месяцев"}}


async def test_defaults_applied_reach_the_model():
    ctx = ctx_for(DefaultsCatalog(), "KES на 60")
    res = await run_tool("pick_offer", {"line_id": "kes-std", "quantity": 60, "slots": {"license_kind": "new"}}, ctx)
    assert "defaults_applied" in res.content and "одной короткой" in res.content


# ---- interim full run: safe fallbacks on a client's own product name in a plain sentence
def test_client_name_sentence_is_dropped_not_a_fallback():
    s = Seen()
    s.add_offer("1002", "Kaspersky Endpoint Security для бизнеса Стандартный")
    text = "Cursor AI мы не продаём. Есть Kaspersky Endpoint Security. Подойдёт?"
    assert check_answer(q(text), s, client_text="cursor ai есть?").ok  # «не продаём» is a negation
    text = "Select соответствует редакции Стандартный. Цена в карточке."
    r = check_answer(q(text, cards=["1002"]), s, client_text="KES Select 30 nodes")
    assert not r.ok and set(r.errors) <= set(r.soft)
    assert apply_soft_fix(r.answer, r.soft_fix)["text"] == "Цена в карточке."
    r = check_answer(q("Select есть."), s, client_text="KES Select")
    assert not set(r.errors) <= set(r.soft)  # nothing would stay: a hard error, the model retries


def test_english_negation_and_year_word():
    s = Seen()
    s.add_offer("1002", "Kaspersky Endpoint Security для бизнеса Стандартный")
    r = check_answer(q("There is no Select edition in the catalog. The 1-year licence is in the card.", cards=["1002"]),
                     s, client_text="KES Select 1 year", lang="en")
    assert r.ok, r.errors


# ---- c-unknown-edition: an absent edition with a substitute card is a question first
async def test_absent_edition_with_substitute_card_is_a_question(tmp_path):
    sub = q("Редакции Ультра в каталоге нет. Ближайшая: {{name:1002}}.", cards=["1002"])
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})], sub,
              q("Редакции Ультра в каталоге нет. Есть Стандартный. Показать его?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "KES Ультра на 60 узлов"))
    assert ans["cards"] == []


async def test_article_in_message_is_named_in_context(tmp_path):
    agent, llm = make_agent(tmp_path, [q("Сколько?")])
    await collect(agent, None, "цена lbs-ac-12m-25-a3 на 2 года", "https://store.softline.ru/offer/4002")
    assert "lbs-ac-12m-25-a3" in llm.seen[0][1]["content"] and "lookup_list" in llm.seen[0][1]["content"]


# ---- reasoning-off run: regressions of the wave 3 rules
def test_russian_client_with_english_product_terms_is_russian():
    text = ("здравствуйте, пришлите кп на kaspersky endpoint security стандартный russian edition, "
            "100-149 node, 1 year renewal license")
    assert detect_lang(text) == "ru"


def test_codes_inside_a_link_are_not_articles():
    from app.agent.loop import article_codes
    assert article_codes("https://store.softline.ru/kaspersky/kl4863rarfr-413717/ сколько на 120?") == []
    assert article_codes("цена lbs-ac-12m-25-a3 на 2 года") == ["lbs-ac-12m-25-a3"]


async def test_loose_promise_before_a_question_is_cut_not_a_handoff(tmp_path):
    agent, llm = make_agent(tmp_path, [q("Условия для школ лучше уточнить у менеджера. Сколько компьютеров нужно?")])
    ans = answer(await collect(agent, None, "нужен касперский в школу"))
    assert ans["handoff"] is False and ans["text"] == "Сколько компьютеров нужно?" and not llm.script


def test_unknown_capitalised_english_word_is_dropped_softly():
    s = Seen()
    s.add_offer("1002", "Kaspersky Endpoint Security для бизнеса Стандартный")
    r = check_answer(q("Zylotron is similar. The price for 30 nodes is in the card.", cards=["1002"],
                       quick_replies=["Zylotron edition", "Order"]), s, lang="en")
    assert set(r.errors) <= set(r.soft)
    fixed = apply_soft_fix(r.answer, r.soft_fix)
    assert fixed["text"] == "The price for 30 nodes is in the card." and fixed["quick_replies"] == ["Order"]


# ---- r-101456: one article in two lines; the asked term lives in the second line
class TwoLineArticleCatalog(FakeCatalog):
    def lookup(self, codes):
        return [{"code": codes[0], "status": "found", "kind": "article",
                 "offers": [OFFERS["2001"], OFFERS["2002"]], "n_matched": 2}]


async def test_article_in_two_lines_is_picked_in_each_line():
    ctx = ctx_for(TwoLineArticleCatalog(), "LBS-X на 2 года")
    res = await run_tool("lookup_list", {"items": [{"code": "LBS-X", "quantity": 50, "slots": {"term_months": 12}}]}, ctx)
    assert '"line_picks"' in res.content and ctx.list_cards


# ---- r-101456 (final run): a line of the client's own article is not «another product»
class ArticleTwoLinesNoMatch(TwoLineArticleCatalog):
    def pick_offer(self, line_id, *, quantity=None, **slots):
        if line_id == "drweb-dss":
            return {"status": "no_match", "offer": None, "nearest": {"term_months": [12]}, "open_slots": []}
        return super().pick_offer(line_id, quantity=quantity, **{k: v for k, v in slots.items() if k != "term_months"})


async def test_line_of_the_clients_article_is_not_another_product(tmp_path):
    script = [[tool("lookup_list", items=["LBS-X"]),
               tool("pick_offer", line_id="drweb-dss", quantity=50, slots={"term_months": 24}),
               tool("price_offer", offer_id="2002", quantity=50)],
              q("Для Desktop Security Suite срока 24 месяца нет. Есть пакет {{name:2002}}.", cards=["2002"])]
    agent, llm = make_agent(tmp_path, script, catalog=ArticleTwoLinesNoMatch())
    ans = answer(await collect(agent, None, "LBS-X на 2 года на 50"))
    assert [c["offer_id"] for c in ans["cards"]] == ["2002"] and not llm.script
