"""Price any OpenRouter text model from the live catalog and bound each request before it leaves."""

import base64
from dataclasses import dataclass, replace
from decimal import ROUND_UP, Decimal
from io import BytesIO
import json
import re

from . import picture_route

CONTRACT = "openrouter-text-by-size-v3"
# Ledger rows written before the model had its own column.
LEGACY = {"ionstream-text-single-completion-v1": "deepseek/deepseek-v4.1-flash-1017",
          "openrouter-zdr-text-single-completion-v2": "deepseek/deepseek-v4.1-flash-1017",
          picture_route.CONTRACT: picture_route.MODEL}
NOUS = "nous-text-by-size-v1"
CONTRACTS = (CONTRACT, NOUS, *LEGACY)
MODEL = re.compile(r"[a-z0-9~][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*(?::free|:tee)?")
TAG = re.compile(r"[a-z0-9-]+(?:/[a-z0-9-]+)*")
OUTPUT = 8192
# A token never covers less than a byte. The margin is for what a provider adds around tools.
PROVIDER_TOKENS = 2048
MILLION = 1_000_000
# No model known here cuts a picture finer than one token for 14 by 14 points; doubled for thumbnails and tiles.
PATCH, PICTURE_EXTRA, PICTURE_MOST = 14, 4096, 65_536
COSTLY_EYES = ("openai/gpt-4o-mini",)  # counts a picture many times over
CENT = Decimal("0.000001")
FREE = frozenset({"request"})
# Listed by endpoints, yet impossible in a text request with client functions only.
UNUSED = frozenset({"web_search", "image", "audio", "input_audio_cache", "image_output", "image_token",
                    "audio_output"})
INPUT = ("prompt", "input_cache_read", "input_cache_write")
HOUR = "input_cache_write_1h"
ANSWER = ("completion", "internal_reasoning")
# Cheap because the provider may answer late or drop the work.
SLOW = frozenset({"flex", "spot", "batch"})
OPTIONAL = frozenset({"reasoning", "temperature", "top_p", "stop", "seed", "frequency_penalty", "presence_penalty"})
FIELDS = OPTIONAL | {"model", "messages", "tools", "tool_choice", "stream", "response_format"}
MESSAGE_FIELDS = frozenset({"role", "content", "name", "tool_calls", "tool_call_id",
                            "reasoning", "reasoning_content", "reasoning_details"})
MARKERS = ({"type": "ephemeral"}, {"type": "ephemeral", "ttl": "5m"}, {"type": "ephemeral", "ttl": "1h"})


class Refused(ValueError):
    """The model cannot be bought on the owner's terms. args: reason, then details for the message."""


@dataclass(frozen=True)
class Tier:
    """Dollars per million tokens once the prompt reaches `start` tokens."""
    start: int
    input: Decimal
    hour: Decimal
    answer: Decimal


@dataclass(frozen=True)
class Route:
    model: str
    tag: str
    provider: str
    context: int
    output: int
    price: tuple[Decimal, Decimal]
    tiers: tuple[Tier, ...]
    parameters: frozenset
    zdr: bool = True
    # Published prompt, cached prompt and answer prices, for telling the owner what to expect.
    rates: tuple[Decimal, ...] = ()

    sees: bool = False  # takes pictures, at the price of ordinary input

    receipts = True  # an interrupted answer can be priced later
    seller = ("openrouter", "https://openrouter.ai/api/v1")

    def bound(self, tokens, output, *, hour=False):
        tokens = min(tokens, self.context)
        worst = max(tokens * max(tier.input, tier.hour if hour else 0) + output * tier.answer
                    for tier in self.tiers if tier.start <= tokens)
        return worst / MILLION

    def prepare(self, body):
        """Return the exact outbound JSON and the maximum USD charge, or refuse it."""
        outbound, output = _shape(body, self.model)
        output = min(output, self.output)
        outbound = {key: value for key, value in outbound.items() if key not in OPTIONAL or key in self.parameters}
        outbound["max_tokens" if "max_tokens" in self.parameters else "max_completion_tokens"] = output
        if not _marks(outbound) and _wants_marks(self.model, *self.seller):
            outbound["messages"] = _with_marks(outbound)
        marks = _marks(outbound)
        self._address(outbound)
        pictures = _pictures(outbound["messages"])
        if pictures and not self.sees:
            raise ValueError("images_not_supported")
        sent = json.dumps({**{key: outbound.get(key) for key in ("tools", "response_format")},
                           "messages": _without_pictures(outbound["messages"])}, ensure_ascii=False)
        tokens = (len(sent.encode("utf-8", "surrogatepass")) + PROVIDER_TOKENS
                  + sum(PICTURE_MOST if self.model.startswith(COSTLY_EYES) else picture_tokens(url) for url in pictures))
        return outbound, self.bound(tokens, output, hour=any(mark.get("ttl") == "1h" for mark in marks))

    def _address(self, outbound):
        prompt, completion = self.price
        outbound["provider"] = {
            "only": [self.tag], "order": [self.tag], "allow_fallbacks": False, "require_parameters": True,
            "data_collection": "deny", **({"zdr": True} if self.zdr else {}),
            "max_price": {"prompt": f"{prompt:f}", "completion": f"{completion:f}", "request": "0"}}
        outbound["plugins"] = [{"id": slug, "enabled": False} for slug in picture_route.DISABLED_PLUGINS]


