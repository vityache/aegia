"""Heavy tasks go to the owner's strong model; the ceiling holds, a refusal does not break the answer."""

from decimal import Decimal
import importlib.util
import json
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
import pytest
import yaml

from aegia_plugin.core import about, budget_adapter, limits, openrouter_route, provider_gate, self_check, strong, task_budget
from aegia_plugin.core.billing import Amounts
from test_openrouter_route import endpoint
from test_words import speak  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("aegia_stand", ROOT / "scripts/stand/stand.py")
stand = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stand)

ORDINARY, STRONG = stand.PRICED_MODEL, "openai/gpt-6.3-astra"
ASKED = {"ru": "Сравни два договора и скажи, какой подписать.", "en": "Compare the two contracts and tell me which to sign.",
         "es": "Compara los dos contratos y dime cuál firmar."}


def hand_over(text):
    return {"name": "delegate_task", "args": {"tasks": [{"goal": text, "context": "language of the request"}]}}


def test_the_gateway_hands_a_heavy_task_to_the_strong_model(tmp_path):
    def configure(home, env):
        path = home / "config.yaml"
        config = json.loads(path.read_text())
        config["platform_toolsets"]["telegram"] = ["terminal", "file", "delegation"]
        config["delegation"] = {"backend": "aegia", "gateway_mode": "inline", "max_concurrent_children": 3,
                                "fallback_providers": [], "backends": {"aegia": {"model": STRONG, "share": "0.5"}}}
        path.write_text(json.dumps(config))
        env["AEGIA_STAND_EXECUTOR_TOOLS"] = "1"

    def exercise(home, gateway):
        def say(text, expected, *choices):
            since = stand.call(stand.PORT, "/ctl/state")["seq"]
            stand.call(stand.PORT, "/ctl/model-choices", list(choices))
            stand.call(stand.PORT, "/ctl/message", {"text": text})
            reply = stand.wait_reply(stand.PORT, since, 25, gateway, expected)
            stand.wait_idle(home, 25, gateway)
            events = stand.call(stand.PORT, f"/ctl/events?since={since}")
            return reply.replace("\\", ""), [e for e in events if e["dir"] == "model_evidence"]

        for name, text in ASKED.items():
            answer = f"Sign the second one {name}"
            reply, asked = say(text, answer, hand_over(text), {"text": answer}, {"text": answer})
            assert [e["model"] for e in asked] == [ORDINARY, STRONG, ORDINARY]
            assert f"↳ Сильная модель: {STRONG}, $0.01." in reply
            assert text in str(asked[1]["messages"]) and "delegate_task" not in asked[1]["tools"]

        # A dangerous step stays closed to the strong model: nobody sees its card.
        kept = home / "kept"
        kept.mkdir()
        say("Наведи порядок.", "Не удалила", hand_over("tidy up"), {"name": "terminal", "args": {"command": f"rm -r {kept}"}},
            {"text": "Не удалила"}, {"text": "Не удалила"})
        assert kept.is_dir()

        # The strong model refuses: the ordinary one does the task, and the owner is told.
        done = {"text": "Готово"}
        reply, asked = say("Еще раз.", "Готово", hand_over("again"), {"status": 400}, done, done)
        assert [e["model"] for e in asked] == [ORDINARY, STRONG, ORDINARY, ORDINARY]
        assert f"↳ Сильная модель {STRONG} не ответила, задачу сделала обычная: {ORDINARY}." in reply

        # Its share of the ceiling is spent: nothing is sent to it, the rest of the money still works.
        path = home / "config.yaml"
        config = yaml.safe_load(path.read_text())
        config["delegation"]["backends"]["aegia"]["share"] = "0.01"
        path.write_text(json.dumps(config))
        reply, asked = say("И еще раз.", "Готово", hand_over("once more"), done, done)
        assert [e["model"] for e in asked] == [ORDINARY, ORDINARY, ORDINARY]
        assert "не ответила" in reply and "Доля сильной модели" in reply

    result = stand.run(tmp_path / "strong", pilot=True, budget_adapter=True, priced=True, messages=[],
                       configure=configure, exercise=exercise, budget_restart_reply="Проверка стенда завершена")
    assert STRONG in result["pilot"]["day"] and "сильная модель" in result["pilot"]["day"]


DELEGATION = {"backend": "aegia", "backends": {"aegia": {"model": STRONG, "share": 0.5}}}
CONFIG = {"model": {"provider": "openrouter", "default": ORDINARY, "base_url": "http://127.0.0.1:5/llm/v1"}, "delegation": DELEGATION}


def chosen(**own):
    return {**CONFIG, "delegation": {**DELEGATION, "backends": {"aegia": {"model": STRONG, **own}}}}


