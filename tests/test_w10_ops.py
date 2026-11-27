"""Wave 10 ops: archive old stand dialogs (python -m app.api.archive_dialogs), what the cost tile measures, and the
refresh state file per catalog file (a test refresh on a copy must not show in the status of the real catalog)."""
import time

from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api import archive_dialogs as ad
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM

TOKEN = "t0k-wave10-manager"
H = {"X-Manager-Token": TOKEN}


def _store(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    old = st.create("old-1")
    new = st.create("new-1")
    for did in (old, new):
        st.add_message(did, "user", "нужен антивирус")
        st.add_message(did, "assistant", "Сколько рабочих мест?", meta={"path": "one_call", "calls": 1})
        st.touch(did, turn=True)
        st.set_status(did, "handoff", reason="тест", summary="тест", code="client_request")
    with st.lock:
        st.db.execute("UPDATE dialogs SET updated=?, created=? WHERE id=?", (time.time() - 36000, time.time() - 36000,
                                                                            old))
        st.db.commit()
    return st


def _client(tmp_path, monkeypatch, st):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    agent = Agent(llm=ScriptedLLM([]), catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=st, log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir(exist_ok=True)
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web))


def test_archive_hides_old_dialogs_and_keeps_them(tmp_path, monkeypatch):
    st = _store(tmp_path)
    c = _client(tmp_path, monkeypatch, st)
    before = time.time() - 3600
    assert {d["id"] for d in c.get("/api/manager/queue", headers=H).json()["dialogs"]} == {"old-1", "new-1"}
    assert c.get("/api/manager/stats", headers=H).json()["dialogs"] == 2
    assert ad.archive(st, before, dry_run=True) == ["old-1"] and ad.archived(st) == set()
    assert ad.archive(st, before) == ["old-1"]
    assert ad.archive(st, before) == []  # idempotent
    assert {d["id"] for d in c.get("/api/manager/queue", headers=H).json()["dialogs"]} == {"new-1"}
    assert {d["id"] for d in c.get("/api/manager/dialogs", headers=H).json()["dialogs"]} == {"new-1"}
    s = c.get("/api/manager/stats", headers=H).json()
    assert s["dialogs"] == 1 and s["archived_dialogs"] == 1 and s["handoff"] == 1 and s["turns"] == 1
    assert st.get("old-1") is not None and len(st.messages("old-1")) == 2  # kept in the store
    csv = c.get("/api/manager/export.csv", headers=H).text
    head, *rows = [r for r in csv.lstrip("﻿").splitlines() if r]
    assert head.split(";")[-1] == "archived"
    assert {r.split(";")[0]: r.split(";")[-1] for r in rows} == {"old-1": "1", "new-1": "0"}
    assert ad.archive(st, before, undo=True) == ["old-1"] and ad.archived(st) == set()


def test_archive_cli(tmp_path, capsys):
    st = _store(tmp_path)
    st.db.close()
    p = str(tmp_path / "d.sqlite")
    at = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - 3600)) + "+00:00"
    assert ad.main(["--path", p, "--before", at, "--dry-run"]) == 0
    assert "would archive 1 dialogs" in capsys.readouterr().out
    assert ad.main(["--path", p, "--before", at]) == 0
    assert "archived 1 dialogs" in capsys.readouterr().out
    assert ad.main(["--path", p, "--list"]) == 0 and capsys.readouterr().out.strip() == "old-1"
    assert ad.main(["--path", str(tmp_path / "none.sqlite"), "--before", at]) == 2


def test_live_sql_filters_dialogs_and_messages():
    assert ad._live_sql("SELECT a FROM dialogs") == \
        "SELECT a FROM dialogs WHERE id NOT IN (SELECT dialog_id FROM dialog_archive) "
    assert "WHERE dialog_id NOT IN (SELECT dialog_id FROM dialog_archive) AND role='assistant'" in \
        ad._live_sql("SELECT meta FROM messages WHERE role='assistant'")
    assert ad._live_sql("SELECT * FROM kb_added") == "SELECT * FROM kb_added"
    assert abs(ad.parse_time("2026-11-27T12:00") - ad.parse_time("2026-11-27T09:00+00:00")) < 1


def test_cost_tile_units(tmp_path, monkeypatch):
    st = _store(tmp_path)
    with st.lock:
        st.db.execute("UPDATE dialogs SET usage=?, turns=? WHERE id='new-1'", ('{"cost_rub": 0.6}', 3))
        st.db.execute("UPDATE dialogs SET usage=?, turns=? WHERE id='old-1'", ('{"cost_rub": 0.2}', 1))
        st.db.commit()
    s = _client(tmp_path, monkeypatch, st).get("/api/manager/stats", headers=H).json()
    assert s["active_dialogs"] == 2 and s["turns_per_dialog"] == 2.0 and s["cost_rub_per_turn"] == 0.2
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "web"
    js = (root / "manager.js").read_text(encoding="utf-8")
    assert "стоимость диалога" in js and "на реплику: " in js and "s.turns_per_dialog" in js
    assert 'id="s-cost-turn"' in (root / "manager.html").read_text(encoding="utf-8")


def test_refresh_state_file_is_per_catalog(tmp_path):
    from pathlib import Path

    from app.api import catalog_ops
    real, copy = Path(tmp_path / "catalog.sqlite"), Path(tmp_path / "catalog_refresh_test.sqlite")
    assert catalog_ops._state_file(real).name == "refresh_last.json"
    assert catalog_ops._state_file(copy).name == "refresh_last_catalog_refresh_test.json"
    assert catalog_ops._lock_file(real) != catalog_ops._lock_file(copy)
