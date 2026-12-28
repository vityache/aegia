"""One atomic calendar allowance across tasks, processes and midnight."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
import argparse
import sqlite3
import subprocess
import sys

import pytest

from aegia_plugin import cli
from aegia_plugin.core import limits, task_budget as task

D = Decimal
NOW = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        moment = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.moment.astimezone(tz)

    monkeypatch.setattr(task, "datetime", Clock)
    return Clock


def configured(*, day="0.10", month="1", zone="UTC", mode="stop", enabled=True):
    limits.settings_path().write_text(
        f"limits: {{enabled: {str(enabled).lower()}, per_day: {day}, per_month: {month}, "
        f"timezone: '{zone}', on_limit: {mode}}}")
    ledger = task.Ledger()
    for root in ("first", "second"):
        ledger.start(root, D("10"))
    return ledger


@pytest.mark.parametrize("day,month,reason", [("0.05", "1", "day"), ("1", "0.05", "month")])
def test_roots_share_calendar_cap_and_rejection_leaves_no_task_reservation(clock, day, month, reason):
    ledger = configured(day=day, month=month)
    ledger.reserve("first", "one", D("0.04"))
    with pytest.raises(task.BudgetDenied, match="calendar_" + reason + "_limit"):
        ledger.reserve("second", "two", D("0.02"))
    assert ledger.inspect("second").attempts == 0
    assert ledger.periods()[0].held == D("0.04")
    ledger.settle("first", "one", D("0.01"))
    ledger.reserve("second", "two", D("0.02"))
    assert ledger.periods()[0].charged == D("0.01")


def test_monthly_rejection_rolls_back_daily_reserve_and_cancel_returns_both(clock):
    ledger = configured(day="0.2", month="0.1")
    ledger.reserve("first", "one", D("0.09"))
    before = ledger.periods()
    with pytest.raises(task.BudgetDenied, match="calendar_month_limit"):
        ledger.reserve("second", "two", D("0.02"))
    assert ledger.periods() == before
    ledger.cancel_unstarted("first", "one")
    assert all(balance.charged == balance.held == 0 for balance in ledger.periods())
    ledger.reserve("second", "two", D("0.10"))


def test_calendar_denial_never_reaches_provider(clock):
    ledger = configured(day="0.01")
    with pytest.raises(task.BudgetDenied, match="calendar_day_limit"):
        ledger.run_attempt("first", "one", D("0.02"), call=lambda: pytest.fail("network"),
                           invoice=lambda _: D(0))


def test_month_does_not_reset_with_day_but_new_month_resets_known_invoices(clock):
    ledger = configured(day="0.1", month="0.15")
    clock.moment = NOW.replace(day=30)
    ledger.reserve("first", "one", D("0.1"))
    ledger.settle("first", "one", D("0.1"))
    clock.moment += timedelta(days=1)
    day, month = ledger.periods()
    assert day.remaining == D("0.1") and month.remaining == D("0.05")
    with pytest.raises(task.BudgetDenied, match="calendar_month_limit"):
        ledger.reserve("second", "two", D("0.06"))
    clock.moment += timedelta(days=1)
    ledger.reserve("second", "two", D("0.06"))
    assert ledger.periods()[1].remaining == D("0.09")


@pytest.mark.parametrize("status", ["reserved", "unknown"])
def test_outstanding_calls_carry_into_new_month_until_late_invoice(clock, status):
    ledger = configured(day="0.1", month="0.1")
    ledger.reserve("first", "one", D("0.08"))
    if status == "unknown":
        ledger.settle("first", "one", None)
    ledger.close("first")
    clock.moment = datetime(2027, 1, 1, tzinfo=timezone.utc)
    day, month = ledger.periods()
    assert day.held == month.held == D("0.08")
    with pytest.raises(task.BudgetDenied):
        ledger.reserve("second", "two", D("0.03"))
    ledger.settle("first", "one", D("0.07"))
    # Bills belong to admission time; late delivery is not a January expense.
    assert all(balance.remaining == D("0.1") for balance in ledger.periods())
    ledger.reserve("second", "two", D("0.1"))


@pytest.mark.parametrize("invoice", [None, D("0.09")])
def test_unknown_and_overrun_stop_other_roots_until_resolved_or_window_rollover(clock, invoice):
    ledger = configured()
    ledger.reserve("first", "one", D("0.08"))
    ledger.settle("first", "one", invoice)
    assert ledger.periods()[0].remaining is None
    with pytest.raises(task.BudgetDenied, match="calendar_remaining_unknown"):
        ledger.reserve("second", "two", D("0.001"))
    clock.moment += timedelta(days=40)
    if invoice is None:
        assert ledger.periods()[0].remaining is None
        ledger.settle("first", "one", D("0.01"))
    ledger.reserve("second", "two", D("0.01"))


def test_profile_owner_is_kept_when_child_uses_a_different_profile(clock, tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    ledger = configured(day="0.05")
    ledger.attach("first", "child")
    ledger.reserve("first", "one", D("0.04"))
    child = tmp_path / "child"
    child.mkdir()
    (child / "limits.yaml").write_text("limits: {enabled: false}")
    token = set_hermes_home_override(child)
    try:
        with pytest.raises(task.BudgetDenied, match="calendar_day_limit"):
            ledger.reserve("child", "two", D("0.02"))
        assert not (child / "plugin-data").exists()
        assert task.Ledger().periods() == ()
    finally:
        reset_hermes_home_override(token)


def test_timezone_is_pinned_across_process_instances_and_config_changes(clock):
    ledger = configured(zone="Asia/Vladivostok")
    clock.moment = NOW.replace(hour=13, minute=59)
    ledger.reserve("first", "one", D("0.1"))
    ledger.settle("first", "one", D("0.1"))
    clock.moment += timedelta(minutes=1)
    assert ledger.periods()[0].remaining == D("0.1")
    assert ledger.periods()[1].remaining == D("0.9")
    configured(zone="UTC")
    with pytest.raises(task.BudgetDenied, match="calendar_timezone_changed"):
        task.Ledger().reserve("second", "two", D("0.01"))
    with pytest.raises(task.BudgetDenied, match="calendar_timezone_changed"):
        ledger.periods()


@pytest.mark.parametrize("moment,hours", [(datetime(2026, 3, 29, 12, tzinfo=timezone.utc), 23),
                                         (datetime(2026, 10, 25, 12, tzinfo=timezone.utc), 25)])
def test_calendar_day_respects_dst(clock, moment, hours):
    clock.moment = moment
    ledger = configured(zone="Europe/London")
    ledger.reserve("first", "one", D("0.01"))
    day = ledger.periods()[0]
    assert (day.end.timestamp() - day.start.timestamp()) / 3600 == hours


def test_both_occurrences_of_dst_fold_consume_one_day(clock):
    ledger = configured(zone="Europe/London")
    clock.moment = NOW.replace(hour=0, minute=30)
    ledger.reserve("first", "one", D("0.1"))
    ledger.settle("first", "one", D("0.1"))
    clock.moment += timedelta(hours=1)
    with pytest.raises(task.BudgetDenied, match="calendar_day_limit"):
        ledger.reserve("second", "two", D("0.01"))


@pytest.mark.parametrize("moment,end", [(datetime(2026, 12, 31, tzinfo=timezone.utc),
                                       datetime(2027, 1, 1, tzinfo=timezone.utc)),
                                      (datetime(2028, 2, 29, tzinfo=timezone.utc),
                                       datetime(2028, 3, 1, tzinfo=timezone.utc))])
def test_calendar_month_boundaries_follow_year_and_leap_year(clock, moment, end):
    clock.moment = moment
    ledger = configured()
    assert ledger.periods()[1].end == end


def test_clock_rollback_cannot_hide_already_charged_attempts(clock):
    ledger = configured()
    ledger.reserve("first", "one", D("0.1"))
    ledger.settle("first", "one", D("0.1"))
    clock.moment -= timedelta(days=40)
    with pytest.raises(task.BudgetDenied, match="calendar_day_limit"):
        ledger.reserve("second", "two", D("0.01"))


@pytest.mark.parametrize("mode,enabled", [("warn", True), ("stop", False)])
def test_warn_or_disabled_does_not_enable_calendar_gate(clock, mode, enabled):
    ledger = configured(day="0.01", month="0.01", mode=mode, enabled=enabled)
    ledger.reserve("first", "one", D("0.1"))
    assert ledger.periods() == ()
    configured(day="0.01", month="0.01")
    with pytest.raises(task.BudgetDenied):
        ledger.reserve("second", "two", D("0.1"))


def test_money_comparison_is_exact_in_low_precision_context(clock):
    ledger = configured(day="0.123456\u0037891234\u00356789")
    with localcontext() as context:
        context.prec = 2
        ledger.reserve("first", "one", D("0.123456\u0037891234\u00356788"))
        assert ledger.periods()[0].remaining == D("0.000000\u0030000000\u00300001")
        with pytest.raises(task.BudgetDenied, match="calendar_day_limit"):
            ledger.reserve("second", "two", D("0.000000\u0030000000\u00300002"))


def test_missing_or_broken_calendar_ledger_does_not_create_zero_balance(clock):
    ledger = configured()
    ledger.path.unlink()
    assert ledger.periods() is None and not ledger.path.exists()
    ledger.path.write_bytes(b"broken")
    with pytest.raises(sqlite3.Error):
        ledger.periods()


def test_invalid_owner_settings_fail_before_provider_even_with_explicit_task_cap(clock):
    ledger = configured()
    limits.settings_path().write_text("limits: {timezone: 'PRIVATE_INVALID_ZONE'}")
    with pytest.raises(limits.SettingsError):
        ledger.run_attempt("first", "one", D("0.01"), call=lambda: pytest.fail("network"),
                           invoice=lambda _: D(0))
    assert ledger.inspect("first").attempts == 0


def test_timezone_setting_is_read_from_owner_yaml():
    configured(zone="Asia/Vladivostok")
    assert limits.settings().timezone == "Asia/Vladivostok"


def test_multitask_threads_share_one_atomic_cap(clock):
    ledger = configured(day="0.05")

    def reserve(index):
        try:
            ledger.reserve("first" if index % 2 else "second", f"attempt-{index}", D("0.01"))
            return True
        except task.BudgetDenied:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(24))) == 5
    assert sum(ledger.inspect(root).held for root in ("first", "second")) == D("0.05")


def test_three_processes_with_distinct_roots_share_calendar_cap():
    ledger = configured(day="0.05")
    ledger.start("third", D("10"))
    worker = """
