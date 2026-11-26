"""End to end on the emulator with no Webim account: new chat → client message → card → discount above 5 % →
summary for the operator → redirect_chat → the bot is silent → operator answer → KB draft."""
from tests.test_webim_fakes import Rig, env


async def test_full_story(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_DEPARTMENT="sales")
    rig = Rig(tmp_path)
    cid, r = await rig.drv.new_chat()
    assert r.status_code == 200 and r.json() == {"result": "ok"}
    await rig.drv.chat_started(cid, "https://store.softline.ru/kaspersky/")
    await rig.settle()
    await rig.drv.visitor_says(cid, "Не знаю, что нужно, хотим защитить почту и файлы на 50 сотрудников")
    await rig.settle()
    await rig.drv.visitor_says(cid, "А скидку 15 % дадите?")
    await rig.settle()
    await rig.drv.visitor_says(cid, "ау")
    await rig.settle()
    log = [(c["method"], c["body"].get("message", {}).get("kind"), c["body"].get("message", {}).get("text", ""))
           for c in rig.emu.calls]
    kinds = [m if m != "send_message" else k for m, k, _ in log]
    assert kinds[0] == "operator" and "ИИ-помощник" in log[0][2]               # greeting
    assert "keyboard" in kinds                                                    # buttons under the card
    assert any("Купить: https://store.softline.ru/" in t for _, _, t in log)      # the card with the link
    assert kinds[-1] == "redirect_chat"                                           # the last call: no answer to «ау»
    assert any(t.startswith("Кратко для оператора:") for _, _, t in log)
    assert rig.emu.chats[cid].redirected_to == {"dep_key": "sales"}
    assert rig.agent.turns[0][2] == "https://store.softline.ru/kaspersky/"
    await rig.drv.operator_says(cid, "Для 50 лицензий можем дать 7 %, оформлю КП.")
    r = await rig.drv.chat_closed(cid)
    assert r.json()["result"] == "closed:1"
    assert rig.bridge.state.kb_drafts()[0]["status"] == "draft"


async def test_main_app_mounts_the_webim_router(tmp_path, monkeypatch):
    import httpx

    from app.agent.memory import DialogStore
    from app.api.main import create_app
    from tests.test_webim_fakes import SECRET, FakeAgent
    env(monkeypatch)
    monkeypatch.setenv("WEBIM_DB_PATH", str(tmp_path / "webim.sqlite"))
    app = create_app(agent=FakeAgent(DialogStore(tmp_path / "d.sqlite")), web_dir=tmp_path / "web")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bot.test") as c:
        r = await c.post(f"/webim/webhook/{SECRET}", json={"event": "ping"})
        assert r.status_code == 200 and r.json() == {"result": "ok"}
        assert (await c.post("/webim/webhook/bad", json={"event": "ping"})).status_code == 403