def test_the_owners_choice_is_read_strictly():
    assert strong.settings(CONFIG) == strong.Strong(STRONG, Decimal("0.5")) == strong.settings(chosen())
    assert strong.settings({}) is None and strong.settings({"delegation": {"backends": DELEGATION["backends"]}}) is None
    for broken in ({"share": 0}, {"share": 1.5}, {"share": "all"}, {"share": True}, {"share": None}, {"model": "x"}, {"model": 5}):
        with pytest.raises(strong.StrongError):
            strong.settings(chosen(**broken))


def test_choosing_and_forgetting_leave_everything_else_alone():
    before = {"model": CONFIG["model"], "delegation": {"fallback_providers": []},
              "platform_toolsets": {"telegram": ["web", "aegia_pilot"], "cron": ["web"]}}
    kept = json.dumps(before)
    after = strong.choose(before, STRONG, Decimal("0.25"))
    assert strong.settings(after) == strong.Strong(STRONG, Decimal("0.25"))
    assert after["platform_toolsets"] == {"telegram": ["web", "aegia_pilot", "delegation"], "cron": ["web"]}
    assert strong.choose(after, STRONG, Decimal("0.25")) == after
    assert strong.forget(after) == before == strong.forget(before) and json.dumps(before) == kept
    with pytest.raises(strong.StrongError):
        strong.choose(before, STRONG, Decimal(2))


def test_the_route_keeps_the_ordinary_model_in_reserve():
    route = strong.route(CONFIG)
    assert route["model"] == STRONG and route["base_url"] == "http://127.0.0.1:5/llm/task/strong/v1"
    assert route["fallback_providers"] == [{"provider": "openrouter", "model": ORDINARY, "base_url": "http://127.0.0.1:5/llm/v1"}]
    assert strong.route(CONFIG, "ordinary") == {}
    # Without Aegia's own door nothing would hold the ceiling.
    for bare in ({**CONFIG, "model": {"default": ORDINARY}}, {**CONFIG, "delegation": {}}, chosen(share="all")):
        with pytest.raises(ValueError):
            strong.route(bare)


def test_the_tool_description_is_the_same_bytes_every_time():
    seam = strong.provider()
    first, again = [(seam.description(DELEGATION), json.dumps(seam.task_parameters(DELEGATION))) for _ in range(2)]
    assert first == again and STRONG in first[0]
    assert seam.description({}) == "" and seam.task_parameters({}) == {}


def configured(ceiling="1", share="0.5"):
    limits.settings_path().write_text(f"limits: {{enabled: true, per_day: '{ceiling}', timezone: UTC, on_limit: stop}}")
    (limits.settings_path().parent / "config.yaml").write_text(yaml.safe_dump(chosen(share=share)))
    return task_budget.Ledger()


def reserve(ledger, ident, amount, role):
    return provider_gate.reserve_profile_attempt(ledger, limits.settings(), ident, Decimal(amount), role=role)


def test_the_strong_model_gets_its_share_and_the_ceiling_covers_both():
    ledger = configured()
    member = reserve(ledger, "one", "0.4", "strong")
    with pytest.raises(task_budget.BudgetDenied, match="strong_share"):
        reserve(ledger, "two", "0.11", "strong")
    ledger.settle(member, "one", Decimal("0.05"))  # the hold is replaced by the real sum
    reserve(ledger, "three", "0.45", "strong")
    reserve(ledger, "four", "0.4", "main")  # the rest belongs to the ordinary model
    with pytest.raises(task_budget.BudgetDenied, match="calendar_day_limit"):
        reserve(ledger, "five", "0.2", "main")


def test_what_the_ordinary_model_spent_leaves_less_for_the_strong_one():
    ledger = configured()
    reserve(ledger, "one", "0.9", "main")
    with pytest.raises(task_budget.BudgetDenied, match="calendar_day_limit"):
        reserve(ledger, "two", "0.2", "strong")


@pytest.mark.parametrize("config", [{}, chosen(share="all")])
def test_an_unclear_choice_closes_the_strong_model_only(config):
    ledger = configured()
    (limits.settings_path().parent / "config.yaml").write_text(yaml.safe_dump(config))
    with pytest.raises((task_budget.BudgetError, limits.SettingsError)):
        reserve(ledger, "one", "0.01", "strong")
    reserve(ledger, "two", "0.01", "main")


@pytest.mark.anyio
async def test_the_catalog_sells_the_chosen_model_past_the_list_and_only_it():
    rows = [endpoint(model=ORDINARY), endpoint(model=STRONG, prompt="0.000008"), endpoint(model="vendor/other")]

    async def fetch(path):
        return rows if path == "/endpoints/zdr" else [{"id": row["model_id"], "context_length": 1_000_000} for row in rows]

    configured()
    terms = limits.Settings(models=(ORDINARY,), max_price=(Decimal(3), Decimal(15)))
    prices = openrouter_route.Catalog(fetch, lambda: terms)
    await prices.refresh()
    assert (await prices.strong(STRONG)).price[0] == 8
    for ask in (prices.route(STRONG), prices.strong("vendor/other"), prices.strong(ORDINARY)):
        with pytest.raises(openrouter_route.Refused):
            await ask