import importlib.util, sys
from pathlib import Path
from decimal import Decimal
root = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location('aegia_worker', root / '__init__.py', submodule_search_locations=[str(root)])
package = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = package
spec.loader.exec_module(package)
from aegia_worker.core.task_budget import Ledger, BudgetDenied
ledger = Ledger()
sys.stdin.readline()
for index in range(8):
    try:
        ledger.reserve(sys.argv[2], sys.argv[2] + '-' + str(index), Decimal('0.01'))
    except BudgetDenied:
        pass
"""
    root = Path(__file__).resolve().parents[1]
    processes = [subprocess.Popen([sys.executable, "-c", worker, str(root), member],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for member in ("first", "second", "third")]
    try:
        for process in processes:
            process.stdin.write("start\n")
            process.stdin.flush()
        for process in processes:
            _, error = process.communicate(timeout=30)
            assert process.returncode == 0, error
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    assert sum(ledger.inspect(root).attempts for root in ("first", "second", "third")) == 5
    assert all(balance.held == D("0.05") for balance in ledger.periods())


@pytest.mark.parametrize("status,actual", [("actual", "0.03"), ("reserved", None), ("unknown", None),
                                         ("actual", "0")])
def test_legacy_ledger_is_read_without_migration_and_undated_nonzero_history_blocks(clock, status, actual):
    ledger = configured()
    with sqlite3.connect(ledger.path) as db:
        db.execute("DROP TABLE calendar_policy")
        db.execute("ALTER TABLE attempts DROP COLUMN admitted_at")
        db.execute("INSERT INTO attempts VALUES ('old','first','first','main','0.05',?,?)", (actual, status))
    before = ledger.path.read_bytes()
    periods = ledger.periods()
    assert ledger.path.read_bytes() == before
    if actual == "0":
        ledger.reserve("second", "new", D("0.01"))
    else:
        assert all(balance.untracked and balance.remaining is None for balance in periods)
        with pytest.raises(task.BudgetDenied, match="calendar_remaining_unknown"):
            ledger.reserve("second", "new", D("0.01"))
        assert ledger.path.read_bytes() == before  # Failed migration rolls back too.


def test_missing_corrupt_and_invalid_time_never_appear_as_available(clock):
    ledger = configured()
    with sqlite3.connect(ledger.path) as db:
        db.execute("INSERT INTO attempts VALUES ('bad','first','first','main','0.01','0.01','actual','PRIVATE_TIME')")
    with pytest.raises(task.BudgetError, match="invalid_admission_time"):
        ledger.periods()
    with pytest.raises(task.BudgetError, match="invalid_admission_time"):
        ledger.reserve("second", "two", D("0.01"))


def test_cli_distinguishes_observed_spend_and_calendar_reservations_without_writes(clock, capsys):
    ledger = configured()
    ledger.reserve("first", "one", D("0.04"))
    before = ledger.path.read_bytes()
    parser = argparse.ArgumentParser()
    cli.setup(parser)
    assert cli.run(parser.parse_args(["limits", "--timezone", "Asia/Vladivostok"])) == 0
    output = capsys.readouterr().out
    assert "Календарный остаток по этому журналу: $0.06" in output
    assert "(UTC)" in output and "только явно подключённые попытки" in output
    assert "с журналом наблюдений суммы не складываются" in output
    assert ledger.path.read_bytes() == before


@pytest.mark.parametrize("zone", [None, 1, True, "", "PRIVATE_INVALID_ZONE"])
def test_timezone_settings_reject_invalid_values_without_echo(zone):
    with pytest.raises(limits.SettingsError) as caught:
        limits.Settings(timezone=zone)
    assert "PRIVATE" not in str(caught.value)
