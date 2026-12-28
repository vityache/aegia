"""Money ceilings use complete trusted contracts, never token heuristics."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

import pytest

from aegia_plugin.core import quotes

D = Decimal
NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)


def tariff(**changes):
    values = dict(ident="fixture-contract", provider="openrouter", model="fixture/model",
        transport_tag="endpoint-fixture", credential_tag="account-fixture", routing_slug="fixture/endpoint",
        max_input_tokens=1000, max_output_tokens=500, prompt=D("0.000001"), cache_read=D("0.0000002"),
        cache_write=D("0.000002"), completion=D("0.000002"), reasoning=D("0.000004"), request=D("0.0001"),
        valid_from=NOW - timedelta(hours=1), valid_until=NOW + timedelta(hours=1),
        output_parameters=("max_tokens", "max_completion_tokens"), billing_mode="credits_only", currency="USD")
    return quotes.Tariff(**(values | changes))


def event(**changes):
    facts = dict(version=1, kind="chat_text", transport_tag="endpoint-fixture", credential_tag="account-fixture",
        model="fixture/model", routing_slug="fixture/endpoint", output_parameter="max_tokens", output_limit=40,
        choices=1, price_caps={"prompt": "1", "completion": "2", "request": "0.0001"})
    return {"provider": "openrouter", "model": "fixture/model", "billing_request": facts | changes}


def test_upper_includes_full_context_cache_read_write_reasoning_and_request_fee():
    result = quotes.calculate(tariff(), event(), now=NOW)
    assert result.upper == D("0.00354") and result.input_bound == 1000 and result.output_bound == 40
    assert result.tariff == "fixture-contract"


def test_decimal_precision_does_not_shrink_the_hold():
    card = tariff(prompt=D("0.0000012" "3456789" "1234567" "89"))
    expected = quotes.calculate(card, event(), now=NOW).upper
    with localcontext() as context:
        context.prec = 2
        assert quotes.calculate(card, event(), now=NOW).upper == expected


@pytest.mark.parametrize("moment", [NOW - timedelta(hours=2), NOW + timedelta(hours=1), NOW.replace(tzinfo=None)])
def test_not_yet_valid_expired_and_naive_quotes_are_unavailable(moment):
    with pytest.raises(quotes.QuoteUnavailable, match="tariff_not_current"):
        quotes.calculate(tariff(), event(), now=moment)


@pytest.mark.parametrize("changes", [
    {"transport_tag": "other"}, {"credential_tag": "rotated-key"}, {"routing_slug": "fallback"},
    {"model": "other"}, {"kind": "multimodal"}, {"version": True}, {"output_limit": True},
    {"output_limit": None}, {"output_limit": 0}, {"output_limit": 501}, {"choices": 2}, {"choices": True},
    {"output_parameter": "max_output_tokens"}, {"unknown": "PRIVATE_FIELD"},
    {"price_caps": {"prompt": "1", "completion": "2"}},
    {"price_caps": {"prompt": "2", "completion": "2", "request": "0.0001"}},
    {"price_caps": {"prompt": "1", "completion": "3", "request": "0.0001"}},
    {"price_caps": {"prompt": "1", "completion": "2", "request": "0.0002"}},
    {"price_caps": {"prompt": "NaN", "completion": "2", "request": "0.0001"}},
    {"price_caps": {"prompt": 1.0, "completion": "2", "request": "0.0001"}},
])
def test_unconfirmed_wire_facts_cannot_authorize_spending(changes):
    with pytest.raises(quotes.QuoteUnavailable) as caught:
        quotes.calculate(tariff(), event(**changes), now=NOW)
    assert "PRIVATE_FIELD" not in str(caught.value)


@pytest.mark.parametrize("changes", [
    {"currency": "EUR"}, {"billing_mode": "byok"}, {"cache_write": None}, {"reasoning": D("NaN")},
    {"request": -1}, {"prompt": 0.01}, {"max_input_tokens": True}, {"max_output_tokens": 0},
    {"valid_until": NOW - timedelta(hours=2)}, {"valid_from": NOW.replace(tzinfo=None)},
    {"output_parameters": ()}, {"output_parameters": ("max_output_tokens",)},
])
def test_incomplete_invalid_or_byok_contract_is_not_a_tariff(changes):
    with pytest.raises(quotes.QuoteUnavailable):
        tariff(**changes)


def test_catalog_is_immutable_and_ambiguity_or_missing_request_is_unknown():
    catalog = quotes.Catalog((tariff(),))
    with pytest.raises(FrozenInstanceError):
        catalog.tariffs = ()
    with pytest.raises(quotes.QuoteUnavailable, match="ambiguous_tariff"):
        quotes.Catalog((tariff(), replace(tariff(), ident="another")))
    assert catalog({}) is None
    assert catalog(event(transport_tag="different")) is None
    with pytest.raises(quotes.QuoteUnavailable, match="tariff_missing"):
        quotes.Catalog(()).quote(event(), now=NOW)


def test_rate_card_is_bound_to_effective_provider_model_and_account():
    catalog = quotes.Catalog((tariff(),))
    wrong = event()
    wrong["provider"] = "other"
    with pytest.raises(quotes.QuoteUnavailable, match="tariff_missing"):
        catalog.quote(wrong, now=NOW)
    assert catalog.quote(event(), now=NOW).upper == D("0.00354")
