"""Accounting stays honest across missing prices, retries, midnight and profiles."""

import argparse
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from aegia_plugin import cli
from aegia_plugin.core import spend


START = datetime(2026, 10, 24, tzinfo=timezone.utc)
END = START + timedelta(days=1)


def event(**overrides):
    return dict(api_request_id="request-1", started_at=START.timestamp(),
                ended_at=START.timestamp() + 1, session_id="session-1", model="fake-model",
                provider="fake-provider", usage={"prompt_tokens": 100, "output_tokens": 10}, **overrides)


def test_observed_call_without_invoice_is_counted_as_unknown():
    spend.post_api_request(**event())
    lines = spend.collect(START, END)
    assert len(lines) == 1
    assert lines[0].calls == lines[0].unpriced == 1
    text = spend.render(lines)
    assert "неизвестна" in text and "неполна" in text
    assert "$0" not in text


def test_duplicate_delivery_is_not_duplicate_spending():
    for _ in range(3):
        spend.post_api_request(**event())
    assert spend.collect(START, END)[0].calls == 1


def test_auxiliary_retries_and_failures_are_separate_attempts():
    spend.post_auxiliary_call(**event(aux_task="reviewer", retry_count=0, error_type="TimeoutError"))
    spend.post_auxiliary_call(**event(aux_task="reviewer", retry_count=1))
    lines = spend.collect(START, END)
    assert lines[0].task == "reviewer"
    assert lines[0].calls == lines[0].unpriced == 2
    assert lines[0].failed == 1


def test_stream_handed_back_without_usage_remains_unpriced():
    data = event(streaming=True)
    data["usage"] = None
    spend.post_auxiliary_call(**data)
    assert spend.collect(START, END)[0].unpriced == 1


def test_receipt_wins_without_double_counting_its_estimate():
    spend.record(spend.Attempt("one", START.timestamp(), "api",
                               charged=Decimal("1.23456789e-2"), estimated=Decimal("0.02")))
    spend.record(spend.Attempt("two", START.timestamp(), "api", estimated=Decimal("0.03")))
    line = spend.collect(START, END)[0]
    assert line.charged == Decimal("1.23456789e-2")
    assert line.estimated == Decimal("0.03")
    assert line.unpriced == 0


def test_sessions_crossing_midnight_are_split_by_call_time():
    zone = ZoneInfo("Asia/Vladivostok")
    midnight = datetime(2026, 10, 24, tzinfo=zone)
    spend.record(spend.Attempt("before", midnight.timestamp() - 1, "api", session="same", charged=Decimal("1")))
    spend.record(spend.Attempt("after", midnight.timestamp(), "api", session="same", charged=Decimal("3")))
    assert spend.collect(midnight - timedelta(days=1), midnight)[0].charged == 1
    assert spend.collect(midnight, midnight + timedelta(days=1))[0].charged == 3


def test_missing_ledger_read_creates_nothing(tmp_path):
    target = tmp_path / "not-created" / "spend.sqlite3"
    assert spend.collect(START, END, target) == ()
    assert not target.parent.exists()


def test_raw_hook_payload_does_not_enter_the_ledger_or_logs(caplog):
    marker = "TEST_ONLY_PRIVATE_MARKER"
    spend.post_api_request(**event(request={"api_key": marker}, response={"content": marker},
                                   assistant_message=marker, base_url=f"https://example.test/?key={marker}"))
    assert marker.encode() not in spend.path().read_bytes()
    assert marker not in caplog.text


def test_accounting_failure_does_not_break_a_turn(monkeypatch, caplog):
    def broken(*a, **kw):
        raise OSError("TEST_ONLY_PRIVATE_MARKER")

    monkeypatch.setattr(spend, "record", broken)
    with caplog.at_level("WARNING", logger="aegia"):
        assert spend.post_api_request(**event()) is None
    assert "continuing without it" in caplog.text
    assert "OSError" in caplog.text
    assert "TEST_ONLY_PRIVATE_MARKER" not in caplog.text


def test_invalid_event_time_is_not_filed_under_now(caplog):
    data = event()
    data["ended_at"] = float("nan")
    with caplog.at_level("DEBUG", logger="aegia"):
        spend.post_api_request(**data)
    assert not spend.path().exists()
    assert "continuing without it" in caplog.text


def test_concurrent_writers_deduplicate_atomically(tmp_path):
    target = tmp_path / "parallel.sqlite3"

    def write(i):
        spend.record(spend.Attempt(str(i % 10), START.timestamp(), "api"), target)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(40)))
    assert spend.collect(START, END, target)[0].calls == 10


