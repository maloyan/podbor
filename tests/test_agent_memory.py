from app.agent.checker import Seen
from app.agent.memory import DialogStore


def test_dialog_lifecycle(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    did = st.create(page_url="https://store.softline.ru/x")
    d = st.get(did)
    assert d["status"] == "open" and d["slots"] == {} and d["page_url"].endswith("/x")
    st.add_message(did, "user", "мой тел +7 999 123-45-67", masked="мой тел [тел]")
    st.add_message(did, "assistant", "Принято")
    msgs = st.messages(did)
    assert msgs[0]["content"].startswith("мой тел +7") and msgs[0]["masked"] == "мой тел [тел]"
    st.update_slots(did, {"quantity": 50, "term_months": None})
    st.update_slots(did, {"need": "защита почты"})
    assert st.get(did)["slots"] == {"quantity": 50, "need": "защита почты"}
    s = Seen()
    s.add_offer("1002", name="Kaspersky")
    st.save_seen(did, s)
    assert "1002" in st.get_seen(did).offer_ids
    st.add_step(did, turn=1, n=1, tool="catalog_search", args={"query": "почта"}, result_summary="3 линии",
                result_size=120, ms=5)
    assert st.steps(did)[0]["tool"] == "catalog_search"
    st.add_usage(did, calls=2, tokens_in=1000, tokens_out=100, cost_rub=0.5)
    st.add_usage(did, calls=1, tokens_in=10, tokens_out=1, cost_rub=0.1)
    u = st.get(did)["usage"]
    assert u["calls"] == 3 and u["tokens_in"] == 1010 and abs(u["cost_rub"] - 0.6) < 1e-9
    st.set_status(did, "handoff", reason="нет цены", summary="клиент хочет MDaemon")
    assert st.get(did)["status"] == "handoff"
    assert [x["id"] for x in st.list_dialogs(status="handoff")] == [did]


def test_rolling_summary(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite", keep_last=4)
    did = st.create()
    for i in range(6):
        st.add_message(did, "user", f"вопрос {i}", masked=f"вопрос {i}")
        st.add_message(did, "assistant", f"ответ {i}")
    summary, recent = st.history_for_model(did)
    assert len(recent) == 4
    assert "вопрос 0" in summary and "вопрос 5" not in summary
    assert recent[-1]["content"] == "ответ 5"


def test_manager_messages_are_not_sent_as_assistant(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    did = st.create()
    st.add_message(did, "user", "привет", masked="привет")
    st.add_message(did, "manager", "Здравствуйте, это менеджер")
    _, recent = st.history_for_model(did)
    assert recent[-1]["role"] == "assistant" and recent[-1]["content"].startswith("[сообщение менеджера магазина (достоверно)]")


def test_kp_and_draft(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    did = st.create()
    kp = st.add_kp(did, "/tmp/a.pdf", [{"offer_id": "1002", "quantity": 50}])
    assert st.get_kp(kp)["status"] == "draft"
    st.approve_kp(kp)
    assert st.get_kp(kp)["status"] == "approved"
    st.set_draft(did, {"text": "черновик"})
    assert st.get(did)["draft"]["text"] == "черновик"
    st.set_draft(did, None)
    assert st.get(did)["draft"] is None


def test_stats(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    a, b = st.create(), st.create()
    st.add_message(a, "user", "x", masked="x")
    st.add_usage(a, calls=1, tokens_in=100, tokens_out=10, cost_rub=0.2)
    st.set_status(b, "handoff")
    s = st.stats()
    assert s["dialogs"] == 2 and s["handoff"] == 1 and s["handoff_share"] == 0.5
    assert s["tokens_in"] == 100 and abs(s["cost_rub"] - 0.2) < 1e-9


# ---- wave 2
import sqlite3

from app.kb.kb import KnowledgeBase


def _old_store_table(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE unanswered (id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, ts REAL, question TEXT)")
    con.execute("INSERT INTO unanswered(dialog_id, ts, question) VALUES ('d0', 1.0, 'старый вопрос')")
    con.commit()
    con.close()


def _old_kb_table(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE unanswered (id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, "
                "question TEXT NOT NULL, created_at TEXT NOT NULL)")
    con.commit()
    con.close()


def test_unanswered_one_table_for_kb_and_store_any_order(tmp_path):
    for i, make_old in enumerate((_old_store_table, _old_kb_table, None)):
        db = tmp_path / f"d{i}.sqlite"
        if make_old:
            make_old(db)
        st = DialogStore(db)
        kb = KnowledgeBase(db_path=str(db))
        kb.log_unanswered("d1", "можно ли оплатить биткоинами?")  # raised OperationalError before
        st.log_unanswered("d2", "есть ли офис в Алматы?")
        qs = [r["question"] for r in st.unanswered()]
        assert "можно ли оплатить биткоинами?" in qs and "есть ли офис в Алматы?" in qs
        assert len(kb.unanswered()) == len(st.unanswered())


def test_stats_outcomes_and_closed_without_manager(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    ids = {}
    for name, outcomes, status in [("offer", ["clarify", "offer"], "open"), ("kb", ["kb"], "open"),
                                   ("open_q", ["clarify"], "open"), ("ho", ["offer", "handoff"], "handoff"),
                                   ("ref", ["refuse"], "open")]:
        did = st.create()
        st.touch(did, turn=True)
        for o in outcomes:
            st.set_outcome(did, o)
        st.set_status(did, status)
        ids[name] = did
    s = st.stats()
    assert s["outcomes"] == {"offer": 1, "kb": 1, "clarify": 1, "handoff": 1, "refuse": 1}
    assert s["closed_without_manager"] == 3  # offer, kb, refuse; not the open clarify dialog


def test_kb_added_search(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    st.kb_add("Можно ли оплатить картой физлица счёт для ООО?", "Нет, счёт ООО оплачивает только юрлицо.", "Анна")
    assert st.kb_added_search("можно оплатить картой физлица счёт ООО")[0]["author"] == "Анна"
    assert st.kb_added_search("доставка ключей") == []
