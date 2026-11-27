"""Wave 13 (last code wave): pack claims, simple licensing answers. Fakes only, no network."""
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM


class PackCatalog(FakeCatalog):
    def offer_dicts(self, line_id):
        return [{"id": "1", "price_unit": "per_pack", "pack_size": 10, "band_from": None, "band_to": 10},
                {"id": "2", "price_unit": "per_pack", "pack_size": 25, "band_from": None, "band_to": 25}]


def _agent(tmp_path, cat=None):
    return Agent(llm=ScriptedLLM([]), catalog=cat or PackCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")


def test_pack_claim_of_a_missing_size_is_cut(tmp_path):
    agent = _agent(tmp_path)
    cards = [{"offer_id": "1002", "name": "x"}]
    text = "Есть линейка на 3 пользователя. Цена в карточке ниже."
    out = agent._pack_claims(text, cards, "нужен продукт")
    assert "3 пользовател" not in out and "Цена в карточке" in out


def test_pack_claim_of_an_existing_size_stays(tmp_path):
    agent = _agent(tmp_path)
    cards = [{"offer_id": "1002", "name": "x"}]
    text = "Есть линейка на 10 пользователей. Цена в карточке ниже."
    assert agent._pack_claims(text, cards, "нужен продукт") == text


class SimpleKB(FakeKB):
    def __init__(self, res):
        super().__init__()
        self.res = res

    def simple_answer(self, question, page=None):
        return self.res


def _ctx(agent, url="https://store.softline.ru/redsoft/x/"):
    from app.agent.checker import Seen
    from app.agent.tools import ToolContext
    ctx = ToolContext(catalog=agent.catalog, kb=agent.kb, kp_builder=agent.kp_builder, store=agent.store,
                      dialog_id="d", seen=Seen(), picks={}, client_text="", dialog_slots={}, pages=None)
    ctx.page_url = url
    return ctx


def test_simple_licensing_question_is_answered_from_the_page_text(tmp_path):
    agent = _agent(tmp_path)
    agent.kb = SimpleKB({"kind": "page", "text": "Лицензия выдаётся на ядро сервера.", "section": "Правила лицензирования",
                         "url": "https://store.softline.ru/redsoft/x/"})

    class Done:
        def done(self): return True
        def cancelled(self): return False
        def exception(self): return None
        def result(self): return object()
    agent.pages = type("P", (), {"tasks": {"https://store.softline.ru/redsoft/x/": Done()}})()
    ctx = _ctx(agent)
    path, cand = agent._simple_licensing(ctx, "Лицензируется по ядрам или по серверам?", "ru")
    assert path == "fast_simple" and "ядро сервера" in cand["text"] and cand["sources"] == ["page:licensing"]


def test_simple_licensing_with_no_page_and_no_kb_goes_to_the_model(tmp_path):
    agent = _agent(tmp_path)
    agent.kb = SimpleKB({"kind": "none", "text": "Этого в карточке товара нет."})
    assert agent._simple_licensing(_ctx(agent), "Лицензируется по ядрам или по серверам?", "ru") is None


def test_price_question_is_not_a_simple_licensing_answer(tmp_path):
    agent = _agent(tmp_path)
    agent.kb = SimpleKB({"kind": "kb", "text": "x", "source_id": "kb:a"})
    assert agent._simple_licensing(_ctx(agent), "Сколько стоит, лицензируется по ядрам или по серверам?", "ru") is None


def test_equal_range_is_one_number():
    from app.agent import compose
    assert compose._equal_range("Срок 5–5 раб. дн. после оплаты.") == "Срок 5 рабочих дней после оплаты."
    assert compose._equal_range("Срок 2-2 рабочих дня.") == "Срок 2 рабочих дня."
    assert compose._equal_range("Версия 11-11 и 5-10 дней") == "Версия 11-11 и 5-10 дней"


def test_pack_claim_is_unchecked_without_offer_data(tmp_path):
    agent = _agent(tmp_path, FakeCatalog())  # no offer_dicts port
    text = "Есть линейка на 3 пользователя."
    assert agent._pack_claims(text, [{"offer_id": "1002", "name": "x"}], "") == text
