"""Budget diagnostics remain useful without claiming complete spending control."""

from sg_assertions import assert_guarded


import argparse
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from aegia_plugin import cli
from aegia_plugin.core import limits, spend

NOW = datetime(2026, 10, 24, 12, tzinfo=timezone.utc)
UTC = ZoneInfo("UTC")


def config_file(tmp_path, text):
    path = tmp_path / "limits.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def configured(**overrides):
    return limits.Settings(**({"enabled": True, "per_day": Decimal("3"),
                               "per_month": Decimal("100")} | overrides))


def record(ident, at=NOW, *, charged=None, estimated=None, **kwargs):
    spend.record(spend.Attempt(ident, at.timestamp(), "api", charged=charged,
                               estimated=estimated, **kwargs))


def collect(config=None, **kwargs):
    return limits.collect(config=config or configured(), now=NOW, zone=UTC, **kwargs)


def test_missing_configuration_is_disabled_without_creating_files(tmp_path):
    assert limits.settings() == limits.Settings()
    assert not limits.settings_path().exists()
    assert collect(limits.Settings()) == ()
    assert not spend.path().exists()


def test_packaged_sample_does_not_enable_limits():
    sample = Path(limits.__file__).parent / "templates/limits.yaml"
    assert limits.settings(sample) == limits.Settings()


def test_missing_amounts_mean_no_ceiling(tmp_path):
    config = limits.settings(config_file(tmp_path, "limits:\n  enabled: true\n  per_day: null\n"))
    assert config.enabled and config.per_day is None and config.per_month is None
    assert collect(config) == ()
    assert "не заданы" in limits.render(config, ())


def test_unquoted_yaml_decimals_keep_all_digits(tmp_path):
    value = "0." + "1234567" * 5
    config = limits.settings(config_file(tmp_path, f"limits:\n  enabled: true\n  per_day: {value}\n"))
    assert config.per_day == Decimal(value)


@pytest.mark.parametrize("text", [
    "", "[]", "limits: null", "budget: {}", "limits: {}\nother: {}",
    "limits: {enabled: 'false'}", "limits: {enabled: 1}", "limits: {enabled: null}",
    "limits: {enabled: true, enabled: false}", "limits: {}\nlimits: {}",
    "limits: {per_day: 0}", "limits: {per_day: -1}", "limits: {per_day: true}",
    "limits: {per_day: NaN}", "limits: {per_day: .inf}", "limits: {per_day: .nan}",
    "limits: {per_month: 'broken'}", "limits: {per_day: []}",
    "limits: {per_task: 0}", "limits: {per_task: -1}", "limits: {per_task: true}",
    "limits: {per_task: .nan}", "limits: {per_task: []}",
    "limits: {on_limit: ask}", "limits: {on_limit: economy}",
    "limits: {per_week: 10}", "limits: {warn_at: 0.8}",
    "limits: {per_day: 1}\n---\nlimits: {per_day: 2}",
    "limits: {per_day: !!python/object:builtins.object {}}",
])
def test_malformed_settings_are_not_silently_disabled(tmp_path, text):
    with pytest.raises(limits.SettingsError):
        limits.settings(config_file(tmp_path, text))


@pytest.mark.parametrize("overrides", [
    {"enabled": "false"}, {"on_limit": "ask"}, {"per_day": Decimal("NaN")},
    {"per_month": Decimal(0)}, {"per_day": "3"}, {"per_task": Decimal("Infinity")}, {"per_task": 1},
])
def test_programmatic_settings_reject_invalid_limits(overrides):
    with pytest.raises(limits.SettingsError):
        configured(**overrides)


@pytest.mark.parametrize("kind", ["directory", "symlink", "encoding"])
def test_existing_unreadable_settings_are_an_error(tmp_path, kind):
    target = tmp_path / "limits.yaml"
    if kind == "directory":
        target.mkdir()
    elif kind == "symlink":
        target.symlink_to(tmp_path / "absent")
    else:
        target.write_bytes(b"\xff")
    with pytest.raises(limits.SettingsError):
        limits.settings(target)


def test_paid_and_estimated_costs_count_once_and_unknowns_stay_unknown():
    record("receipt", charged=Decimal("1"), estimated=Decimal("8"))
    record("estimate", estimated=Decimal("1.2"), model="other")
    record("unknown")
    day, month = collect()
    assert day.charged == 1 and day.estimated == Decimal("1.2")
    assert day.observed == month.observed == Decimal("2.2")
    assert day.reached == Decimal("0.70") and month.reached is None
    assert day.calls == 3 and day.unpriced == 1
    text = limits.render(configured(), (day, month))
    assert "70 %" in text and "Сумма неполна" in text
    assert "остаток не подтверждён" in text


def test_only_highest_reached_threshold_is_reported():
    record("over", charged=Decimal("101"))
    windows = collect()
    assert all(window.reached == 1 for window in windows)
    text = limits.render(configured(), windows)
    assert text.count("100 %") == 2
    assert "70 %" not in text and "95 %" not in text


