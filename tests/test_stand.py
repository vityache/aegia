"""The real adapter must round-trip a free command on the isolated stand."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import httpx
import openai
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("aegia_stand", ROOT / "scripts/stand/stand.py")
stand = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stand)


def test_stand_environment_does_not_inherit_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "private-test-marker")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "private-test-marker")
    monkeypatch.setenv("HERMES_PROFILE", "private-profile")
    env = stand.prepare(tmp_path, 8787)
    assert "private-test-marker" not in repr(env)
    assert "OPENROUTER_API_KEY" not in env
    assert "HERMES_PROFILE" not in env
    assert env["HERMES_HOME"] == str(tmp_path)
    for port in (8765, 8766):
        with pytest.raises(ValueError):
            stand.run(tmp_path / str(port), port)


def test_real_gateway_replies_through_fake_telegram(tmp_path):
    result = stand.run(tmp_path / "run", timeout=60)
    assert len(result["replies"]) == 1
    assert "Предложение маршрута" in result["replies"][0]
    assert result["reaped"]
    assert result["temporary_home_removed"]
    transcript = (tmp_path / "run/telegram/transcript.jsonl").read_text()
    assert "private-test-marker" not in transcript


def test_pilot_first_request_spend_and_restart(tmp_path):
    result = stand.run(tmp_path / "pilot", pilot=True, messages=[
        "Напиши одно короткое предложение о погоде.",
        "Проверь, что ответит модель при пустом балансе.",
        "/spend день",
        "/spend месяц",
    ])
    model, balance, day, month = result["replies"]
    assert "Проверка стенда завершена" in model
    assert "Поставщик отклонил запрос" in balance
    assert "Расходы Эгиды" in day and "не оценено 1" in day
    assert "Расходы Эгиды" in month and "не оценено 1" in month
    assert day.splitlines()[1:] == month.splitlines()[1:]
    pilot = result["pilot"]
    assert "Расходы Эгиды" in pilot["day"] and "не оценено 1" in pilot["day"]
    assert "Расходы Эгиды" in pilot["month"] and "не оценено 1" in pilot["month"]
    assert "$2.25" in pilot["day"] and "$0.00002" in pilot["day"]
    assert "title_generation" in pilot["day"]
    assert sum("дневного лимита" in text for text in pilot["notices"]) == 1
    assert sum("Эгида снова на связи" in text for text in pilot["notices"]) == 1
    assert sum("Эгида на связи" in text and "Шлюз успешно перезапущен" in text
               for text in pilot["notices"]) == 1
    assert result["reaped"] and result["temporary_home_removed"]


def test_stock_gateway_uses_local_budget_adapter(tmp_path):
    output = tmp_path / "stock-budget"
    result = stand.run(output, pilot=True, budget_adapter=True, messages=[
        "Напиши одно короткое предложение о погоде.",
        "Объясни, чего не хватает для второго ответа.",
    ])
    assert "Проверка стенда завершена" in result["replies"][0]
    for denied in (result["replies"][1], result["pilot"]["after_restart"]):
        assert stand.BUDGET_DENIAL in denied and "0\\.73" in denied
    events = [json.loads(line) for line in (output / "telegram/transcript.jsonl").read_text().splitlines()]
    calls = [e for e in events if e["dir"] == "model"]
    assert sorted(e["stream"] for e in calls) == [False, True]
    assert {e["model"] for e in calls} == {stand.BUDGET_MODEL}
    assert sum("снова на связи" in text for text in result["pilot"]["notices"]) == 1
    attempts = json.loads((output / "budget-attempts.json").read_text())
    assert sorted(attempts) == [["auxiliary", "0.25", "0.02", "actual"], ["main", "2.50", "2.25", "actual"]]
    assert len(set(result["pids"])) == 5
    assert result["reaped"] and result["temporary_home_removed"]


def test_stock_gateway_uses_priced_policy(tmp_path):
    output = tmp_path / "priced"
    result = stand.run(output, pilot=True, budget_adapter=True, priced=True, messages=[
        "Напиши одно короткое предложение о погоде.",
        "Объясни, чего не хватает для второго ответа.",
        "/spend день",
    ])
    assert "Проверка стенда завершена" in result["replies"][0]
    assert stand.BUDGET_DENIAL in result["replies"][1]
    assert stand.BUDGET_DENIAL in result["pilot"]["after_restart"]
    assert "$0.011" in result["pilot"]["day"]
    assert "title_generation | 1 | $0.001" in result["pilot"]["day"]
    assert "Итого | | 2 | $0.011" in result["pilot"]["day"]
    telegram_spend = result["replies"][2].replace("\\", "")
    assert "title_generation" in telegram_spend and "$0.011" in telegram_spend
    events = [json.loads(line) for line in (output / "telegram/transcript.jsonl").read_text().splitlines()]
    assert sorted(e["stream"] for e in events if e["dir"] == "model") == [False, True]
    attempts = json.loads((output / "budget-attempts.json").read_text())
    assert sorted((role, actual, status) for role, _, actual, status in attempts) == [
        ("fixture", "2.985", "actual"), ("main", "0.01", "actual"), ("title_generation", "0.001", "actual"),
    ]
    assert sum("снова на связи" in text for text in result["pilot"]["notices"]) == 1


def test_owner_switches_the_paid_model_in_chat(tmp_path):
    def configure(home, _env):
        path = home / "config.yaml"
        config = json.loads(path.read_text())
        config["plugins"]["entries"] = {"aegia": {"settings": {"pilot": {"owners": [stand.OWNER],
                                                                         "calendar_transport": True}}}}
        path.write_text(json.dumps(config))

    def exercise(home, gateway):
        def say(text, expected):
            since = stand.call(stand.PORT, "/ctl/state")["seq"]
            stand.call(stand.PORT, "/ctl/message", {"text": text})
            reply = stand.wait_reply(stand.PORT, since, 60, gateway, expected)
            stand.wait_idle(home, 60, gateway)
            events = stand.call(stand.PORT, f"/ctl/events?since={since}")
            return reply, {event["model"] for event in events if event["dir"] == "model" and event["stream"]}

        assert say("Напиши одно предложение о погоде.", "Проверка стенда завершена")[1] == {stand.PRICED_MODEL}
        say("/model openai/gpt-6.3-astra", "gpt-6.3-astra")
        assert say("Напиши ещё одно предложение.", "Проверка стенда завершена")[1] == {"openai/gpt-6.3-astra"}
        # Too little is left for a turn of this model, and it is said before anything is sent.
        (home / "limits.yaml").write_text('limits: {enabled: true, timezone: UTC, per_day: "0.03", on_limit: stop}\n')
        refused, sent = say("А теперь?", stand.BUDGET_DENIAL)
        assert "HTTP" not in refused and not sent
        # The owner's own price limit closes the dearer model at once, with its price in the reply.
        (home / "limits.yaml").write_text('limits: {enabled: true, timezone: UTC, per_day: "3", on_limit: stop, '
                                          'max_price: {prompt: "3", completion: "15"}}\n')
        refused, sent = say("И ещё одно.", "max")
        assert "$8" in refused and "$40" in refused and "HTTP" not in refused and not sent

    result = stand.run(tmp_path / "models", pilot=True, budget_adapter=True, priced=True, messages=[],
                       configure=configure, exercise=exercise, budget_restart_reply="max")
    assert "openai/gpt-6.3-astra" in result["pilot"]["day"] and stand.PRICED_MODEL in result["pilot"]["day"]


@pytest.mark.parametrize("interruption", ["parallel_crash", "sdk_retry"])
def test_local_budget_adapter_blocks_before_the_provider(tmp_path, interruption):
    port = stand.PORT
    home = tmp_path / "home"
    env = stand.prepare(home, port, pilot=True)
    env["AEGIA_BUDGET_ADAPTER_KEY"] = env.pop("OPENROUTER_API_KEY")
    env["AEGIA_STAND_BUDGET_ADAPTER"] = "1"
    (home / "limits.yaml").write_text('limits: {enabled: true, timezone: UTC, per_day: "3", on_limit: stop}\n')
    database = home / "plugin-data/aegia/task-budgets.sqlite3"

    def requests():
        return [e for e in stand.call(port, "/ctl/events?since=0") if e["dir"] == "model"]

    def wait_for_provider():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                stand.call(port, "/ctl/state")
                return
            except OSError:
                time.sleep(0.05)
        pytest.fail("Fake API did not start")

    def invoke(adapter_port, prompt, *, model=stand.BUDGET_MODEL, retries=0):
        with openai.OpenAI(api_key=env["AEGIA_BUDGET_ADAPTER_KEY"],
                           base_url=f"http://127.0.0.1:{adapter_port}/llm/v1",
                           http_client=httpx.Client(trust_env=False), max_retries=retries, timeout=15) as sdk:
            with sdk.chat.completions.create(model=model, messages=[{"role": "user", "content": prompt}],
                                             stream=True) as response:
                return list(response)

    with (tmp_path / "adapter.log").open("w") as log:
        provider = subprocess.Popen([
            sys.executable, str(stand.HERE / "fake_bot_api.py"), "--port", str(port),
            "--run-dir", str(tmp_path / "telegram"), "--user-id", str(stand.OWNER),
        ], cwd=home, env=env, stdout=log, stderr=subprocess.STDOUT)
        adapter = None
        try:
            wait_for_provider()
            adapter, adapter_port = stand.start_budget_adapter(home, port, env, log, 10)
            with pytest.raises(openai.BadRequestError, match="верхняя граница"):
                invoke(adapter_port, "unknown quote", model="unpriced-model")
            assert requests() == []
            if interruption == "parallel_crash":
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(invoke, adapter_port, "stand-hold-response")
                    deadline = time.monotonic() + 10
                    while not requests() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    assert len(requests()) == 1
                    with pytest.raises(openai.BadRequestError, match="Остатка дневного бюджета недостаточно"):
                        invoke(adapter_port, "overlapping request")
                    adapter.kill()
                    adapter.wait(timeout=5)
                    with pytest.raises(openai.APIConnectionError):
                        pending.result(timeout=5)
                stored_status = "reserved"
            else:
                with pytest.raises(openai.BadRequestError, match="неопределённые списания"):
                    invoke(adapter_port, "stand-unknown-charge", retries=2)
                stand.stop(adapter)
                stored_status = "unknown"
            with sqlite3.connect(database) as db:
                assert db.execute("SELECT reserved, actual, status FROM attempts").fetchall() == [
                    ("2.50", None, stored_status),
                ]
            first_pid = adapter.pid
            adapter, new_port = stand.start_budget_adapter(home, port, env, log, 10, listen_port=adapter_port)
            assert adapter.pid != first_pid
            with pytest.raises(openai.BadRequestError, match="Запрос не отправлен"):
                invoke(new_port, "after restart")
            assert len(requests()) == 1
        finally:
            if adapter:
                stand.stop(adapter)
            stand.stop(provider)


@pytest.mark.skipif(not os.environ.get("AEGIA_HERMES_REVIEW_CHECKOUT"),
                    reason="Provider-attempt policy is available in the isolated review checkout")
def test_pilot_profile_budget_before_real_gateway_transport(tmp_path):
    checkout = Path(os.environ["AEGIA_HERMES_REVIEW_CHECKOUT"])
    if not (checkout / "agent/provider_attempts.py").exists():
        pytest.skip("This review checkout does not contain the provider-attempt policy")
    output = tmp_path / "budget"
    result = stand.run(output, pilot=True, budget=True, messages=[
        "Напиши одно короткое предложение о погоде.",
        "Объясни, чего не хватает для второго ответа.",
    ])
    assert "Проверка стенда завершена" in result["replies"][0]
    assert stand.BUDGET_DENIAL in result["replies"][1]
    assert stand.BUDGET_DENIAL in result["pilot"]["after_restart"]
    events = [json.loads(line) for line in (output / "telegram/transcript.jsonl").read_text().splitlines()]
    model_events = [e for e in events if e["dir"] == "model"]
    assert sorted(e["stream"] for e in model_events) == [False, True]
    assert {e["model"] for e in model_events} == {stand.BUDGET_MODEL}
    attempts = json.loads((output / "budget-attempts.json").read_text())
    assert ["main", "2.50", "2.25", "actual"] in attempts
    assert ["title_generation", "0.25", "0.02", "actual"] in attempts
    assert result["reaped"] and result["temporary_home_removed"]
