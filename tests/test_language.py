"""A new language: what the model may change, what it may not, and what stays English."""

import json
from types import SimpleNamespace

from agent import i18n, i18n_layers
import pytest

from aegia_plugin.core import language

STOP = tuple("aegia.pilot." + name for name in ("stop_question", "stop_yes", "stop_no"))


class Model:
    """Translates by marking the English text; ``spoil`` changes single strings, ``swap`` confuses the judge."""

    def __init__(self, spoil=None, swap=(), broken=0):
        self.spoil, self.swap, self.broken, self.asked = spoil or {}, swap, broken, []

    def __call__(self, messages, think):
        task = json.loads(messages[1]["content"].split(":\n", 1)[-1])
        assert think is ("question" in next(iter(task.values())))
        if think:
            return self.judge(task)
        self.asked.append(len(task))
        if self.broken:
            self.broken -= 1
            return SimpleNamespace(content="I would rather not")
        keys = {text: key for key, text in language.originals().items()}
        reply = {ident: self.spoil.get(keys[row["ru"]], row["en"]) for ident, row in task.items()}
        return SimpleNamespace(content="```json\n" + json.dumps(reply, ensure_ascii=False).replace("\\n", "\n") + "\n```")

    def judge(self, task):
        english = language._catalog("en")
        refusals = {english[no] for _, _, no in language.CONSENTS}
        return SimpleNamespace(content=json.dumps({
            ident: "unclear" if row["question"] in self.swap else "b" if row["a"] in refusals else "a"
            for ident, row in task.items()}))


@pytest.fixture(autouse=True)
def clean():
    before = i18n_layers.registered_packs()
    yield
    for pack in i18n_layers.registered_packs():
        if pack not in before:
            i18n_layers.unregister_pack(pack)
    i18n.reset_language_cache()


def test_every_string_is_translated_once():
    model = Model()
    ready, english = language.make("pl", model)
    assert english == 0 and ready == len(language.originals())
    model.asked.clear()
    assert language.make("pl", model) == (ready, 0) and not model.asked


def test_only_changed_originals_are_asked_again(monkeypatch):
    language.make("pl", Model())
    known = language.originals()
    key = "aegia.pilot.one_image"
    monkeypatch.setattr(language, "originals", lambda: known | {key: "Пришлите ровно одно изображение."})
    assert set(language.missing("pl")) == {key}


@pytest.mark.parametrize(("source", "text", "why"), [
    ("Цена {cost}", "Preis", "placeholders"), ("Цена {cost}", "Preis {cost} {x.y}", "placeholders"),
    ("Подробности в /spend.", "Details in /ausgaben.", "commands"), ("Около 4 центов из $3", "Etwa 40 Cent von $3", "numbers"),
    ("Да\nНет", "Ja Nein", "lines"), ("Нет", "Нет", "russian"), ("Нет", "n" * 90, "length"), ("Нет", "", "empty"),
    ("Нет", None, "empty"), ("До 8000 байт", "Bis 8.000 Byte", None), ("со словом «локально»", "mit «локально»", "russian"),
    ("Откройте /help.", "/helpを開いてください。", None)])
def test_what_makes_a_translation_unusable(source, text, why):
    assert language.problem("ja" if why is None else "de", source, text) == why


def test_cyrillic_is_fine_where_people_write_it():
    assert language.problem("uk", "Нет", "Ні") is None


def test_a_broken_reply_costs_nothing_but_another_try():
    assert language.make("pl", Model(broken=5))[1] == 0


def test_a_model_that_never_answers_properly_is_not_asked_over_and_over():
    asked = []

    def call(messages, _think):
        asked.append(messages)
        return SimpleNamespace(content="Verstanden!")

    words = {f"w{number}": "Слово " * 100 for number in range(6)}
    assert language._all(call, "de", words) == {}
    assert len(asked) == len(list(language._batches(words, language.ROUNDS[0])))


def test_a_spoiled_string_stays_english_alone():
    key = "aegia.pilot.picture_done"
    assert language.make("pl", Model({key: "Gotowe."}))[1] == 1
    assert key not in language.saved("pl")


@pytest.mark.parametrize("case", ["judge", "same", "missing"])
def test_a_card_with_doubtful_buttons_is_english_as_a_whole(case):
    english = language._catalog("en")
    model = {"judge": Model(swap={english[STOP[0]]}), "same": Model({STOP[2]: english[STOP[1]]}),
             "missing": Model({STOP[1]: "{oops}"})}[case]
    language.make("pl", model)
    kept = language.saved("pl")
    assert not kept.keys() & set(STOP) and "aegia.pilot.picture_yes" in kept


def test_a_refused_card_is_tried_once_more():
    english = language._catalog("en")
    model = Model(swap={english[STOP[0]]})
    judged = model.judge

    def judge(task):
        answer = judged(task)
        model.swap = ()  # the second look is clear
        return answer

    model.judge = judge
    assert language.make("pl", model) == (len(language.originals()), 0)
    assert language.saved("pl").keys() >= set(STOP) and model.asked[-1] <= len(language.CONSENTS)