def test_corrupt_amount_in_existing_ledger_is_an_error():
    spend.record(spend.Attempt("one", START.timestamp(), "api"))
    with sqlite3.connect(spend.path()) as db:
        db.execute("UPDATE attempts SET charged='NaN'")
    with pytest.raises(ValueError):
        spend.collect(START, END)


def test_spend_command_parses_and_reports_unpriced_calls(plugin, capsys):
    spend.post_api_request(**event())
    parser = argparse.ArgumentParser()
    cli.setup(parser)
    args = parser.parse_args(["spend", "--day", "2026-10-24", "--timezone", "UTC"])
    assert cli.run(args) == 0
    assert "не оценено 1" in capsys.readouterr().out


def test_spend_command_reports_corrupt_journal_instead_of_zero(capsys):
    spend.path().parent.mkdir(parents=True)
    spend.path().write_text("broken", encoding="utf-8")
    parser = argparse.ArgumentParser()
    cli.setup(parser)
    args = parser.parse_args(["spend", "--day", "2026-10-24", "--timezone", "UTC"])
    assert cli.run(args) == 1
    assert "сумма неизвестна" in capsys.readouterr().out


def test_profile_scope_controls_the_ledger(tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    token = set_hermes_home_override(tmp_path)
    try:
        spend.post_api_request(**event())
        assert spend.path().is_relative_to(tmp_path)
        assert spend.collect(START, END)[0].calls == 1
    finally:
        reset_hermes_home_override(token)


@pytest.fixture
def registered(plugin, monkeypatch):
    from hermes_cli import plugins
    from hermes_cli.plugins_manifest import parse_manifest_file

    root = Path(__file__).resolve().parents[1]
    manifest = parse_manifest_file(root / "plugin.yaml", root, "test", "")
    manager = plugins.PluginManager()
    manager._discovered = True
    plugin.register(plugins.PluginContext(manifest, manager))
    monkeypatch.setattr(plugins, "get_plugin_manager", lambda: manager)
    yield plugins, manager
    manager.unload()


def test_real_hermes_auxiliary_funnel_records_usage_but_cannot_price_it(registered):
    from agent.auxiliary_hooks import run_with_aux_hooks

    response = SimpleNamespace(model="fake-model", usage=SimpleNamespace(
        prompt_tokens=100, completion_tokens=10, total_tokens=110, cost=0.01,
    ), choices=[SimpleNamespace(message=SimpleNamespace(content="TEST_ONLY_PRIVATE_MARKER"), finish_reason="stop")])
    result = run_with_aux_hooks(lambda: response, aux_task="reviewer",
        metadata={"api_request_id": "aux-probe", "retry_count": 0}, client=SimpleNamespace(base_url=""),
        kwargs={"messages": []}, provider="fake-provider", model="fake-model", api_mode="chat_completions")
    assert result is response
    now = datetime.now(timezone.utc)
    line = spend.collect(now - timedelta(minutes=1), now + timedelta(minutes=1))[0]
    assert line.task == "reviewer" and line.calls == line.unpriced == 1


def test_removing_observer_stops_accounting(registered):
    plugins, manager = registered
    plugins.invoke_hook("post_api_request", **event())
    manager._hooks["post_api_request"].clear()
    data = event()
    data["api_request_id"] = "not-observed"
    plugins.invoke_hook("post_api_request", **data)
    assert spend.collect(START, END)[0].calls == 1


def test_native_main_model_payload_records_the_call_without_content(registered):
    from agent.api_request_hooks import ApiRequestHooksMixin
    from agent.turn_response_intake import _fire_post_api_request_hook

    class Agent(ApiRequestHooksMixin):
        session_id = "main-session"
        platform = "cli"
        model = "fake-model"
        provider = "fake-provider"
        base_url = ""
        api_mode = "chat_completions"

    assistant = SimpleNamespace(role="assistant", content="TEST_ONLY_PRIVATE_MARKER", tool_calls=[])
    response = SimpleNamespace(model="fake-model", usage=SimpleNamespace(
        prompt_tokens=100, completion_tokens=10, total_tokens=110, cost=0.01,
    ))
    _fire_post_api_request_hook(Agent(), response, assistant, "stop", api_messages=[],
        api_call_count=1, api_duration=1, api_start_time=START.timestamp(),
        api_request_id="main-probe", effective_task_id="task", turn_id="turn")
    line = spend.collect(START, END)[0]
    assert line.calls == line.unpriced == 1
    assert b"TEST_ONLY_PRIVATE_MARKER" not in spend.path().read_bytes()
    with sqlite3.connect(spend.path()) as db:
        assert db.execute("SELECT task_id,turn_id FROM attempts").fetchone() == ("task", "turn")


def test_native_api_error_is_recorded_without_error_text(registered):
    from agent.api_request_hooks import ApiRequestHooksMixin

    class Agent(ApiRequestHooksMixin):
        session_id = "main-session"
        platform = "cli"
        model = "fake-model"
        provider = "fake-provider"
        base_url = ""
        api_mode = "chat_completions"

    Agent()._invoke_api_request_error_hook(task_id="task", turn_id="turn", api_request_id="error-probe",
        api_call_count=1, api_start_time=START.timestamp(), api_kwargs={},
        error_type="TimeoutError", error_message="TEST_ONLY_PRIVATE_MARKER", retry_count=0)
    now = datetime.now(timezone.utc)
    line = spend.collect(START, now + timedelta(seconds=1))[0]
    assert line.calls == line.unpriced == line.failed == 1
    assert b"TEST_ONLY_PRIVATE_MARKER" not in spend.path().read_bytes()


def legacy_ledger(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(target) as db:
        db.execute("""CREATE TABLE attempts (
            ident TEXT PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL,
            session TEXT, task TEXT, model TEXT, provider TEXT, outcome TEXT,
            input_tokens INTEGER, output_tokens INTEGER, charged TEXT, estimated TEXT
        )""")
        db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("old", START.timestamp(), "api", "session", "", "model", "provider", "ok", 1, 1, "0.02", None))


def test_old_ledger_remains_readable_without_upgrading_on_read():
    legacy_ledger(spend.path())
    before = spend.path().read_bytes()
    assert spend.collect(START, END)[0].charged == Decimal("0.02")
    assert spend.path().read_bytes() == before


def test_concurrent_upgrade_preserves_existing_costs_and_new_task_metadata(tmp_path):
    target = tmp_path / "legacy.sqlite3"
    legacy_ledger(target)

    def write(index):
        spend.record(spend.Attempt(f"new-{index}", START.timestamp(), "api", charged=Decimal("0.01"),
                                   task_id="tool-task", turn_id="turn"), target)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(16)))
    assert sum(line.charged for line in spend.collect(START, END, target)) == Decimal("0.18")
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT task_id,turn_id FROM attempts WHERE ident='old'").fetchone() == ("", "")
        assert db.execute("SELECT DISTINCT task_id,turn_id FROM attempts WHERE ident LIKE 'new-%'").fetchall() == [("tool-task", "turn")]


