import json

from app.agent.checker import Seen
from app.agent.memory import DialogStore
from app.agent.tools import TOOL_SCHEMAS, ToolContext, run_tool
from tests.fakes import FakeCatalog, FakeKB, FakeKP


def ctx(tmp_path, client_text="хочу защитить почту"):
    st = DialogStore(tmp_path / "d.sqlite")
    did = st.create()
    return ToolContext(catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"), store=st,
                       dialog_id=did, seen=Seen(), picks={}, client_text=client_text)


def test_eleven_tools_with_schemas():
    names = [t["function"]["name"] for t in TOOL_SCHEMAS]  # wave 4 added product_page (the product card)
    assert names == ["catalog_search", "lookup_list", "line_variants", "pick_offer", "price_offer", "need_variants",
                     "find_analogs", "kb_search", "kp_draft", "product_page", "handoff"]
    for t in TOOL_SCHEMAS:
        assert t["type"] == "function" and t["function"]["parameters"]["type"] == "object"


async def test_catalog_search_records_seen_and_need_hits(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("catalog_search", {"query": "почта"}, c)
    data = json.loads(r.content)
    assert data["lines"] and all("line_id" in x for x in data["lines"])
    assert data["need_hits"][0]["category_ids"] == [20]
    assert {x["line_id"] for x in data["lines"]} <= c.seen.line_ids
    assert "kaspersky" in c.seen.vocab
    assert r.summary


async def test_catalog_search_caps_results(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("catalog_search", {"query": ""}, c)
    assert len(json.loads(r.content)["lines"]) <= 8


async def test_pick_offer_exact_records_pick_and_slots(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("pick_offer", {"line_id": "kes-std", "quantity": 50,
                                      "slots": {"license_kind": "new", "bogus": 1}}, c)
    data = json.loads(r.content)
    assert data["status"] == "exact" and data["offer"]["offer_id"] == "1002"
    assert c.picks["1002"]["quantity"] == 50 and c.picks["1002"]["total"] == "132500"
    assert "1002" in c.seen.offer_ids and "kl4863raqfs" in c.seen.articles
    assert "offer:1002" in c.seen.sources
    assert c.slot_updates["quantity"] == 50 and c.slot_updates["license_kind"] == "new"
    assert c.slot_updates["line_id"] == "kes-std"


async def test_pick_offer_no_match_gives_nearest(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("pick_offer", {"line_id": "mdaemon", "slots": {"edition": "Standard"}}, c)
    data = json.loads(r.content)
    assert data["status"] == "no_match" and data["nearest"]["edition"] == ["Enterprise", "Pro"]
    assert "enterprise" in c.seen.vocab


async def test_pick_offer_no_price_hints_handoff(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("pick_offer", {"line_id": "mdaemon", "slots": {"edition": "Pro"}}, c)
    data = json.loads(r.content)
    assert data["status"] == "no_price" and "менеджер" in data["hint"]


async def test_find_analogs_registers_russian_source(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("find_analogs", {"line_id": "acronis", "russian_only": True}, c)
    data = json.loads(r.content)
    assert data["lines"][0]["line_id"] == "kiber"
    assert data["lines"][0]["source_id"] == "ru:kiber" and "ru:kiber" in c.seen.sources


async def test_kb_search_sources_and_unanswered(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("kb_search", {"query": "доставка лицензий"}, c)
    assert json.loads(r.content)["entries"][0]["source_id"] == "kb:delivery"
    assert "kb:delivery" in c.seen.sources
    await run_tool("kb_search", {"query": "квантовый телепорт"}, c)
    assert c.store.unanswered()[0]["question"] == "квантовый телепорт"


async def test_lookup_list(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("lookup_list", {"items": ["kl4863raq*", "нет такого"]}, c)
    items = json.loads(r.content)["items"]
    assert items[0]["status"] == "candidates" and items[1]["status"] == "not_found"
    assert {o["offer_id"] for o in items[0]["offers"]} == {"1002", "1003"}


async def test_kp_draft_needs_consent(tmp_path):
    c = ctx(tmp_path, client_text="а что по срокам?")
    await run_tool("pick_offer", {"line_id": "kes-std", "quantity": 50, "slots": {"license_kind": "new"}}, c)
    r = await run_tool("kp_draft", {"items": [{"offer_id": "1002", "quantity": 50}]}, c)
    assert "error" in json.loads(r.content)
    c.client_text = "да, оформите КП"
    r = await run_tool("kp_draft", {"items": [{"offer_id": "1002", "quantity": 50}], "client": "ООО Ромашка"}, c)
    data = json.loads(r.content)
    assert data["status"] == "draft" and c.kp_url.startswith("/kp/")
    item = c.kp_builder.calls[0]["items"][0]
    assert item["article"] == "KL4863RAQFS" and str(item["price"]) == "2650" and item["quantity"] == 50


async def test_kp_draft_rejects_unseen_or_unpriced(tmp_path):
    c = ctx(tmp_path, client_text="да, давайте КП")
    r = await run_tool("kp_draft", {"items": [{"offer_id": "1002", "quantity": 5}]}, c)
    assert "error" in json.loads(r.content)
    await run_tool("pick_offer", {"line_id": "mdaemon", "slots": {"edition": "Pro"}}, c)
    r = await run_tool("kp_draft", {"items": [{"offer_id": "4001", "quantity": 1}]}, c)
    assert "error" in json.loads(r.content)


async def test_handoff_sets_status(tmp_path):
    c = ctx(tmp_path)
    await run_tool("handoff", {"reason": "нет цены", "summary": "MDaemon Pro 50"}, c)
    assert c.store.get(c.dialog_id)["status"] == "handoff" and c.handoff["reason"] == "нет цены"


async def test_unknown_tool_and_bad_args_return_error(tmp_path):
    c = ctx(tmp_path)
    assert "error" in json.loads((await run_tool("nope", {}, c)).content)
    assert "error" in json.loads((await run_tool("pick_offer", {}, c)).content)


async def test_offer_id_as_line_id_is_resolved(tmp_path):
    c = ctx(tmp_path)
    await run_tool("pick_offer", {"line_id": "kes-std", "quantity": 50, "slots": {"license_kind": "new"}}, c)
    r = await run_tool("pick_offer", {"line_id": "1002", "quantity": 50, "slots": {"license_kind": "new"}}, c)
    assert json.loads(r.content)["status"] == "exact"


async def test_kb_error_retries_with_clean_query(tmp_path):
    c = ctx(tmp_path)

    class PickyKB(FakeKB):
        def search(self, query, k=3):
            if "." in query:
                raise RuntimeError("fts5: syntax error")
            return super().search(query, k)

    c.kb = PickyKB()
    r = await run_tool("kb_search", {"query": "Dr.Web доставка лицензий"}, c)
    assert json.loads(r.content)["entries"]


# ---- wave 2
async def test_kp_rows_come_from_the_stored_pick_of_a_pack(tmp_path):
    """A pack of 50 at 80,818.40 must stay 1 × 80,818.40 in the КП, whatever quantity the model sends."""
    c = ctx(tmp_path, client_text="да, оформите КП")
    pr = json.loads((await run_tool("price_offer", {"offer_id": "2002", "quantity": 50}, c)).content)
    assert pr["status"] == "exact" and pr["quantity"] == 1 and pr["covers"] == 50 and pr["total"] == 80818.4
    r = await run_tool("kp_draft", {"items": [{"offer_id": "2002", "quantity": 50}]}, c)
    assert json.loads(r.content)["status"] == "draft"
    row = c.kp_builder.calls[0]["items"][0]
    assert row["quantity"] == 1 and str(row["price"]) == "80818.40" and str(row["total"]) == "80818.40"
    # a different quantity must go through price_offer first
    r = await run_tool("kp_draft", {"items": [{"offer_id": "2002", "quantity": 70}]}, c)
    assert "price_offer" in json.loads(r.content)["error"]
    # offer ids only is the normal form
    r = await run_tool("kp_draft", {"items": ["2002"]}, c)
    assert json.loads(r.content)["status"] == "draft"


async def test_kp_refuses_unpriced_and_mismatched_totals(tmp_path):
    c = ctx(tmp_path, client_text="да, КП")
    c.seen.add_offer("1002")
    r = await run_tool("kp_draft", {"items": ["1002"]}, c)
    assert "сначала" in json.loads(r.content)["error"].lower()
    await run_tool("price_offer", {"offer_id": "1002", "quantity": 60}, c)
    c.picks["1002"]["total"] = "999999"  # a corrupted pick must not reach the PDF
    r = await run_tool("kp_draft", {"items": ["1002"]}, c)
    assert "не равен" in json.loads(r.content)["error"] and not c.kp_builder.calls


async def test_hardware_quantity_100_is_price_times_100(tmp_path):
    c = ctx(tmp_path, client_text="да, КП")
    pr = json.loads((await run_tool("price_offer", {"offer_id": "7001", "quantity": 100}, c)).content)
    assert pr["quantity"] == 100 and pr["total"] == 219000
    await run_tool("kp_draft", {"items": ["7001"]}, c)
    row = c.kp_builder.calls[0]["items"][0]
    assert row["quantity"] == 100 and str(row["total"]) == "219000"


async def test_lookup_list_prices_each_exact_item(tmp_path):
    c = ctx(tmp_path)
    r = await run_tool("lookup_list", {"items": [{"code": "KL4863RAQFS", "quantity": 60},
                                                 {"code": "LBW-PACK-50", "quantity": 50},
                                                 {"code": "kl4863ra*", "quantity": 60},
                                                 {"code": "R7-PRO-1", "quantity": 3},
                                                 {"code": "нет такого"}]}, c)
    items = json.loads(r.content)["items"]
    assert [i["status"] for i in items] == ["priced", "priced", "candidates", "no_price", "not_found"]
    assert items[0]["total"] == 159000 and items[1]["quantity"] == 1
    assert c.picks["1002"]["quantity"] == 60 and c.picks["2002"]["covers"] == 50
    assert {"1002", "2002", "8001"} <= set(c.list_cards)


async def test_repeated_ambiguous_pick_is_blocked(tmp_path):
    c = ctx(tmp_path)
    args = {"line_id": "kes-std", "quantity": 60}
    first = json.loads((await run_tool("pick_offer", args, c)).content)
    assert first["status"] == "ambiguous" and first["split_slot"] == "license_kind"
    assert c.split["slot"] == "license_kind"
    again = json.loads((await run_tool("pick_offer", args, c)).content)
    assert "не повторяй" in again["error"]
    await run_tool("pick_offer", {"line_id": "mdaemon", "slots": {"edition": "Standard"}}, c)
    stop = json.loads((await run_tool("pick_offer", {"line_id": "acronis", "quantity": 5}, c)).content)
    assert "остановись" in stop["error"]


async def test_no_match_records_absent_value(tmp_path):
    c = ctx(tmp_path)
    r = json.loads((await run_tool("pick_offer", {"line_id": "mdaemon", "slots": {"edition": "Standard"}}, c)).content)
    assert r["status"] == "no_match" and c.absent == ["edition=Standard"]


async def test_line_variants_skipped_after_exact(tmp_path):
    c = ctx(tmp_path)
    await run_tool("pick_offer", {"line_id": "kes-std", "quantity": 60, "slots": {"license_kind": "new"}}, c)
    n = len(c.catalog.calls)
    r = json.loads((await run_tool("line_variants", {"line_id": "kes-std"}, c)).content)
    assert "не нужен" in r["note"] and len(c.catalog.calls) == n


async def test_need_variants_two_priced_vendors(tmp_path):
    c = ctx(tmp_path)
    first = json.loads((await run_tool("need_variants", {"category_ids": [10], "quantity": 50}, c)).content)
    assert "вопрос" in first["error"]  # one clarifying question comes first
    c.dialog_slots = {"questions_asked": 1}
    r = json.loads((await run_tool("need_variants", {"category_ids": [10], "quantity": 50}, c)).content)
    vs = r["variants"]
    assert len(vs) == 2 and all(v["status"] == "exact" for v in vs)
    assert len({v["offer"]["name"].split()[0] for v in vs}) == 2
    assert set(c.variant_ids) <= set(c.picks)


async def test_handoff_rejects_negative_reason_and_builds_summary(tmp_path):
    # wave 4: a plain discount ask is served by the 5 % coupon; a discount of 20 % is a hand-off
    c = ctx(tmp_path, client_text="а скидку 20 % дадите?")
    r = json.loads((await run_tool("handoff", {"reason": "менеджер не требуется", "summary": "-"}, c)).content)
    assert "error" in r and c.store.get(c.dialog_id)["status"] == "open"
    c.dialog_slots = {"need": "защита почты", "quantity": 50}
    await run_tool("price_offer", {"offer_id": "1002", "quantity": 50}, c)
    await run_tool("handoff", {"reason": "скидка", "summary": "просит скидку"}, c)
    summ = c.store.get(c.dialog_id)["handoff_summary"]
    # wave 6: plain Russian sentences, no key=value
    assert "Клиенту нужно сейчас: защита почты, на 50." in summ and "=" not in summ.split("×")[0].replace("= ", "")
    assert "132 500 ₽" in summ and "Открытый вопрос клиента: «а скидку 20 % дадите?»" in summ


async def test_line_variants_uses_family_variants_when_present(tmp_path):
    c = ctx(tmp_path)
    called = []
    c.catalog.family_variants = lambda lid, **sl: called.append(lid) or {
        "line": {"line_id": lid, "title": "MDaemon"}, "dimensions": {"term_months": [12, 24, 36]},
        "open_slots": ["term_months"], "offers": [], "n_offers": 135, "n_priced": 100,
        "lines_used": ["mdaemon", "mdaemon-ms"]}
    r = json.loads((await run_tool("line_variants", {"line_id": "mdaemon"}, c)).content)
    assert called == ["mdaemon"] and r["dimensions"]["term_months"] == [12, 24, 36]
    assert "mdaemon-ms" in c.seen.line_ids