def test_cards_that_share_a_button_fall_together():
    model = Model(swap={language._catalog("en")["aegia.pilot.role_clear_question"]})
    language.make("pl", model)
    assert not language.saved("pl").keys() & {"aegia.pilot.role_no", "aegia.pilot.role_yes", "aegia.pilot.role_return_yes"}


def test_typed_words_must_match_their_hint_and_never_mean_no():
    language.make("pl", Model({language.SKIP_WORD: "pomiń"}))
    assert not language.saved("pl").keys() & {language.SKIP_WORD, language.SKIP_HINT}
    refusal = language._catalog("en")[STOP[2]]
    language.make("de", Model({language.YES_WORD: refusal}))
    assert language.YES_WORD not in language.saved("de")


def test_a_saved_language_is_offered_and_switched_to(monkeypatch):
    from aegia_plugin.core.words import tr

    monkeypatch.delenv("HERMES_LANGUAGE")
    language.make("pl", Model({language.PHRASE + "нет": "brak"}))
    offered = []

    def register(lang, words, *, endonym):
        offered.append((lang, endonym))
        i18n_layers.register_pack(lang, "core", words, source="test", endonym=endonym)

    language.offer_all(register)
    assert offered == [("pl", "Polski")]
    assert language.switch("pl") and i18n.get_language() == "pl"
    assert tr("нет") == "brak"
    assert language.switch("ru") and tr("нет") == "нет"


@pytest.fixture
def tool(monkeypatch):
    """The install tool with a card that records itself; the model behind it is the one above."""
    from aegia_plugin.core import delivery, owner_button
    from test_delivery import Tools

    monkeypatch.delenv("HERMES_LANGUAGE")
    language.switch("ru")
    state = SimpleNamespace(answer=True, cards=[], model=Model())
    monkeypatch.setattr(owner_button, "confirm", lambda _i, _s, _chat, text, yes, no: state.cards.append(text) or state.answer)
    monkeypatch.setattr(language, "_caller", lambda: state.model)
    tools = Tools()
    it = delivery.Delivery(tools)
    state.next_message = tools.access.completed.clear
    it.register_locale = lambda lang, words, *, endonym: i18n_layers.register_pack(lang, "core", words, source="test")
    state.ask = lambda name, **more: json.loads(it.handle({"operation": "install", "kind": "language", "name": name, **more}))
    return state


def test_the_owner_moves_to_a_new_language_and_back(tool):
    done = tool.ask("PL")
    assert done["status"] == "switched" and done["left_in_english"] == 0 and i18n.get_language() == "pl"
    assert "Polski" in tool.cards[0] and "language_price" in tool.cards[0] and "language_hermes" in tool.cards[0]
    back = tool.ask("ru")
    assert back["status"] == "switched" and i18n.get_language() == "ru"
    # Russian ships with the plugin: nothing of it may be reported as left in English.
    assert back["left_in_english"] == 0 and "английские" not in back["message"]
    assert "language_ready" in tool.cards[1] and "language_hermes" not in tool.cards[1]
    tool.next_message()
    assert tool.ask("ru")["status"] == "already_installed" and len(tool.cards) == 2


@pytest.mark.parametrize("answer", [False, None])
def test_without_a_yes_nothing_is_translated(tool, answer):
    tool.answer = answer
    assert [tool.ask("de")["status"] for _ in range(2)] == ["refused", "refused"]
    assert len(tool.cards) == 1 and not tool.model.asked and i18n.get_language() == "ru"


def test_a_failed_translation_keeps_the_language(tool):
    tool.model = Model(broken=10**6)
    assert tool.ask("de")["status"] == "failed" and i18n.get_language() == "ru"


def test_only_a_language_code_is_a_language(tool):
    assert {tool.ask(name)["status"] for name in ("../ru", "Немецкий", "de; rm", "")} == {"invalid"}
    assert tool.ask("de", operation="remove")["status"] == "invalid" and not tool.cards


def test_a_language_chosen_at_setup_is_translated_once_in_the_background(tool, monkeypatch):
    monkeypatch.setattr(language, "_started", False)
    language.switch("de")
    offered = []
    for _ in range(2):
        language.catch_up(lambda lang, words, *, endonym: offered.append((lang, len(words))))
    for thread in language.threading.enumerate():
        if thread.name == "aegia-language":
            thread.join(10)
    assert offered == [("de", len(language.originals()))] and not tool.cards


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_shipped_languages_cost_nothing(lang, tool, monkeypatch):
    monkeypatch.setattr(language, "_started", False)
    language.switch(lang)
    language.catch_up(lambda *_a, **_k: pytest.fail("registered"))
    assert not tool.model.asked
