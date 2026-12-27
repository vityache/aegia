"""Use Hermes' cached catalog and carry only monetary fields from the response."""

from collections import OrderedDict
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from threading import Lock

from .billing import Amounts
from .profile import home

_receipts = OrderedDict()
_receipt_lock = Lock()
_MAX_PENDING_RECEIPTS = 512


def _field(value, name):
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


def _money(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _identity(event):
    return (home(), event.get("session_id"), event.get("api_request_id"), event.get("provider"))


def observe_response(*, next_call, **event):
    """Pass the provider response through and hand its receipt to the bounded hook worker."""
    if event.get("provider") != "openrouter" or not event.get("api_request_id"):
        return next_call()
    key = _identity(event)
    with _receipt_lock:
        _receipts.pop(key, None)
    response = next_call()
    usage = _field(response, "usage")
    charged = _money(_field(usage, "cost"))
    if charged is not None:
        byok = _field(usage, "is_byok") is True
        details = _field(usage, "cost_details")
        upstream = _money(_field(details, "upstream_inference_cost")) if byok else None
        with _receipt_lock:
            _receipts[key] = (charged, upstream, byok)
            if len(_receipts) > _MAX_PENDING_RECEIPTS:
                _receipts.popitem(last=False)
    return response


def receipt(event, usage):
    if event.get("provider") != "openrouter":
        return None
    with _receipt_lock:
        saved = _receipts.get(_identity(event))
    if saved is None:
        return None
    charged, upstream, byok = saved
    if charged == 0 and not byok and usage.get("total_tokens", 0):
        return None
    return Amounts(charged=charged, supplemental_estimated=upstream,
                   incomplete=byok and upstream is None)


def catalog_estimate(provider, model, usage):
    """Return one catalog estimate or None when a consumed bucket has no rate."""
    from agent.models_dev import get_model_info

    if not provider or not model or not usage:
        return None
    info = get_model_info(provider, model, allow_network=False)
    if info is None or not info.has_cost_data():
        return None
    cached = usage.get("cache_read_tokens", 0)
    written = usage.get("cache_write_tokens", 0)
    fresh = usage.get("input_tokens")
    if fresh is None:
        prompt = usage.get("prompt_tokens")
        if type(prompt) is not int or type(cached) is not int or type(written) is not int:
            return None
        fresh = prompt - cached - written
    output = usage.get("output_tokens")
    amount = Decimal(0)
    for tokens, rate in ((fresh, info.cost_input), (output, info.cost_output),
                         (cached, info.cost_cache_read), (written, info.cost_cache_write)):
        if type(tokens) is not int or tokens < 0:
            return None
        if tokens:
            price = _money(rate)
            if price is None:
                return None
            amount += tokens * price
    return amount / 1_000_000
