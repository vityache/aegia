"""Nous Portal: one catalog price for each model, and the same bound before every request.

The Portal picks the machine itself and gives no receipts to ask for later. So an answer that broke off counts as
its full bound: the ceiling may close a little early and never late.
"""

from dataclasses import dataclass
from decimal import Decimal
import hashlib
import os

from . import openrouter_route
from .openrouter_route import MILLION, OUTPUT, Refused, Route

BASE = "https://inference-api.nousresearch.com/v1"
BILLING = "https://portal.nousresearch.com/billing"
TOOLS = {"tools", "tool_choice"}


def rehearse(upstream):
    """Point Hermes's own sign-in at a rehearsal on this computer. Returns the address of the models."""
    base = upstream + "/nous/v1"
    os.environ.update(HERMES_PORTAL_BASE_URL=upstream, NOUS_INFERENCE_BASE_URL=base)
    return base


def _count(value):
    return value if type(value) is int and value >= 0 else 0


@dataclass(frozen=True)
class NousRoute(Route):
    steps: tuple = ()  # (from how many prompt tokens, prices) as listed today

    receipts = False
    seller = ("nous", BASE)

    def _address(self, outbound):
        from agent.portal_tags import nous_portal_tags

        first = [str(msg.get("content")) for msg in outbound["messages"] if msg["role"] in ("system", "user")][:2]
        # The same conversation returns to the same machine, where its beginning is already cached.
        outbound["session_id"] = hashlib.sha256("\n".join(first).encode("utf-8", "surrogatepass")).hexdigest()[:32]
        outbound["tags"] = nous_portal_tags()
        outbound["provider"] = {"data_collection": "deny", **({"zdr": True} if self.zdr else {})}
        if outbound.get("stream"):
            outbound["stream_options"] = {"include_usage": True}

    def bill(self, usage, _provider):
        """What the Portal says it took, otherwise its list price for the tokens it counted."""
        if not isinstance(usage, dict) or type(usage.get("prompt_tokens")) is not int:
            return None
        prompt, answer = _count(usage["prompt_tokens"]), _count(usage.get("completion_tokens"))
        details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
        read = min(_count(details.get("cached_tokens")), prompt)
        written = min(_count(details.get("cache_write_tokens")), prompt - read)
        rates = [rates for start, rates in self.steps if start <= prompt][-1]
        listed = ((prompt - read - written) * rates["prompt"] + read * rates.get("input_cache_read", rates["prompt"])
                  + written * rates.get("input_cache_write", rates["prompt"]) + answer * rates["completion"]) / MILLION
        stated = usage.get("cost")
        if type(stated) in (int, Decimal) and Decimal(stated).is_finite() and stated > 0:
            return Decimal(stated)
        return listed


def route(row, *, zdr):
    """The route for a catalog row, or None for a model an agent cannot use or whose price is unclear."""
    pricing, params = row.get("pricing"), row.get("supported_parameters")
    if (not isinstance(pricing, dict) or not isinstance(params, list) or not TOOLS <= set(params)
            or "/api/v1/chat/completions" not in (row.get("endpoints") or ["/api/v1/chat/completions"])
            or type(row.get("context_length")) is not int or row["context_length"] <= 0):
        return None
    usual = pricing.get("original") if isinstance(pricing.get("original"), dict) else {}
    today = {key: value for key, value in pricing.items() if key != "original"}
    now, dear = openrouter_route._tiers(today), openrouter_route._tiers({**today, **usual})  # a sale may end at any minute
    if now is None or dear is None:
        return None
    rates = now[0]
    steps = [(0, rates)]
    for step in sorted(today.get("overrides") or [], key=lambda step: step["min_prompt_tokens"]):
        steps.append((step["min_prompt_tokens"], openrouter_route._rates(step, rates)))
    most = (row.get("top_provider") or {}).get("max_completion_tokens")
    return NousRoute(row["id"], "nous", "", row["context_length"], min(OUTPUT, most) if type(most) is int and most > 0 else OUTPUT,
                     (rates["prompt"], rates["completion"]), dear[1], frozenset(params) | {"max_tokens"}, zdr,
                     (rates["prompt"], rates.get("input_cache_read", rates["prompt"]), rates["completion"]),
                     openrouter_route.takes_pictures(row, pricing), tuple(steps))


class Catalog:
    """What the Portal sells now. The owner's terms come from limits.yaml on every question."""

    def __init__(self, fetch, terms):
        self._fetch, self._terms, self.models = fetch, terms, {}

    async def refresh(self):
        self.models = {row["id"]: row for row in await self._fetch("/models")
                       # The company's own models named Hermes are not made for work with tools.
                       if isinstance(row, dict) and isinstance(row.get("id"), str) and "hermes" not in row["id"].lower()}

    async def route(self, model):
        terms = self._terms()
        if terms.models is not None and model not in terms.models:
            raise Refused("not_in_list", model)
        if not isinstance(model, str) or not openrouter_route.MODEL.fullmatch(model) or model not in self.models:
            raise Refused("unknown_model", model)
        found = route(self.models[model], zdr=terms.zdr)
        if found is None:
            raise Refused("no_route", model)
        if terms.max_price is not None and any(price > most for price, most in zip(found.price, terms.max_price)):
            raise Refused("too_expensive", model, *found.price)
        return found

    async def listing(self):
        rows = []
        for model, row in self.models.items():
            try:
                await self.route(model)
            except Refused:
                continue
            rows.append(row)
        return rows
