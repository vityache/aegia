"""Explain an already blocked paid route before an ordinary Telegram turn."""

import asyncio
from decimal import Decimal
import sqlite3
from urllib.parse import urlsplit

from agent.i18n import t
from hermes_cli.config import load_config_readonly

from . import limits, provider_gate, task_budget


async def session_override(session_key, gateway, store):
    """The model this conversation was switched to, or None."""
    override = gateway._session_model_override(session_key)
    if not override and store is not None:
        override = await asyncio.to_thread(store.get_model_override, session_key)
    return override if isinstance(override, dict) else None


def is_local(override):
    """Keep the courtesy denial off an explicitly selected local model."""
    try:
        url = urlsplit((override or {}).get("base_url") or "")
        # The paid adapter also listens here, under its own path.
        return (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1") and url.username is None
                and not url.path.startswith("/llm/"))
    except ValueError:
        return False


async def unavailable(settings, override=None):
    if settings.get("calendar_transport") is not True:
        return None
    main = load_config_readonly().get("model")
    if not isinstance(main, dict):
        return None
    override = override or {}
    # Grok is asked by Hermes itself; only the local door knows whether the sign-in is alive.
    door = f"http://127.0.0.1:{settings['door']}/llm/v1" if settings.get("door") else ""
    url = urlsplit(override.get("base_url") or main.get("base_url") or door)
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.username
            or url.path.rstrip("/") != "/llm/v1" or url.query or url.fragment):
        return None
    from aiohttp import ClientError, ClientSession, ClientTimeout

    least = Decimal(0)
    try:
        async with ClientSession(timeout=ClientTimeout(total=1), trust_env=False) as client:
            async with client.get(f"http://127.0.0.1:{url.port}/health", allow_redirects=False,
                                  params={"model": override.get("model") or main.get("default") or ""}) as response:
                status = await response.json() if response.status == 200 else {}
        if isinstance(status, dict):
            if status.get("paid_ready") is False:
                return status.get("refusal") or t("aegia.pilot.paid_unavailable")
            least = Decimal(status.get("least") or 0)
    except (ClientError, TimeoutError, ValueError, ArithmeticError):
        # The adapter still gates every call.
        pass
    return await asyncio.to_thread(_calendar_denial, least)


def _calendar_denial(least):
    ledger = task_budget.Ledger()
    try:
        for window in ledger.periods() or ():
            if window.remaining is None:
                return provider_gate._denial(ledger, task_budget.BudgetDenied("calendar_remaining_unknown"))["message"]
            if window.remaining <= 0 or window.remaining < least:
                return provider_gate._denial(ledger, task_budget.BudgetDenied(f"calendar_{window.scope}_limit"))["message"]
    except (OSError, sqlite3.Error, ValueError, limits.SettingsError):
        return t("aegia.pilot.budget_unavailable")
    return None
