"""One task cap across explicit actors, processes, retries and invoices."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, localcontext
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from aegia_plugin.core import limits, task_budget as task

D = Decimal


def ledger(tmp_path, cap="0.10"):
    result = task.Ledger(tmp_path / "tasks.sqlite3")
    result.start("root", D(cap))
    return result


def test_profile_default_and_read_only_missing_coverage_create_nothing(tmp_path):
    result = task.Ledger()
    assert result.path.is_relative_to(task.home())
    assert result.inspect("missing") is None
    assert not result.path.parent.exists()


def test_parent_child_nested_child_and_auxiliary_share_one_remaining_amount(tmp_path):
    result = ledger(tmp_path)
    assert result.attach("root", "child") == result.attach("child", "nested") == "root"
    assert result.attach("root", "reviewer") == "root"
    result.reserve("child", "child-attempt", D("0.03"), role="delegate")
    result.reserve("nested", "nested-attempt", D("0.02"), role="auxiliary")
    result.reserve("reviewer", "review-attempt", D("0.04"), role="reviewer")
    assert result.inspect("root").remaining == result.inspect("nested").remaining == D("0.01")
    with pytest.raises(task.BudgetDenied, match="task_limit"):
        result.reserve("root", "main-attempt", D("0.02"))
    result.settle("child", "child-attempt", D("0.01"))
    assert result.inspect("reviewer").remaining == D("0.03")


def test_retries_consume_the_same_task_and_attempt_ids_never_authorise_twice(tmp_path):
    result = ledger(tmp_path)
    seen = []
    call = lambda: seen.append("provider") or "reply"
    result.run_attempt("root", "first", D("0.06"), call=call, invoice=lambda _: D("0.04"))
    with pytest.raises(task.BudgetDenied, match="attempt_already_admitted"):
        result.run_attempt("root", "first", D("0.06"), call=call, invoice=lambda _: D("0.04"))
    result.run_attempt("root", "retry", D("0.06"), call=call, invoice=lambda _: D("0.06"))
    with pytest.raises(task.BudgetDenied):
        result.run_attempt("root", "fallback", D("0.01"), call=call, invoice=lambda _: D("0.01"))
    assert seen == ["provider", "provider"]
    assert result.inspect("root").remaining == 0


def test_known_unsent_cancellation_prevents_late_reserve_and_is_idempotent(tmp_path):
    result = ledger(tmp_path)
    result.cancel_unstarted("root", "late")
    result.cancel_unstarted("root", "late")
    with pytest.raises(task.BudgetDenied):
        result.reserve("root", "late", D("0.03"))
    assert result.inspect("root").remaining == D("0.10")
    result.reserve("root", "reserved", D("0.08"))
    result.cancel_unstarted("root", "reserved")
    assert result.inspect("root").remaining == D("0.10")


@pytest.mark.parametrize("invoice", [None, D("0.03"), D("0.2")])
def test_cancellation_cannot_refund_unknown_actual_or_overrun(tmp_path, invoice):
    result = ledger(tmp_path)
    result.reserve("root", "sent", D("0.04"))
    result.settle("root", "sent", invoice)
    before = result.inspect("root")
    with pytest.raises(task.BudgetError, match="cannot_cancel_dispatched_attempt"):
        result.cancel_unstarted("root", "sent")
    assert result.inspect("root") == before


def test_cancellation_cannot_take_another_members_attempt(tmp_path):
    result = ledger(tmp_path)
    result.attach("root", "child")
    result.reserve("child", "child-attempt", D("0.08"))
    with pytest.raises(task.BudgetError, match="attempt_not_owned"):
        result.cancel_unstarted("root", "child-attempt")
    assert result.inspect("root").held == D("0.08")


def test_shared_reservation_is_durable_before_the_physical_call(tmp_path):
    result = ledger(tmp_path)

    def provider():
        other_process_view = task.Ledger(result.path).inspect("root")
        assert other_process_view.held == D("0.08") and other_process_view.in_flight == 1
        return object()

    answer = result.run_attempt("root", "attempt", D("0.08"), call=provider, invoice=lambda _: D("0.02"))
    assert answer is not None
    assert result.inspect("root").remaining == D("0.08")


def test_unknown_price_is_not_a_zero_price_and_does_not_discard_a_bought_answer(tmp_path):
    result = ledger(tmp_path)
    answer = object()
    assert result.run_attempt("root", "attempt", D("0.02"), call=lambda: answer, invoice=lambda _: None) is answer
    state = result.inspect("root")
    assert state.unknown == 1 and state.held == D("0.02") and state.remaining is None
    with pytest.raises(task.BudgetDenied, match="remaining_unknown"):
        result.reserve("root", "next", D("0.01"))
    result.settle("root", "attempt", D("0.01"))  # A late credible invoice may resolve uncertainty.
    assert result.inspect("root").remaining == D("0.09")


def test_unknown_estimate_and_unbound_member_never_reach_provider(tmp_path):
    result = ledger(tmp_path)

    def forbidden():
        pytest.fail("unapproved provider attempt")

    for member, upper in (("root", None), ("stranger", D("0.01"))):
        with pytest.raises(task.BudgetDenied):
            result.run_attempt(member, "attempt", upper, call=forbidden, invoice=lambda _: D(0))
    assert result.inspect("root").attempts == 0


def test_overrun_is_recorded_and_stops_later_attempts(tmp_path):
    result = ledger(tmp_path)
    result.reserve("root", "attempt", D("0.01"))
    state = result.settle("root", "attempt", D("0.02"))
    assert state.charged == D("0.02") and state.overrun and state.remaining is None
    with pytest.raises(task.BudgetDenied):
        result.reserve("root", "next", D("0.01"))


def test_exception_keeps_reservation_without_leaking_provider_text(tmp_path, caplog):
    result = ledger(tmp_path)

    def broken():
        raise RuntimeError("PRIVATE_PROVIDER_ERROR")

    with pytest.raises(task.ProviderAttemptFailed) as caught:
        result.run_attempt("root", "attempt", D("0.01"), call=broken, invoice=lambda _: D(0))
    assert "PRIVATE_PROVIDER_ERROR" not in str(caught.value) + caplog.text
    assert result.inspect("root").remaining is None
    assert b"PRIVATE_PROVIDER_ERROR" not in result.path.read_bytes()


def test_cancellation_keeps_reservation(tmp_path):
    result = ledger(tmp_path)

    def cancel():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        result.run_attempt("root", "attempt", D("0.01"), call=cancel, invoice=lambda _: D(0))
    assert result.inspect("root").unknown == 1


def test_broken_or_invalid_invoice_does_not_restore_budget(tmp_path):
    result = ledger(tmp_path)
    result.run_attempt("root", "attempt", D("0.01"), call=lambda: "answer", invoice=lambda _: float("nan"))
    assert result.inspect("root").remaining is None


def test_duplicate_invoice_is_idempotent_and_conflicting_invoice_or_actor_cannot_rewrite_it(tmp_path):
    result = ledger(tmp_path)
    result.attach("root", "child")
    result.reserve("child", "attempt", D("0.04"))
    result.settle("child", "attempt", D("0.02"))
    result.settle("child", "attempt", D("0.02"))
    assert result.inspect("root").attempts == 1
    with pytest.raises(task.BudgetError, match="conflicting_invoice"):
        result.settle("child", "attempt", D("0.01"))
    with pytest.raises(task.BudgetError, match="attempt_not_owned"):
        result.settle("root", "attempt", D("0.02"))


def test_binding_and_restarting_cannot_mint_another_budget(tmp_path):
    result = ledger(tmp_path)
    result.start("other", D("1"))
    result.attach("root", "child")
    assert result.attach("root", "child") == "root"
    with pytest.raises(task.BudgetError, match="member_already_bound"):
        result.attach("other", "child")
    with pytest.raises(task.BudgetError, match="member_cannot_become_root"):
        result.start("child", D("1"))
    with pytest.raises(task.BudgetError, match="change_cap"):
        result.start("root", D("1"))
    result.reserve("root", "attempt", D("0.04"))
    result.start("root", D("0.10"))
    assert result.inspect("root").remaining == D("0.06")


def test_close_preserves_reservations_and_late_billing_but_prevents_reopen(tmp_path):
    result = ledger(tmp_path)
    result.attach("root", "child")
    result.reserve("child", "attempt", D("0.04"))
    with pytest.raises(task.BudgetError, match="only_root"):
        result.close("child")
    assert result.close("root").held == D("0.04")
    with pytest.raises(task.BudgetDenied, match="task_closed"):
        result.reserve("child", "next", D("0.01"))
    with pytest.raises(task.BudgetError):
        result.start("root", D("0.10"))
    assert result.settle("child", "attempt", D("0.02")).closed
    assert result.inspect("root").charged == D("0.02")


def test_task_and_profile_isolation_with_explicit_owner_binding(tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    owner = task.Ledger()
    owner.start("root", D("0.10"))
    owner.start("separate-task", D("0.10"))
    owner.reserve("root", "attempt", D("0.08"))
    assert owner.inspect("separate-task").remaining == D("0.10")
    token = set_hermes_home_override(tmp_path / "another-profile")
    try:
        assert task.Ledger().inspect("root") is None
        assert owner.inspect("root").remaining == D("0.02")
        assert not (tmp_path / "another-profile").exists()
    finally:
        reset_hermes_home_override(token)


def test_configured_task_budget_snapshots_limit_and_warn_does_not_enable_strict_gate():
    result = task.Ledger()
    with pytest.raises(task.BudgetDenied, match="not_configured"):
        result.start("root")
    limits.settings_path().write_text("limits: {enabled: true, per_task: '0.05', on_limit: warn}")
    with pytest.raises(task.BudgetDenied, match="not_configured"):
        result.start("root")
    assert not result.path.exists()
    limits.settings_path().write_text("limits: {enabled: true, per_task: '0.05', on_limit: stop}")
    assert result.start("root").limit == D("0.05")


def test_delayed_start_uses_owner_settings_even_in_a_child_profile_scope(tmp_path):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    limits.settings_path().write_text("limits: {enabled: true, per_task: '0.05', on_limit: stop}")
    owner = task.Ledger()
    child_profile = tmp_path / "child-profile"
    child_profile.mkdir()
    (child_profile / "limits.yaml").write_text("limits: {enabled: true, per_task: '5.00', on_limit: stop}")
    token = set_hermes_home_override(child_profile)
    try:
        assert owner.start("root").limit == D("0.05")
        assert owner.path.is_relative_to(owner._settings_path.parent)
        assert not (child_profile / "plugin-data").exists()
    finally:
        reset_hermes_home_override(token)


def test_money_remains_exact_under_low_decimal_precision(tmp_path):
    result = ledger(tmp_path, "0.123456\u0037891234\u00356789")
    with localcontext() as context:
        context.prec = 2
        result.reserve("root", "first", D("0.123456\u0037891234\u00356788"))
        assert result.inspect("root").remaining == D("0.000000\u0030000000\u00300001")
        with pytest.raises(task.BudgetDenied):
            result.reserve("root", "second", D("0.000000\u0030000000\u00300002"))


def test_concurrent_thread_reservations_do_not_overspend(tmp_path):
    result = ledger(tmp_path, "0.05")

    def reserve(index):
        try:
            result.reserve("root", f"attempt-{index}", D("0.01"))
            return True
        except task.BudgetDenied:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(20))) == 5
    assert result.inspect("root").remaining == 0


def test_separate_processes_share_the_same_cap(tmp_path):
    result = ledger(tmp_path, "0.05")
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
ledger = Ledger(Path(sys.argv[2]))
for index in range(8):
    try:
        ledger.reserve('root', 'worker-' + sys.argv[3] + '-' + str(index), Decimal('0.01'))
    except BudgetDenied:
        pass
"""
    root = Path(__file__).resolve().parents[1]
    processes = [subprocess.Popen([sys.executable, "-c", worker, str(root), str(result.path), str(index)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for index in range(3)]
    for process in processes:
        _, error = process.communicate(timeout=30)
        assert process.returncode == 0, error
    state = result.inspect("root")
    assert state.attempts == 5 and state.held == D("0.05") and state.remaining == 0


def test_process_cancellation_fences_both_early_and_late_reservers(tmp_path):
    result = ledger(tmp_path)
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
ledger = Ledger(Path(sys.argv[2]))
sys.stdin.readline()
if sys.argv[3] == 'cancel':
    ledger.cancel_unstarted('root', 'racing-attempt')
else:
    try:
        ledger.reserve('root', 'racing-attempt', Decimal('0.08'))
    except BudgetDenied:
        pass
"""
    root = Path(__file__).resolve().parents[1]
    processes = [subprocess.Popen([sys.executable, "-c", worker, str(root), str(result.path), mode],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for mode in ("reserve", "cancel", "reserve")]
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
    assert result.inspect("root").held == 0 and result.inspect("root").remaining == D("0.10")
    with pytest.raises(task.BudgetDenied):
        result.reserve("root", "racing-attempt", D("0.01"))


@pytest.mark.parametrize("invalid", ["", "../secret", "with\nnewline", "x" * 193, None, 1])
def test_invalid_identity_is_rejected_before_writing(tmp_path, invalid):
    result = task.Ledger(tmp_path / "absent.sqlite3")
    with pytest.raises(task.BudgetError):
        result.start(invalid, D("0.10"))
    assert not result.path.exists()


@pytest.mark.parametrize("invalid", [True, 0.01, "0.01", D("NaN"), D("Infinity"), D("-1")])
def test_invalid_money_cannot_authorise_a_call(tmp_path, invalid):
    result = ledger(tmp_path)
    with pytest.raises(task.BudgetError):
        result.reserve("root", "attempt", invalid)
    assert result.inspect("root").attempts == 0


def test_corrupt_or_dangling_ledger_never_becomes_an_available_budget(tmp_path):
    result = ledger(tmp_path)
    with sqlite3.connect(result.path) as db:
        db.execute("UPDATE tasks SET cap='NaN'")
    with pytest.raises(task.BudgetError):
        result.inspect("root")
    target = tmp_path / "dangling.sqlite3"
    target.symlink_to(tmp_path / "missing")
    with pytest.raises(task.BudgetError):
        task.Ledger(target).inspect("root")


@pytest.mark.parametrize("suffix", ["", "-journal", "-wal", "-shm"])
def test_tools_cannot_rewrite_the_task_budget_or_sqlite_sidecars(suffix):
    from aegia_plugin.core import tool_gate

    target = str(task.path()) + suffix
    for name, args in (("write_file", {"path": target, "content": "reset"}),
                       ("patch", {"path": target, "new_string": "reset"}),
                       ("terminal", {"command": f"echo reset > {target}"})):
        directive = tool_gate.pre_tool_call(tool_name=name, args=args)
        assert directive["action"] == "block"
        assert "журнал бюджета" in directive["message"]


def test_sql_mutations_and_python_writes_are_guarded_but_read_only_queries_are_not():
    from aegia_plugin.core import tool_gate

    target = str(task.path())
    for name, args in (("terminal", {"command": f"sqlite3 {target} 'UPDATE tasks SET cap=999'"}),
                       ("execute_code", {"code": f"sqlite3.connect('{target}').execute('DELETE FROM attempts')"}),
                       ("execute_code", {"code": f"open('{target}', 'wb').write(b'')"})):
        directive = tool_gate.pre_tool_call(tool_name=name, args=args)
        assert directive["action"] == "block"
        assert "журнал бюджета" in directive["message"]
    assert tool_gate.pre_tool_call(tool_name="terminal", args={"command": f"sqlite3 {target} 'SELECT cap FROM tasks'"}) is None
    assert tool_gate.pre_tool_call(tool_name="read_file", args={"path": target}) is None