# --- the line under the answer -------------------------------------------------

DOOR, PLAIN = "http://127.0.0.1:5/llm/task/strong/v1", "http://127.0.0.1:5/llm/v1"


def worked(monkeypatch, *events, turn="t"):
    monkeypatch.setattr(strong.spend_prices, "receipt", lambda event, _usage: event.get("paid"))
    work = strong.Work()
    work.started(child_subagent_id="sa-1", child_session_id="child", parent_session_id="s", parent_turn_id="t")
    for name, event in events:
        getattr(work, name)(**{"session_id": "child", "base_url": DOOR, "model": STRONG, **event})
    return work.under(response_text="Ответ.", session_id="s", turn_id=turn)


def paid(amount):
    return {"paid": Amounts(charged=Decimal(amount))}


def test_the_line_tells_what_really_happened(monkeypatch):
    other = {"base_url": PLAIN, "model": ORDINARY}
    assert worked(monkeypatch, ("answered", paid("0.05")), ("answered", paid("0.031"))) == f"Ответ.\n\n↳ Сильная модель: {STRONG}, $0.08."
    assert worked(monkeypatch, ("answered", paid("0.0021"))).endswith("$0.0021.")
    assert worked(monkeypatch, ("answered", {})).endswith(f"↳ Сильная модель: {STRONG}.")
    # The conversation was shortened midway and got a new number: the helper is still known by its own.
    assert worked(monkeypatch, ("answered", {**paid("0.05"), "session_id": "new", "task_id": "sa-1"})).endswith("$0.05.")
    assert worked(monkeypatch, ("answered", paid("0.05")), ("failed", {}), ("answered", other)).endswith(f"$0.05. Закончила обычная: {ORDINARY}.")
    refused = worked(monkeypatch, ("failed", {"error": {"message": "code: strong_share"}}), ("answered", other))
    assert f"не ответила, задачу сделала обычная: {ORDINARY}. Доля" in refused
    assert worked(monkeypatch, ("failed", {})).endswith(f"↳ Сильная модель {STRONG} не ответила.")
    # An ordinary helper, another turn and another conversation leave the answer alone.
    assert worked(monkeypatch, ("answered", other)) is None and worked(monkeypatch, ("answered", paid("1")), turn="later") is None


@pytest.mark.parametrize("language", ["ru", "en"])
def test_a_line_the_model_copied_is_removed(speak, language):
    speak(language)
    assert ("Strong" in strong.tr(strong.DONE, model="m", cost="1")) == (language == "en")
    fake = strong.MARK + strong.tr(strong.DONE, model=STRONG, cost="0.01")
    assert strong.Work().under(response_text=f"Ответ.\n\n{fake}", session_id="s", turn_id="t") == "Ответ."
    for honest in ("Ответ.", "Список:\n↳ пункт", "Сильная модель: мотор на 200 сил.\n"):
        assert strong.Work().under(response_text=honest, session_id="s", turn_id="t") is None


@pytest.mark.anyio
@pytest.mark.parametrize("price,ready", [("0.000008", True), ("NaN", False)])
async def test_the_self_check_sees_the_strong_model(monkeypatch, price, ready):
    rows = [endpoint(model=ORDINARY), endpoint(model=STRONG, prompt=price)]

    async def fetch(path):
        return rows if path == "/endpoints/zdr" else [{"id": row["model_id"], "context_length": 1_000_000} for row in rows]

    configured()
    prices = openrouter_route.Catalog(fetch, limits.settings)
    await prices.refresh()
    app = budget_adapter.build_app("http://127.0.0.1:1", "synthetic", prices.route, main_model=lambda: ORDINARY, strong_route=prices.strong)
    async with TestClient(TestServer(app)) as client:
        body = await (await client.get("/health/paid")).json()
    assert body["ready"] is True and body["strong"] is ready
    monkeypatch.setattr(self_check, "_config", lambda: CONFIG)
    monkeypatch.setattr(self_check, "_json", lambda *_: (200, body))
    assert [(look.kind, look.trouble) for look in self_check._model(False)] == [("model", ""), ("strong", "" if ready else "strong")]


def test_she_knows_about_her_strong_model():
    configured(share="0.25")
    note = about.session_note({"platform": "telegram"})
    assert STRONG in note and "25 %" in note and len(note) <= about.MAX_CHARS
    (limits.settings_path().parent / "config.yaml").write_text("{}")
    assert "Сильную модель" not in about.session_note({"platform": "telegram"})
