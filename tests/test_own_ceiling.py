"""The ceiling belongs to whoever uses Aegia: no sum lives in the code."""

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import re

import pytest

from aegia_plugin import commands
from aegia_plugin.core import budget_adapter, limits, openrouter_route, pilot, provider_gate, task_budget

OWNER = SimpleNamespace(platform=SimpleNamespace(value="telegram"), chat_type="dm", user_id="7")


@pytest.fixture
def home(_isolated_home, monkeypatch, speak=None):
    monkeypatch.setattr(pilot, "config", lambda: {"owners": [7]})
    return _isolated_home


@pytest.mark.parametrize("text,scope,amount", [
    ("5", "per_day", "5"), ("$7.50", "per_day", "7.5"), ("0,75 $", "per_day", "0.75"), ("mes 50", "per_month", "50"), ("Monat 20$", "per_month", "20"),
    ("今日 4", "per_day", "4"), ("месяц 100", "per_month", "100")])
def test_a_number_sets_the_ceiling_in_any_language(home, text, scope, amount):
    assert f"${amount}" in commands.spend(text, source=OWNER)
    now = limits.settings()
    assert getattr(now, scope) == Decimal(amount) and now.enabled and now.on_limit == "stop"


def test_the_rest_of_the_file_stays(home):
    path = home / "limits.yaml"
    path.write_text("limits: {enabled: true, timezone: Asia/Tokyo, per_day: '3', per_month: 40, per_task: 1.5, on_limit: stop}\n")
    assert "$12" in commands.spend("12", source=OWNER) and "$3" in commands.spend("9", source=None) .replace("$12", "$3")
    now = limits.settings()
    assert (now.timezone, now.per_day, now.per_month, now.per_task) == ("Asia/Tokyo", Decimal(9), Decimal(40), Decimal("1.5"))


@pytest.mark.parametrize("text", ["0", "0.00", "-5", "week 5", "5 6 7 x"])
def test_a_wrong_sum_changes_nothing(home, text):
    commands.spend(text, source=OWNER)
    assert not (home / "limits.yaml").exists()


def test_a_broken_file_is_not_overwritten(home):
    (home / "limits.yaml").write_text("limits: [")
    commands.spend("5", source=OWNER)
    assert (home / "limits.yaml").read_text() == "limits: ["


@pytest.mark.parametrize("change", [{"user_id": "8"}, {"chat_type": "group"}, {"platform": SimpleNamespace(value="discord")}])
def test_only_the_owner_in_the_private_chat(home, change):
    commands.spend("5", source=SimpleNamespace(**{**vars(OWNER), **change}))
    assert not (home / "limits.yaml").exists()


@pytest.mark.parametrize("cap", ["0.10", "3", "25"])
def test_paid_requests_follow_the_owners_number(home, cap):
    (home / "limits.yaml").write_text(f"limits: {{enabled: true, timezone: UTC, per_day: '{cap}', on_limit: stop}}\n")
    ledger, passed = task_budget.Ledger(), 0
    upper = Decimal("0.22")
    for number in range(400):
        try:
            provider_gate.reserve_profile_attempt(ledger, limits.settings(), f"a{number}", upper, role="main", adapter_contract=openrouter_route.CONTRACT)
        except task_budget.BudgetDenied as exc:
            assert exc.args[0] == "calendar_day_limit"
            break
        passed += 1
    assert passed == min(400, int(Decimal(cap) / upper))


def test_without_a_ceiling_nothing_paid_leaves(home):
    (home / "limits.yaml").write_text("limits: {enabled: false}\n")
    with pytest.raises(task_budget.BudgetDenied):
        provider_gate.reserve_profile_attempt(task_budget.Ledger(), limits.settings(), "a", Decimal("0.01"), role="main")


def test_no_sum_is_written_into_the_product():
    root = Path(budget_adapter.__file__).parents[1]
    for path in [*root.glob("*.py"), *(root / "core").rglob("*.py"), *(root / "locales").glob("*.yaml")]:
        assert not re.search(r"\$3\b|Decimal\([\"']3[\"']\)", path.read_text(encoding="utf-8")), path.name