def test_unknown_price_cannot_appear_as_confirmed_available_budget():
    record("unknown")
    windows = collect()
    assert all(window.reached is None and window.unpriced == 1 for window in windows)
    text = limits.render(configured(), windows)
    assert "Сумма неполна" in text and "доступный остаток не подтверждён" in text
    assert "счёт поставщика не сверялись" in text


def test_missing_ledger_reports_absent_coverage_without_creating_it():
    windows = collect()
    assert all(window.calls == 0 for window in windows)
    text = limits.render(configured(), windows)
    assert "доступный остаток не подтверждён" in text
    assert not spend.path().exists()


def test_stop_configuration_never_promises_enforcement():
    record("over", charged=Decimal("10"))
    config = configured(on_limit="stop")
    text = limits.render(config, collect(config))
    assert "Настроена остановка" in text and "вызовы не блокируются" in text


def test_daily_and_monthly_windows_use_call_time_and_local_timezone():
    zone = ZoneInfo("Asia/Vladivostok")
    local_midnight = datetime(2026, 10, 24, tzinfo=zone)
    record("yesterday", local_midnight - timedelta(seconds=1), charged=Decimal("5"))
    record("today", local_midnight, charged=Decimal("2"))
    record("next-day", local_midnight + timedelta(days=1), charged=Decimal("7"))
    record("previous-month", datetime(2026, 10, 1, tzinfo=zone) - timedelta(seconds=1), charged=Decimal("11"))
    record("next-month", datetime(2026, 11, 1, tzinfo=zone), charged=Decimal("13"))
    day, month = limits.collect(config=configured(), now=NOW, zone=zone)
    assert day.charged == 2
    assert month.charged == 14
    assert day.start == local_midnight
    assert month.end == datetime(2026, 11, 1, tzinfo=zone)


@pytest.mark.parametrize("now,expected_hours", [
    (datetime(2026, 3, 29, 12, tzinfo=timezone.utc), 23),
    (datetime(2026, 10, 25, 12, tzinfo=timezone.utc), 25),
])
def test_day_windows_follow_dst(now, expected_hours):
    day, _ = limits.collect(config=configured(), now=now, zone=ZoneInfo("Europe/London"))
    assert (day.end.timestamp() - day.start.timestamp()) / 3600 == expected_hours


@pytest.mark.parametrize("now,end", [
    (datetime(2026, 12, 31, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)),
    (datetime(2028, 2, 29, tzinfo=timezone.utc), datetime(2028, 3, 1, tzinfo=timezone.utc)),
])
def test_month_windows_follow_calendar(now, end):
    _, month = limits.collect(config=configured(), now=now, zone=UTC)
    assert month.end == end


def test_naive_budget_moment_is_rejected():
    with pytest.raises(ValueError):
        limits.collect(config=configured(), now=NOW.replace(tzinfo=None), zone=UTC)


def test_corrupt_journal_does_not_become_zero_spending():
    spend.path().parent.mkdir(parents=True)
    spend.path().write_bytes(b"broken")
    with pytest.raises(sqlite3.Error):
        collect()


def command():
    parser = argparse.ArgumentParser()
    cli.setup(parser)
    return parser.parse_args(["limits", "--timezone", "UTC"])


def test_limits_cli_reads_active_profile_and_writes_nothing(tmp_path, capsys):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    profile = tmp_path / "profile"
    profile.mkdir()
    config_file(profile, "limits: {enabled: true, per_day: 3, on_limit: stop}")
    token = set_hermes_home_override(profile)
    try:
        assert limits.settings_path().parent == profile
        assert cli.run(command()) == 0
        text = capsys.readouterr().out
        assert "потолок $3" in text and "вызовы не блокируются" in text
        assert "остаток не подтверждён" in text
        assert sorted(path.name for path in profile.iterdir()) == ["limits.yaml"]
    finally:
        reset_hermes_home_override(token)


def test_limits_cli_does_not_echo_invalid_private_settings(capsys, caplog):
    config_file(limits.settings_path().parent, "limits: {per_day: 'TEST_ONLY_PRIVATE_MARKER'}")
    assert cli.run(command()) == 1
    text = capsys.readouterr().out
    assert "настройки потолков не прочитаны" in text
    assert "TEST_ONLY_PRIVATE_MARKER" not in text + caplog.text


def test_limits_cli_reports_unreadable_journal(capsys):
    config_file(limits.settings_path().parent, "limits: {enabled: true, per_day: 3}")
    spend.path().parent.mkdir(parents=True)
    spend.path().write_bytes(b"broken")
    assert cli.run(command()) == 1
    assert "состояние бюджета неизвестно" in capsys.readouterr().out


