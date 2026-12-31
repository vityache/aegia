"""Consume P4 with profile-wide accounting and optional task lineage.

This module never discovers a budget from a session key and never patches an
SDK. Only the separate task-context draft supplies automatic membership;
without a trusted quote, strict mode still denies the physical request.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
import sqlite3
from types import MappingProxyType

from . import billing, calendar_budget, limits, task_budget
from .words import tr


@dataclass(frozen=True)
class Binding:
    ledger: task_budget.Ledger
    member: str
    root: str
    owner: str
    provider: str
    model: str
    upper: Decimal | None


_BINDING = ContextVar("aegia_provider_budget", default=None)
_QUOTER = ContextVar("aegia_provider_quoter", default=None)


def _upper_bound(event):
    resolver = _QUOTER.get()
    if resolver is None:
        return None
    try:
        return resolver(MappingProxyType(dict(event)))
    except Exception:
        raise task_budget.BudgetDenied("price_unknown") from None


def _profile_member(attempt_id):
    # This identity represents one physical attempt, never a new calendar budget.
    # The calendar transaction sees every attempt under this profile.
    return task_budget._ident("provider-attempt:" + task_budget._ident(attempt_id))


def _free_local(config, event):
    route = config.free_local_route
    tag = event.get("loopback_chat_tag")
    if route is None or not tag or event.get("model") != route.model or event.get("provider") != "custom":
        return False
    from agent.provider_request_facts import loopback_chat_tag

    return tag == loopback_chat_tag(route.chat_endpoint)


def _profile_gate(config, event):
    ledger = task_budget.Ledger()
    try:
        reserve_profile_attempt(ledger, config, event.get("attempt_id"), _upper_bound(event),
                                role=event.get("role") or "provider")
    except (task_budget.BudgetError, OSError, sqlite3.Error) as exc:
        return _denial(ledger, exc)
    return {"action": "allow"}


def reserve_profile_attempt(ledger, config, attempt_id, upper, *, role,
                            adapter_contract=None, model=None):
    """Reserve one attempt in the shared profile calendar before transport."""
    if not calendar_budget.enabled(config):
        raise task_budget.BudgetDenied("calendar_policy_required")
    if upper is None:
        raise task_budget.BudgetDenied("price_unknown")
    member = _profile_member(attempt_id)
    ledger.start(member, max(cap for cap in (config.per_day, config.per_month) if cap is not None))
    ledger.reserve(member, attempt_id, upper, role=role, calendar_required=True,
                   adapter_contract=adapter_contract, model=model)
    return member


def _denial(ledger, error):
    messages = {
        "price_unknown": "Не могу заранее посчитать, сколько будет стоить этот запрос, поэтому он не отправлен. Деньги не потрачены. Начните беседу заново командой /new или выберите другую модель командой /model.",
        "calendar_day_limit": "Остатка дневного бюджета недостаточно.",
        "calendar_month_limit": "Остатка месячного бюджета недостаточно.",
        "calendar_remaining_unknown": "В бюджете есть неопределённые списания.",
        "remaining_unknown": "В бюджете есть неопределённые списания.",
        "strong_share": "Доля сильной модели в вашем потолке израсходована.",
    }
    reason = messages.get(error.args[0] if error.args else None, "Эгида не смогла подтвердить допуск.")
    try:
        window = next((p for p in (ledger.periods() or ()) if p.scope == "day"), None)
    except (OSError, sqlite3.Error, ValueError):
        window = None
    available = f"${window.remaining:f}" if window is not None and window.remaining is not None else tr("не подтверждён")
    return {"action": "block", "message": tr(reason) + " " + tr(
        "Дневной остаток {available}. Запрос не отправлен. Подробности в /spend.", available=available)}


def _invoice(event):
    if event.get("network_started") is True:
        try:
            return billing.parse(event.get("billing"), usage=event.get("usage") or {}).invoice
        except billing.BillingError:
            pass
    return None


@contextmanager
def quote_scope(resolver):
    """Trusted host quote for each effective physical request, never a tool.

    This loads no tariffs. The resolver must return a credible Decimal upper
    bound or None; absent/failed quotes deny automatically admitted attempts.
    """
    if not callable(resolver):
        raise task_budget.BudgetError("invalid_quote_resolver")
    token = _QUOTER.set(resolver)
    try:
        yield
    finally:
        _QUOTER.reset(token)


def _automatic_binding(event, *, receipt=False):
    """Consume the host's public lineage; never recover identity from a session."""
    from .profile import home

    path = event.get("budget_task_path")
    if not isinstance(path, (tuple, list)) or not path or len(path) > 64:
        return None
    if (path[0] != event.get("root_task_id") or path[-1] != event.get("task_id")
            or event.get("budget_owner_profile") != str(home())):
        raise task_budget.BudgetDenied("invalid_task_lineage")
    for member in path:
        task_budget._ident(member)
    if len(set(path)) != len(path):
        raise task_budget.BudgetDenied("invalid_task_lineage")
    if any(not isinstance(event.get(key), str) or not event[key] for key in ("provider", "model")):
        raise task_budget.BudgetDenied("route_unknown")
    ledger = task_budget.Ledger()
    if not receipt:
        config = limits.settings()
        if not config.enabled or config.on_limit != "stop":
            return None
    root = ledger.inspect(path[0])
    if root is None:
        # A late receipt may fence an unstarted ID before a slow pre-hook. A
        # missing root is never reconstructed from untrusted/opaque labels.
        config = limits.settings()
        if not config.enabled or config.on_limit != "stop":
            return None
        ledger.start(path[0])
    elif root.root != path[0]:
        raise task_budget.BudgetDenied("invalid_task_lineage")
    for parent, child in zip(path, path[1:]):
        balance = ledger.inspect(child)
        if balance is None:
            ledger.attach(parent, child)
        elif balance.root != path[0]:
            raise task_budget.BudgetDenied("invalid_task_lineage")
    upper = None if receipt else _upper_bound(event)
    return Binding(ledger, path[-1], path[0], str(ledger.owner),
                   event.get("provider"), event.get("model"), upper)


