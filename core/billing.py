"""Validate the proposed P3 billing data; never inspect raw SDK responses."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


class BillingError(ValueError):
    """Constant diagnostics only; invalid billing is not a zero invoice."""


@dataclass(frozen=True)
class Amounts:
    charged: Decimal | None = None
    estimated: Decimal | None = None
    supplemental_estimated: Decimal | None = None
    incomplete: bool = False

    @property
    def invoice(self) -> Decimal | None:
        """A usable total for strict reservation settlement, not a BYOK fee alone."""
        if self.incomplete or self.supplemental_estimated is not None:
            return None
        return self.charged


def _amount(raw) -> Decimal | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise BillingError("invalid_billing_amount")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise BillingError("invalid_billing_amount") from None
    if not value.is_finite() or value < 0:
        raise BillingError("invalid_billing_amount")
    return value


def parse(raw, *, usage: Mapping, final: bool = True) -> Amounts:
    """Only final, USD, structured billing can price an observed attempt.

    A BYOK upstream reference is additional estimated expense, never a second
    invoice or an alternative estimate of the aggregator's own charge.
    """
    if raw is None:
        return Amounts()
    fields = {"version", "currency", "status", "charged", "estimated", "source", "byok", "upstream_estimated"}
    if (not isinstance(raw, Mapping) or set(raw) != fields or type(raw["version"]) is not int
            or raw["version"] != 1 or raw["currency"] not in ("USD", None)
            or raw["status"] not in ("actual", "estimated", "included", "unknown")
            or raw["source"] not in ("provider_usage", "estimate", "subscription", "unknown")
            or (raw["byok"] is not None and type(raw["byok"]) is not bool)):
        raise BillingError("invalid_billing_schema")
    charged, estimated, upstream = (_amount(raw[key]) for key in ("charged", "estimated", "upstream_estimated"))
    status = raw["status"]
    if (status in {"actual", "included"} and charged is None
            or status == "estimated" and (estimated is None or charged is not None)
            or status == "unknown" and (charged is not None or estimated is not None)
            or status == "included" and (charged != 0 or raw["source"] != "subscription")):
        raise BillingError("contradictory_billing")
    if (status == "actual" and raw["source"] != "provider_usage"
            or status == "estimated" and raw["source"] != "estimate"):
        raise BillingError("contradictory_billing_source")
    if not final or raw["currency"] != "USD":
        return Amounts(incomplete=True)
    if status == "actual" and charged == 0 and raw["byok"] is not True:
        primary = (usage.get("prompt_tokens", usage.get("input_tokens")),
                   usage.get("output_tokens", usage.get("completion_tokens")))
        counts = [usage[key] for key in ("prompt_tokens", "input_tokens", "output_tokens", "completion_tokens",
                                         "cache_read_tokens", "cache_write_tokens")
                  if type(usage.get(key)) is int and usage[key] >= 0]
        if any(type(value) is not int or value != 0 for value in primary) or any(counts):
            raise BillingError("unconfirmed_zero_invoice")
    if raw["byok"] is False and upstream is not None:
        raise BillingError("unexpected_upstream_component")
    extra = upstream if raw["byok"] is True else None
    incomplete = status == "unknown" or (raw["byok"] is True and extra is None)
    incomplete |= raw["byok"] is None and (upstream is not None or status == "actual")
    return Amounts(charged, estimated, extra, incomplete)