def test_budget_boundary_does_not_depend_on_decimal_context():
    record("one", charged=Decimal("1.019"))
    record("two", charged=Decimal("1.080"))
    with localcontext() as ctx:
        ctx.prec = 2
        day, _ = collect()
        assert day.observed == Decimal("2.099")
        assert day.reached is None  # Below the first $2.10 threshold.


@pytest.mark.parametrize("kind", ["return_block", "raise"])
def test_native_auxiliary_observers_cannot_enforce_budget(plugin, tmp_path, monkeypatch, kind):
    import httpx
    from openai import OpenAI
    from agent.auxiliary_hooks import run_with_aux_hooks
    from hermes_cli import plugins
    from hermes_cli.plugins_manifest import parse_manifest_file

    root = Path(__file__).resolve().parents[1]
    manifest = parse_manifest_file(root / "plugin.yaml", root, "test", "")
    manager = plugins.PluginManager()
    manager._discovered = True
    ctx = plugins.PluginContext(manifest, manager)
    plugin.register(ctx)
    seen = []

    def observer(**kwargs):
        seen.append("observer")
        if kind == "raise":
            raise RuntimeError("probe")
        return {"action": "block", "message": "budget exceeded"}

    ctx.register_hook("pre_auxiliary_call", observer)
    monkeypatch.setattr(plugins, "get_plugin_manager", lambda: manager)
    def network(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"id": "test", "model": "fake-model", "choices": []})

    try:
        with OpenAI(api_key="fixture", base_url="https://provider.invalid/v1",
                    http_client=httpx.Client(transport=httpx.MockTransport(network))) as client:
            kwargs = {"model": "fake-model", "messages": []}
            result = run_with_aux_hooks(lambda: client.chat.completions.create(**kwargs), aux_task="reviewer",
                metadata={"api_request_id": "budget-probe"}, client=client, kwargs=kwargs,
                provider="fake-provider", model="fake-model", api_mode="chat_completions")
        assert result.id == "test"
        assert seen == ["observer", "/v1/chat/completions"]
    finally:
        manager.unload()


def test_budget_settings_are_protected_on_file_and_terminal_paths():
    from aegia_plugin.core import tool_gate

    target = str(limits.settings_path())
    for name, args in (("write_file", {"path": target, "content": "limits: {}"}),
                       ("terminal", {"command": f"echo x > {target}"})):
        result = tool_gate.pre_tool_call(tool_name=name, args=args)
        assert_guarded(result)
        assert "П7" in result["message"]


def test_per_task_setting_is_exact_and_reports_no_automatic_native_gate(tmp_path):
    value = "0.123456\u0037891234\u0035678912\u0033456789"
    config = limits.settings(config_file(tmp_path, f"limits: {{enabled: true, per_task: {value}, on_limit: stop}}"))
    assert config.per_task == Decimal(value)
    text = limits.render(config, ())
    assert value in text and "--task" in text and "вызовы не блокируются" in text
    assert collect(config) == ()


def task_command(ident):
    parser = argparse.ArgumentParser()
    cli.setup(parser)
    return parser.parse_args(["limits", "--timezone", "UTC", "--task", ident])


def test_task_cli_reads_shared_member_balance_without_writing(capsys):
    from aegia_plugin.core import task_budget

    config_file(limits.settings_path().parent, "limits: {enabled: true, per_task: '0.10', on_limit: stop}")
    ledger = task_budget.Ledger()
    ledger.start("root")
    ledger.attach("root", "child")
    ledger.reserve("child", "attempt", Decimal("0.08"))
    ledger.settle("child", "attempt", Decimal("0.02"))
    before = ledger.path.read_bytes()
    assert cli.run(task_command("child")) == 0
    text = capsys.readouterr().out
    assert "Остаток по этому журналу: $0.08" in text
    assert "штатные клиенты Hermes" in text
    assert ledger.path.read_bytes() == before


def test_unknown_task_and_price_never_report_available_money(capsys):
    from aegia_plugin.core import task_budget

    assert cli.run(task_command("missing")) == 0
    assert "доступный остаток неизвестен" in capsys.readouterr().out
    assert not task_budget.path().exists()
    ledger = task_budget.Ledger()
    ledger.start("root", Decimal("0.10"))
    ledger.reserve("root", "attempt", Decimal("0.03"))
    ledger.settle("root", "attempt", None)
    assert cli.run(task_command("root")) == 0
    text = capsys.readouterr().out
    assert "Остаток недоступен" in text and "без счёта 1" in text
    assert "Остаток по этому журналу" not in text


def test_invalid_task_identity_and_corrupt_ledger_are_not_echoed_or_treated_as_zero(capsys):
    from aegia_plugin.core import task_budget

    assert cli.run(task_command("PRIVATE_MARKER/../invalid")) == 1
    assert "PRIVATE_MARKER" not in capsys.readouterr().out
    task_budget.path().parent.mkdir(parents=True)
    task_budget.path().write_bytes(b"broken")
    assert cli.run(task_command("root")) == 1
    assert "состояние бюджета неизвестно" in capsys.readouterr().out
