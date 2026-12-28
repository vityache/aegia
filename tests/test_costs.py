"""Invoice regressions from the fork, independent of model price tables."""

from decimal import Decimal, localcontext
from types import SimpleNamespace

import pytest

from aegia_plugin.core import costs


@pytest.mark.parametrize("value", [None, True, False, -1, "broken", "NaN", "sNaN", "Infinity", "-Infinity"])
def test_invalid_invoice_is_unknown(value):
    assert costs.reported({"cost": value}) is None


@pytest.mark.parametrize("factory", [dict, SimpleNamespace])
def test_provider_invoice_is_read_in_both_sdk_shapes(factory):
    assert costs.reported(factory(cost="0.004551")) == Decimal("0.004551")
    assert costs.reported(factory(cost=0)) == Decimal(0)


def test_zero_invoice_on_consumed_tokens_is_not_free():
    amount, reason = costs.credible(Decimal(0), {"input_tokens": 1000, "output_tokens": 500})
    assert amount is None
    assert "1500" in reason


def test_zero_invoice_with_no_tokens_is_a_reported_zero():
    assert costs.credible(Decimal(0), {"input_tokens": 0, "output_tokens": 0}) == (Decimal(0), "")


def test_zero_invoice_without_usage_is_not_proof_of_a_free_call():
    assert costs.credible(Decimal(0), None)[0] is None


def test_byok_uses_the_upstream_invoice():
    raw = {"cost": 0, "cost_details": {"upstream_inference_cost": "0.012345"}}
    amount, reason = costs.credible(costs.reported(raw), {"input_tokens": 100}, raw)
    assert amount == Decimal("0.012345")
    assert "цена апстрима" in reason


def test_cache_tokens_also_invalidate_a_zero_invoice():
    assert costs.credible(Decimal(0), {"cache_read_tokens": 100})[0] is None


def test_positive_invoice_and_estimate_remain_distinct():
    assert costs.credible(Decimal("0.01"), {"input_tokens": 100})[0] == Decimal("0.01")
    assert "расхождение" in costs.disagreement(Decimal("0.02"), Decimal("0.01"))


def test_nonfinite_upstream_invoice_cannot_rescue_a_zero():
    assert costs.credible(Decimal(0), {"input_tokens": 10}, {
        "cost_details": {"upstream_inference_cost": "NaN"},
    })[0] is None


def test_accounting_total_is_exact_under_low_decimal_precision():
    with localcontext() as ctx:
        ctx.prec = 2
        assert costs.total([Decimal("1.019"), Decimal("1.080")]) == Decimal("2.099")
        assert costs.total([Decimal("1e28"), Decimal("0.00001")]) == Decimal("1" + "0" * 28 + ".00001")
        assert costs.fraction(Decimal("1.23"), Decimal("0.95")) == Decimal("1.1685")
        assert costs.total([]) == 0