def test_auxiliary_task_identity_is_distinct_from_auxiliary_role():
    spend.post_auxiliary_call(**event(aux_task="reviewer", task_id="root-tool-task", turn_id="turn-1"))
    with sqlite3.connect(spend.path()) as db:
        assert db.execute("SELECT task,task_id,turn_id FROM attempts").fetchone() == ("reviewer", "root-tool-task", "turn-1")


def test_the_sum_of_a_day_can_be_said_aloud(_isolated_home):
    (_isolated_home / "limits.yaml").write_text("limits: {timezone: UTC, enabled: true, per_day: 1, on_limit: stop}\n")
    noon = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    for ident, when, kind, task, amount in (
            ("a", noon, "api", "", "0.0123"), ("b", noon, "auxiliary", "aegia_reviewer", "0.0007"),
            ("c", noon - timedelta(days=1), "api", "", "2"), ("d", noon - timedelta(days=40), "api", "", "9")):
        spend.record(spend.Attempt(ident, when.timestamp(), kind, task=task, charged=Decimal(amount)))
    said = spend.brief(noon)
    assert said["day"]["spent"] == "$0.013" and said["day"]["requests"] == 2 and said["month"]["spent"] == "$2.01"
    assert said["day"]["ceiling"] == "$1" and said["day"]["stops_there"] and "ceiling" not in said["month"]
    assert said["day"]["for_what"] == {"the ordinary model": "$0.0123", "the second reviewer": "$0.0007"}
    assert "requests_without_a_known_price" not in said["day"]
    spend.record(spend.Attempt("e", noon.timestamp(), "api"))
    assert spend.brief(noon)["day"]["requests_without_a_known_price"] == 1
    # A day without one known price is not a free day.
    later = noon + timedelta(days=1)
    spend.record(spend.Attempt("f", later.timestamp(), "api"))
    assert spend.brief(later)["day"]["spent"] == "unknown"


def test_the_model_names_the_sum_only_where_it_is_known(_isolated_home, monkeypatch):
    from aegia_plugin.core import plans, self_tool

    assert self_tool.spent()["status"] == "counted"
    monkeypatch.setattr(plans, "current", lambda: plans.PLANS["chatgpt"])
    assert plans.PLANS["chatgpt"].page in self_tool.spent()["message"]
    monkeypatch.setattr(plans, "current", lambda: None)
    monkeypatch.setattr(plans, "own_balance", lambda: plans.PLANS["deepseek"])
    assert self_tool.spent()["status"] == "elsewhere"