@contextmanager
def bind(ledger: task_budget.Ledger, member: str, *, provider: str, model: str,
         upper: Decimal | None):
    """Host-only admission using a trusted per-attempt upper bound, not a tool.

    A child can retain this owner while changing active profile. A different
    route needs a new credible quote; no token prices are guessed here.
    """
    from agent.provider_attempt_context import provider_attempt_scope
    from hermes_cli.plugins import VALID_HOOKS

    if not {"pre_provider_attempt", "provider_attempt_finished"} <= VALID_HOOKS:
        raise task_budget.BudgetDenied("provider_attempt_api_incomplete")
    balance = ledger.inspect(member)
    if balance is None:
        raise task_budget.BudgetDenied("task_unbound")
    owner = str(ledger.owner)
    binding = Binding(ledger, member, balance.root, owner, provider, model, upper)
    token = _BINDING.set(binding)
    try:
        with provider_attempt_scope(task_id=member, root_task_id=balance.root,
                                    budget_owner_profile=owner, require_gate=True):
            yield
    finally:
        _BINDING.reset(token)


def _matches(binding, event):
    return (event.get("root_task_id") == binding.root and event.get("task_id") == binding.member
            and event.get("budget_owner_profile") == binding.owner
            and event.get("provider") == binding.provider and event.get("model") == binding.model)


def pre_provider_attempt(**event):
    config = limits.settings()
    if _free_local(config, event):
        return {"action": "allow"}
    binding = _BINDING.get()
    try:
        if binding is None:
            binding = _automatic_binding(event)
    except (task_budget.BudgetError, OSError):
        return {"action": "block"}
    if binding is None:
        if calendar_budget.enabled(config) and not event.get("budget_task_path"):
            return _profile_gate(config, event)
        if config.enabled and config.on_limit == "stop":
            return {"action": "block"}
        return None
    if not _matches(binding, event):
        return {"action": "block"}
    try:
        binding.ledger.reserve(binding.member, event["attempt_id"], binding.upper,
                               role=str(event.get("role") or "provider"))
    except (task_budget.BudgetError, OSError, sqlite3.Error) as exc:
        return _denial(binding.ledger, exc)
    return {"action": "allow"}


def provider_attempt_finished(**event):
    config = limits.settings()
    if _free_local(config, event):
        return
    binding = _BINDING.get()
    if binding is None:
        binding = _automatic_binding(event, receipt=True)
    if binding is None and not event.get("budget_task_path"):
        ledger = task_budget.Ledger()
        member = _profile_member(event.get("attempt_id"))
        if ledger.inspect(member) is None:
            if event.get("network_started") is not False or not calendar_budget.enabled(config):
                return
            # A bounded policy callback could still be running before start().
            # A tombstone prevents its later reserve, even after a restart.
            ledger.start(member, max(cap for cap in (config.per_day, config.per_month) if cap is not None))
    elif binding is not None and _matches(binding, event):
        ledger, member = binding.ledger, binding.member
    else:
        return
    # Persist even before reserve: a timed-out callback must not resurrect the ID.
    if event.get("network_started") is False:
        ledger.cancel_unstarted(member, event["attempt_id"])
        return
    try:
        ledger.settle(member, event["attempt_id"], _invoice(event))
    except task_budget.BudgetError as exc:
        # A gate before ours may deny without this consumer ever reserving.
        if exc.args != ("attempt_not_owned",):
            raise
