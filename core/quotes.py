"""Conservative USD ceilings from trusted tariff contracts and final wire facts.

No catalogue estimate, token/character heuristic, tariff download, or credentials.
The host must supply a ceiling valid for every tier/TTL in the selected route,
its hard input limit, total-output-cap semantics, and a credits-only account.
Absent those guarantees, this module cannot authorize a paid attempt.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from . import costs


class QuoteUnavailable(ValueError):
    """Constant reason only: never include a request or tariff source text."""


def _money(value):
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise QuoteUnavailable("invalid_tariff_amount")
    return value


def _count(value):
    if type(value) is not int or value <= 0:
        raise QuoteUnavailable("invalid_token_ceiling")
    return value


@dataclass(frozen=True)
class Tariff:
    """Host-attested upper rates in USD/token, plus USD/request.

    These are contractual ceilings across ALL admitted tiers, cache TTLs and
    endpoint variants of routing_slug; a list-price snapshot is not sufficient.
    max_input_tokens bounds EACH billable input counter, including provider
    framing/implicit input and failures. The certified account has no hidden
    paid services or presets outside these buckets. These are host guarantees,
    not facts inferred by this module from a provider catalogue or a timestamp.
    output_parameters certify caps inclusive of reasoning/formatting tokens.
    transport_tag is minted by the draft host's private endpoint-tag helper.
    """
    ident: str
    provider: str
    model: str
    transport_tag: str
    credential_tag: str
    routing_slug: str
    max_input_tokens: int
    max_output_tokens: int
    prompt: Decimal
    cache_read: Decimal
    cache_write: Decimal
    completion: Decimal
    reasoning: Decimal
    request: Decimal
    valid_from: datetime
    valid_until: datetime
    output_parameters: tuple[str, ...]
    billing_mode: str
    currency: str

    def __post_init__(self):
        for value in (self.ident, self.provider, self.model, self.transport_tag, self.credential_tag, self.routing_slug):
            if not isinstance(value, str) or not value or len(value) > 192:
                raise QuoteUnavailable("invalid_tariff_identity")
        if self.provider != "openrouter" or self.currency != "USD" or self.billing_mode != "credits_only":
            raise QuoteUnavailable("unsupported_billing_mode")
        if ":" in self.model or self.model.startswith("openrouter/"):
            raise QuoteUnavailable("unconfirmed_model_route")
        _count(self.max_input_tokens), _count(self.max_output_tokens)
        for amount in (self.prompt, self.cache_read, self.cache_write, self.completion, self.reasoning, self.request):
            _money(amount)
        if (not isinstance(self.valid_from, datetime) or not isinstance(self.valid_until, datetime)
                or self.valid_from.utcoffset() is None or self.valid_until.utcoffset() is None
                or self.valid_from >= self.valid_until):
            raise QuoteUnavailable("invalid_tariff_validity")
        if (not isinstance(self.output_parameters, tuple) or not self.output_parameters
                or any(not isinstance(key, str) or key not in {"max_tokens", "max_completion_tokens"}
                       for key in self.output_parameters)):
            raise QuoteUnavailable("unconfirmed_output_cap")


@dataclass(frozen=True)
class Quote:
    tariff: str
    upper: Decimal
    input_bound: int
    output_bound: int


def calculate(tariff: Tariff, event: Mapping, *, now: datetime) -> Quote:
    """Bound one supported physical attempt; unknown features are a denial.

    The entire hard input window covers framing, schemas and implicit input.
    Cache/reasoning components are added conservatively, even when actual
    billing categories are disjoint. No assumed cache discount reduces a hold.
    """
    if not isinstance(now, datetime) or now.utcoffset() is None or not tariff.valid_from <= now < tariff.valid_until:
        raise QuoteUnavailable("tariff_not_current")
    if event.get("provider") != tariff.provider or event.get("model") != tariff.model:
        raise QuoteUnavailable("tariff_route_mismatch")
    facts = event.get("billing_request")
    expected = {"version", "kind", "transport_tag", "credential_tag", "model", "routing_slug", "output_parameter",
                "output_limit", "choices", "price_caps"}
    if (not isinstance(facts, Mapping) or set(facts) != expected or type(facts["version"]) is not int
            or facts["version"] != 1 or facts["kind"] != "chat_text"
            or facts["transport_tag"] != tariff.transport_tag or facts["model"] != tariff.model
            or facts["credential_tag"] != tariff.credential_tag
            or facts["routing_slug"] != tariff.routing_slug):
        raise QuoteUnavailable("request_not_covered")
    if facts["output_parameter"] not in tariff.output_parameters:
        raise QuoteUnavailable("unconfirmed_output_cap")
    output = _count(facts["output_limit"])
    if output > tariff.max_output_tokens or type(facts["choices"]) is not int or facts["choices"] != 1:
        raise QuoteUnavailable("unsupported_output_limit")
    caps = facts["price_caps"]
    if not isinstance(caps, Mapping) or set(caps) != {"prompt", "completion", "request"}:
        raise QuoteUnavailable("unconfirmed_price_caps")
    for name in ("prompt", "completion", "request"):
        try:
            cap = Decimal(caps[name]) if isinstance(caps[name], str) else None
            _money(cap)
        except (ValueError, ArithmeticError):
            raise QuoteUnavailable("unconfirmed_price_caps") from None
        limit = getattr(tariff, name)
        if name != "request":
            limit = costs.fraction(limit, Decimal(1_000_000))
        if cap > limit:
            raise QuoteUnavailable("wire_price_above_tariff")
    # Input maximum is a host-certified PROVIDER hard ceiling, never an
    # estimate of messages. Do not subtract output from that independent bound.
    input_unit = costs.total((tariff.prompt, tariff.cache_read, tariff.cache_write))
    output_unit = costs.total((tariff.completion, tariff.reasoning))
    upper = costs.total((costs.fraction(Decimal(tariff.max_input_tokens), input_unit),
                         costs.fraction(Decimal(output), output_unit), tariff.request))
    return Quote(tariff.ident, upper, tariff.max_input_tokens, output)


@dataclass(frozen=True)
class Catalog:
    """Immutable trusted host input for provider_gate.quote_scope; no I/O."""

    tariffs: tuple[Tariff, ...]

    def __post_init__(self):
        if not isinstance(self.tariffs, tuple) or any(not isinstance(item, Tariff) for item in self.tariffs):
            raise QuoteUnavailable("invalid_tariff_catalog")
        keys = [(item.provider, item.model, item.transport_tag, item.credential_tag, item.routing_slug) for item in self.tariffs]
        if len(set(keys)) != len(keys):
            raise QuoteUnavailable("ambiguous_tariff")

    def quote(self, event: Mapping, *, now: datetime | None = None) -> Quote:
        moment = now if now is not None else datetime.now(timezone.utc)
        if not isinstance(event, Mapping):
            raise QuoteUnavailable("request_not_covered")
        facts = event.get("billing_request")
        if not isinstance(facts, Mapping):
            raise QuoteUnavailable("request_not_covered")
        for tariff in self.tariffs:
            if ((tariff.provider, tariff.model, tariff.transport_tag, tariff.credential_tag, tariff.routing_slug)
                    == (event.get("provider"), event.get("model"), facts.get("transport_tag"),
                        facts.get("credential_tag"), facts.get("routing_slug"))):
                return calculate(tariff, event, now=moment)
        raise QuoteUnavailable("tariff_missing")

    def __call__(self, event: Mapping) -> Decimal | None:
        try:
            return self.quote(event).upper
        except QuoteUnavailable:
            return None
