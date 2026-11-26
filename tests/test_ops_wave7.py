"""Wave 7, item 6: the step log rotates by size; old dialogs, КП files and requisites are deleted by retention."""
import time
from pathlib import Path

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM


def test_step_log_rotates_by_size(tmp_path, monkeypatch):
    monkeypatch.setenv("STEP_LOG_MAX_MB", "0.001")  # about 1 KB
    monkeypatch.setenv("STEP_LOG_BACKUPS", "2")
    agent = Agent(llm=ScriptedLLM([]), catalog=FakeCatalog(), kb=FakeKB(), kp_builder=None,
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    for i in range(200):
        agent._log({"dialog_id": "x", "n": i, "pad": "я" * 40})
    files = sorted(p.name for p in (tmp_path / "logs").iterdir())
    assert files == ["steps.jsonl", "steps.jsonl.1", "steps.jsonl.2"]
    assert all(p.stat().st_size < 3000 for p in (tmp_path / "logs").iterdir())
    last = (tmp_path / "logs" / "steps.jsonl").read_text().strip().splitlines()[-1]
    assert '"n": 199' in last


def test_purge_deletes_old_dialogs_kp_files_and_requisites(tmp_path):
    from app.api import kp_customer
    from app.api.purge import purge
    st = DialogStore(tmp_path / "d.sqlite")
    old, new = st.create(), st.create()
    for did in (old, new):
        st.add_message(did, "user", "привет", masked="привет")
        st.add_step(did, 1, 1, "catalog_search", {}, "ok")
        pdf = tmp_path / f"{did}.pdf"
        pdf.write_bytes(b"%PDF")
        st.add_kp(did, str(pdf), [])
        kp_customer.set_customer(st, did, {"company": "ООО «Ромашка»", "inn": "7707083893", "kpp": "773601001"}, "x")
    day = 86400
    st._exec("UPDATE dialogs SET updated=?, created=? WHERE id=?", (time.time() - 40 * day, time.time() - 40 * day, old))
    out = purge(st, days=30)
    assert out["dialogs"] == 1 and out["kp_files"] >= 1
    assert st.get(old) is None and st.get(new) is not None
    assert st.messages(old) == [] and st.steps(old) == [] and not [k for k in st.kps() if k["dialog_id"] == old]
    assert kp_customer.get_customer(st, old) is None and kp_customer.get_customer(st, new) is not None
    assert not Path(tmp_path / f"{old}.pdf").exists() and Path(tmp_path / f"{new}.pdf").exists()


def test_purge_zero_days_keeps_everything(tmp_path, monkeypatch):
    from app.api.purge import purge
    st = DialogStore(tmp_path / "d.sqlite")
    did = st.create()
    st._exec("UPDATE dialogs SET updated=0 WHERE id=?", (did,))
    monkeypatch.delenv("DIALOG_RETENTION_DAYS", raising=False)
    assert purge(st)["dialogs"] == 0 and st.get(did) is not None


# ---------------------------------------------------------------- 14. /version falls back to git

def test_version_falls_back_to_git(monkeypatch):
    from app.api import main
    monkeypatch.delenv("GIT_COMMIT", raising=False)
    monkeypatch.setattr(main, "_git_commit", lambda: "abc1234")
    assert main.commit_id() == "abc1234"
    monkeypatch.setenv("GIT_COMMIT", "fromenv")
    assert main.commit_id() == "fromenv"


def test_git_commit_never_fails(monkeypatch):
    from app.api import main
    monkeypatch.setenv("PATH", "/nonexistent")
    main._git_commit.cache_clear()
    assert main._git_commit() is None or isinstance(main._git_commit(), str)


# ---------------------------------------------------------------- 15. turns by the number of model calls

async def test_stats_count_turns_by_model_calls(tmp_path):
    from tests.fakes import ScriptedLLM, tool
    store = DialogStore(tmp_path / "d.sqlite")
    llm = ScriptedLLM([
        {"text": "Чем помочь?", "cards": [], "quick_replies": [], "sources": [], "handoff": False},
        [tool("pick_offer", line_id="kes-std", quantity=50, slots={"license_kind": "new"})],
        {"text": "Подходит {{name:1002}}.", "cards": ["1002"], "quick_replies": [], "sources": [], "handoff": False},
    ])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=None, store=store,
                  log_dir=tmp_path / "logs", notifier=TelegramNotifier(None, None))
    for msg in ("привет", "KES стандартный на 50 узлов", "позовите оператора"):
        [e async for e in agent.run_turn(None, msg, None)]
    t = store.stats()["turn_model_calls"]
    assert (t["none"], t["one"], t["several"]) == (1, 1, 1)
    assert t["share_none"] == round(1 / 3, 3) and t["turns"] == 3