def _marked(item, keys):
    return isinstance(item, dict) and set(item) - {"cache_control"} == keys and item.get("cache_control", MARKERS[0]) in MARKERS


def _is_picture(part):
    inside = part.get("image_url") if isinstance(part, dict) and part.get("type") == "image_url" else None
    return (isinstance(inside, dict) and set(inside) <= {"url", "detail"} and isinstance(inside.get("url"), str)
            and _marked(part, {"type", "image_url"}))


def _known_content(content):
    return (content is None or isinstance(content, str)
            or isinstance(content, list) and all(
                _marked(part, {"type", "text"}) and part["type"] == "text" and isinstance(part["text"], str)
                or _is_picture(part) for part in content))


def _pictures(messages):
    return [part["image_url"]["url"] for msg in messages if isinstance(msg.get("content"), list)
            for part in msg["content"] if _is_picture(part)]


def _without_pictures(messages):
    """The bytes of a picture are not words: it is counted by its size."""
    return [{**msg, "content": [{"type": "image_url"} if _is_picture(part) else part for part in msg["content"]]}
            if isinstance(msg.get("content"), list) else msg for msg in messages]


def picture_tokens(url):
    """The most a model may count for one picture. One whose size cannot be read costs as the largest."""
    from PIL import Image

    try:
        head, data = url.split(",", 1)
        if not head.startswith("data:image/") or not head.endswith(";base64"):
            return PICTURE_MOST
        with Image.open(BytesIO(base64.b64decode(data, validate=True))) as picture:
            width, height = picture.size
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return PICTURE_MOST
    return min(PICTURE_MOST, PICTURE_EXTRA + 2 * -(-width // PATCH) * -(-height // PATCH))


def takes_pictures(row, pricing):
    """Whether the model sees and a picture costs no more than words of the same length."""
    try:
        extra = Decimal(str((pricing or {}).get("image") or 0))
        return "image" in ((row.get("architecture") or {}).get("input_modalities") or ()) and 0 <= extra <= Decimal(str(pricing["prompt"]))
    except (ArithmeticError, KeyError, TypeError, AttributeError):
        return False


def _tool_list(tools):
    return isinstance(tools, list) and all(
        _marked(tool, {"type", "function"}) and tool["type"] == "function" and isinstance(tool["function"], dict)
        for tool in tools)


def _marks(body):
    parts = [part for msg in body["messages"] if isinstance(msg.get("content"), list) for part in msg["content"]]
    return [item["cache_control"] for item in (*parts, *body.get("tools", ())) if "cache_control" in item]


def _wants_marks(model, provider, base_url):
    # Hermes decides by the address and sees a local one here, so ask about the real one.
    from agent.agent_runtime_helpers import anthropic_prompt_cache_policy, blank_cache_policy_stub

    return anthropic_prompt_cache_policy(blank_cache_policy_stub(), provider=provider, model=model,
                                         base_url=base_url, api_mode="chat_completions")[0]


def _with_marks(body):
    from agent.prompt_caching import apply_anthropic_cache_control, is_one_shot_request

    if is_one_shot_request(body["messages"], body.get("tools")):
        return body["messages"]
    return apply_anthropic_cache_control(body["messages"])


def _shape(body, model):
    if not isinstance(body, dict) or body.get("model") != model:
        raise ValueError("unpriced_model")
    # Refuse paid features instead of inheriting them from a caller's extra_body.
    if body.get("plugins") or body.get("web_search_options") or body.get("preset"):
        raise ValueError("server_features_not_supported")
    if type(body.get("n", 1)) is not int or body.get("n", 1) != 1:
        raise ValueError("only_one_completion_supported")
    if body.get("modalities") not in (None, ["text"]):
        raise ValueError("only_text_supported")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages or not all(
            isinstance(msg, dict) and msg.get("role") in ("system", "developer", "user", "assistant", "tool")
            and _known_content(msg.get("content")) for msg in messages):
        raise ValueError("only_text_supported")
    if "tools" in body and not _tool_list(body["tools"]):
        raise ValueError("only_client_functions_supported")
    output = OUTPUT
    for key in ("max_tokens", "max_completion_tokens"):
        if key in body:
            if type(body[key]) is not int or body[key] <= 0:
                raise ValueError("invalid_output_limit")
            output = min(output, body[key])
    outbound = {key: value for key, value in body.items() if key in FIELDS}
    outbound["messages"] = [{key: value for key, value in msg.items() if key in MESSAGE_FIELDS} for msg in messages]
    reasoning = outbound.pop("reasoning", None)
    if isinstance(reasoning, dict):
        # A reasoning-specific cap must fit inside the total output cap.
        outbound["reasoning"] = {key: value for key, value in reasoning.items() if key in ("enabled", "effort", "exclude")}
    return outbound, output


def _rates(pricing, base=None):
    """Published dollars per token as dollars per million without the discount, or None if anything is unclear."""
    try:
        discount = Decimal(str(pricing.get("discount", 0)))
        if not 0 <= discount < 1:
            return None
        rates = dict(base or {})
        for key, raw in pricing.items():
            if key in UNUSED or key in ("discount", "overrides", "min_prompt_tokens"):
                continue
            rate = Decimal(str(raw))
            if (not rate.is_finite() or rate < 0 or key in FREE and rate != 0
                    or key not in (*FREE, *INPUT, HOUR, *ANSWER)):
                return None
            # A discount may end at any minute.
            rates[key] = (rate * MILLION / (1 - discount)).quantize(CENT, ROUND_UP)
    except (ArithmeticError, ValueError, TypeError, AttributeError):
        return None
    return rates if "prompt" in rates and "completion" in rates else None


def _tiers(pricing):
    base = _rates(pricing)
    steps = pricing.get("overrides") or []
    if base is None or not isinstance(steps, list):
        return None
    tiers = []
    for start, rates in [(0, base), *((step.get("min_prompt_tokens"), _rates(
            {"discount": pricing.get("discount", 0), **step}, base)) if isinstance(step, dict) else (None, None) for step in steps)]:
        if type(start) is not int or start < 0 or rates is None:
            return None
        dearest = max(rates.get(key, Decimal(0)) for key in INPUT)
        tiers.append(Tier(start, dearest, max(dearest, rates.get(HOUR, Decimal(0)), rates["prompt"] * 2),
                          max(rates.get(key, Decimal(0)) for key in ANSWER)))
    return base, tuple(tiers)


def _candidate(entry):
    params, name, tag = entry.get("supported_parameters"), entry.get("provider_name"), entry.get("tag")
    if (type(entry.get("status")) is not int or entry["status"] != 0
            or not isinstance(tag, str) or not TAG.fullmatch(tag) or not isinstance(name, str) or not name.strip()
            or not isinstance(params, list) or not {"tools", "tool_choice"} <= set(params)
            or not {"max_tokens", "max_completion_tokens"} & set(params)
            or any(type(entry.get(key)) is not int or entry[key] <= 0 for key in ("context_length", "max_completion_tokens"))
            or not isinstance(entry.get("pricing"), dict)):
        return None
    priced = _tiers(entry["pricing"])
    return priced and (entry, *priced)


def _typical(rates):
    """Relative cost of an agent's turn: a long prompt, mostly read from cache, and a short answer."""
    fresh, cached = rates["prompt"], rates.get("input_cache_read", rates["prompt"])
    return fresh / 5 + cached * 4 / 5 + rates["completion"] / 50


def select(model, endpoints, context, *, ceiling=None, zdr=True, row=None):
    """The best endpoint for the model on the owner's terms. Its price is pinned in every request."""
    rows = [row for row in endpoints if row.get("model_id") == model]
    # A tag listed twice cannot be pinned to one price.
    tags = [row.get("tag") for row in rows]
    found = [item for item in map(_candidate, rows) if item and tags.count(item[0]["tag"]) == 1]
    if not found:
        raise Refused("no_private_route" if zdr else "no_route", model)
    # Hermes plans by the model's own context, so a shorter endpoint is only a last resort.
    longest = max(entry["context_length"] for entry, *_ in found)
    found = [item for item in found if item[0]["context_length"] >= min(context or longest, longest)]
    if ceiling is not None:
        affordable = [item for item in found if item[1]["prompt"] <= ceiling[0] and item[1]["completion"] <= ceiling[1]]
        if not affordable:
            cheapest = min(found, key=lambda item: _typical(item[1]))[1]
            raise Refused("too_expensive", model, cheapest["prompt"], cheapest["completion"])
        found = affordable
    found.sort(key=lambda item: (
        item[0]["max_completion_tokens"] < OUTPUT, bool(SLOW & set(item[0]["tag"].split("/"))),
        _typical(item[1]), item[0]["tag"]))
    for entry, rates, tiers in found:
        price = ceiling or (rates["prompt"], rates["completion"])
        # A short tag also admits the provider's longer variants, as far as the pinned price lets them.
        variants = [_tiers(row["pricing"]) if isinstance(row.get("pricing"), dict) else None for row in rows
                    if isinstance(row.get("tag"), str) and row["tag"].startswith(entry["tag"] + "/")]
        if None in variants:
            continue
        for base, steps in variants:
            if base["prompt"] <= price[0] and base["completion"] <= price[1]:
                tiers += steps
        tiers = tuple(Tier(tier.start, max(tier.input, price[0]), max(tier.hour, price[0] * 2), max(tier.answer, price[1]))
                      for tier in tiers)
        return Route(model, entry["tag"], entry["provider_name"], entry["context_length"],
                     min(OUTPUT, entry["max_completion_tokens"]), price, tiers, frozenset(entry["supported_parameters"]), zdr,
                     (rates["prompt"], rates.get("input_cache_read", rates["prompt"]), rates["completion"]),
                     sees=takes_pictures(row or {}, entry["pricing"]))
    raise Refused("no_route", model)


class Catalog:
    """What the owner's key can buy now. Terms come from limits.yaml on every question."""

    def __init__(self, fetch, terms):
        self._fetch, self._terms = fetch, terms
        self.models, self.private, self._open = {}, [], {}

    async def refresh(self):
        models, private = await self._fetch("/models/user"), await self._fetch("/endpoints/zdr")
        self.models = {row["id"]: row for row in models}
        self.private, self._open = private, {}

    def _allowed(self, model, terms):
        if terms.models is not None and model not in terms.models:
            raise Refused("not_in_list", model)
        if not isinstance(model, str) or not MODEL.fullmatch(model) or model not in self.models:
            raise Refused("unknown_model", model)

    async def strong(self, model):
        """The owner picked this very model for heavy tasks, seeing its price: the general list and price limit step aside."""
        from .strong import settings

        chosen = settings()
        if chosen is None or model != chosen.model:
            raise Refused("not_in_list", model)
        return await self.route(model, replace(self._terms(), models=None, max_price=None))

    async def route(self, model, terms=None):
        terms = terms or self._terms()
        self._allowed(model, terms)
        endpoints = self.private
        if not terms.zdr:
            if model not in self._open:
                self._open[model] = (await self._fetch(f"/models/{model}/endpoints"))["endpoints"]
            endpoints = [{**row, "model_id": model} for row in self._open[model]]
        return select(model, endpoints, self.models[model].get("context_length"), ceiling=terms.max_price, zdr=terms.zdr,
                      row=self.models[model])

    async def listing(self):
        """Rows for Hermes' own model picker: only what would really be answered."""
        terms, rows = self._terms(), []
        for model, row in self.models.items():
            try:
                self._allowed(model, terms)
                if terms.zdr:
                    await self.route(model)
                elif not {"tools", "tool_choice"} <= set(row.get("supported_parameters") or ()):
                    continue
            except Refused:
                continue
            rows.append(row)
        return rows
