"""Wave 10 web items: «Проверка защит» link in the settings, the hand-off code not_in_feed on both screens and in the
mock, the replay tab and a real КП PDF in the read-only demo (?demo=1)."""
import json
from pathlib import Path

from tests.test_pilot_review import mk  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def test_proof_link_in_system_section():
    h = (WEB / "manager.html").read_text(encoding="utf-8")
    pop = h[h.index('id="system"'):h.index("</section>", h.index('id="system"'))]
    assert 'href="/proof"' in pop and "Проверка защит" in pop


def test_not_in_feed_labels():
    assert '["not_in_feed", "нет в фиде"]' in (WEB / "manager.js").read_text(encoding="utf-8")
    w = (WEB / "widget.js").read_text(encoding="utf-8")
    assert "Этого товара нет в прайс-фиде, цену уточнит менеджер" in w and "HANDOFF_STRIP[handoffCode]" in w
    assert "not_in_feed: 2" in (WEB / "mock.js").read_text(encoding="utf-8")


def test_version_tag_is_the_same_on_both_pages():
    import re
    tags = {re.search(r'WEB_VERSION = "([^"]+)"', (WEB / f).read_text(encoding="utf-8")).group(1)
            for f in ("index.html", "manager.html")}
    assert len(tags) == 1


def test_widget_marks_an_approved_kp():
    w = (WEB / "widget.js").read_text(encoding="utf-8")
    assert "КП, проверено менеджером (PDF)" in w and "markApprovedKp(msgs)" in w and "ans.kp_approved" in w


def test_demo_replay_and_kp_pdf(mk, tmp_path, monkeypatch):
    f = tmp_path / "replay_summary.json"
    f.write_text(json.dumps({"n": 3, "total_records": 495, "outcomes": {"offer": 1}}), encoding="utf-8")
    monkeypatch.setenv("REPLAY_SUMMARY_PATH", str(f))
    client, _ = mk()
    r = client.get("/api/manager/demo/replay")
    assert r.status_code == 200 and r.json()["n"] == 3 and r.json()["demo"] is True
    one = client.get("/api/manager/demo/dialogs/demo-check").json()
    assert one["kp"] and one["kp"]["url"].startswith("/api/manager/demo/kp/")
    pdf = client.get(one["kp"]["url"])
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    assert client.get("/api/manager/demo/kp/" + "0" * 32 + ".pdf").status_code == 404
    assert client.post("/api/manager/demo/kp/x/approve").status_code == 403


def test_demo_replay_missing(mk, tmp_path, monkeypatch):
    monkeypatch.setenv("REPLAY_SUMMARY_PATH", str(tmp_path / "none.json"))
    client, _ = mk()
    assert client.get("/api/manager/demo/replay").status_code == 404
