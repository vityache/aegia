"""How Aegia callbacks fail.

Hermes runs plugin hooks and middleware fail-open: an exception in a callback
is logged and the call goes ahead as if the plugin were not there. That is the
right default for an observer and the wrong one for a gate — a safety check
that crashed would let the very command it exists to stop run unchecked.

So every callback is registered through one of two wrappers and the choice is
explicit at the registration site:

* ``fail_closed`` — gates. An exception becomes a ``block`` directive with a
  message the owner can read, and only its type goes to the log.
* ``fail_open`` — observers and improvements (ledgers, notes, routing hints).
  An exception is logged once per callback and the turn proceeds unchanged.

Exception messages and tracebacks can carry private arguments, credentials
and provider responses. Neither wrapper attaches them, including at DEBUG.
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Callable

logger = logging.getLogger("aegia")

BLOCK_MESSAGE = "Эгида: проверка безопасности не отработала, поэтому шаг не выполнен"


def fail_closed(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a gate so that its own failure blocks instead of allowing."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            logger.error("Aegia gate %s failed; blocking (%s)",
                         fn.__qualname__, type(exc).__name__)
            return {"action": "block", "message": BLOCK_MESSAGE}

    return wrapper


def fail_open(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an observer so that its failure never changes the turn."""
    reported = False

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        nonlocal reported
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            # Once at WARNING, then DEBUG: a callback that fails the same way on
            # every call must not flood the log.
            level = logging.DEBUG if reported else logging.WARNING
            logger.log(level, "Aegia callback %s failed; continuing without it (%s)",
                       fn.__qualname__, type(exc).__name__)
            reported = True
            return None

    return wrapper
