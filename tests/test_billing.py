"""P3 data is optional, final, exact and never an excuse for a zero total."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from concurrent.futures import ThreadPoolExecutor

import pytest

from aegia_plugin.core import billing, spend

START = datetime(2026, 10, 24, tzinfo=timezone.utc)
END = START + timedelta(days=1)


def payload(**overrides):
    return {"version": 1, "currency": "USD", "status": "actual", "charged": "0.02", "estimated": None,
            "source": "provider_usage", "byok": False, "upstream_estimated": None} | overrides


def event(**overrides):
    return {"api_request_id": "request", "session_id": "session", "started_at": START.timestamp(),
            "ended_at": START.timestamp() + 1, "usage": {"prompt_tokens": 100, "output_tokens": 10},
            "billing": payload()} | overrides


def test_amounts_and_supplemental_byok_estimate_have_distinct_meanings():
    normal = billing.parse(payload(estimated="9"), usage={})
    assert normal.invoice == Decimal("0.02") and normal.estimated == 9
    byok = billing.parse(payload(charged="0.95", byok=True, upstream_estimated="19"), usage={})
    assert byok.charged == Decimal("0.95") and byok.supplemental_estimated == 19
    assert byok.invoice is None


@pytest.mark.parametrize("amount", [True, False, 0.02, 2, "NaN", "Infinity", "-1", {}, "PRIVATE_BILLING_MARKER"])
def test_invalid_amounts_are_rejected_without_echoing_input(amount):
    with pytest.raises(billing.BillingError) as caught:
        billing.parse(payload(charged=amount), usage={})
    assert "PRIVATE_BILLING_MARKER" not in str(caught.value)


@pytest.mark.parametrize("overrides", [
    {"version": True}, {"version": 2}, {"source": []}, {"status": {}}, {"byok": 1},
    {"status": "actual", "charged": None}, {"status": "estimated", "estimated": "0.1"},
    {"status": "unknown"}, {"status": "included"}, {"source": "estimate"},
    {"upstream_estimated": "1"},
])
def test_inconsistent_billing_does_not_become_a_receipt(overrides):
    with pytest.raises(billing.BillingError):
        billing.parse(payload(**overrides), usage={})


def test_included_is_explicit_and_estimated_is_not_a_receipt():
    assert billing.parse(payload(status="included", charged="0", source="subscription"), usage={}).invoice == 0
    estimate = billing.parse(payload(status="estimated", charged=None, estimated="0.03", source="estimate"), usage={})
    assert estimate.estimated == Decimal("0.03") and estimate.invoice is None


def test_non_usd_and_provisional_billing_never_settle_a_reservation():
    assert billing.parse(payload(currency=None), usage={}).invoice is None
    assert billing.parse(payload(), usage={}, final=False).invoice is None
    assert billing.parse(None, usage={}).invoice is None
    unknown_route = billing.parse(payload(byok=None), usage={})
    assert unknown_route.charged == Decimal("0.02") and unknown_route.invoice is None


def test_zero_needs_evidence_and_byok_zero_fee_is_not_a_free_model_call():
    with pytest.raises(billing.BillingError):
        billing.parse(payload(charged="0"), usage={"prompt_tokens": 100})
    with pytest.raises(billing.BillingError):
        billing.parse(payload(charged="0"), usage={})
    with pytest.raises(billing.BillingError):
        billing.parse(payload(charged="0"), usage={"prompt_tokens": 0, "cache_read_tokens": 0})
    assert billing.parse(payload(charged="0"), usage={"prompt_tokens": 0, "output_tokens": 0}).invoice == 0
    byok = billing.parse(payload(charged="0", byok=True), usage={"prompt_tokens": 100})
    assert byok.charged == 0 and byok.incomplete and byok.invoice is None


def test_observer_uses_public_billing_but_never_unsanitized_response_usage():
    spend.post_api_request(**event(response={"usage": {"cost": "99"}}))
    line = spend.collect(START, END)[0]
    assert line.charged == Decimal("0.02") and line.unpriced == 0


def test_byok_additional_estimate_is_counted_even_when_fee_is_billed():
    spend.post_api_request(**event(billing=payload(charged="0.95", byok=True, upstream_estimated="19")))
    line = spend.collect(START, END)[0]
    assert line.charged == Decimal("0.95") and line.estimated == 19
    assert line.unpriced == 0  # Priced estimate, not a claim of an all-actual total.


def test_missing_byok_component_keeps_total_unknown_but_displays_known_fee():
    spend.post_api_request(**event(billing=payload(charged="0.95", byok=True)))
    line = spend.collect(START, END)[0]
    assert line.charged == Decimal("0.95") and line.unpriced == 1
    assert "$0.95" in spend.render((line,)) and "неполна" in spend.render((line,))


def test_malformed_billing_keeps_attempt_unknown_instead_of_losing_it(caplog):
    spend.post_api_request(**event(billing=payload(charged="PRIVATE_BILLING_MARKER")))
    line = spend.collect(START, END)[0]
    assert line.calls == line.unpriced == 1 and line.charged == 0
    assert "PRIVATE_BILLING_MARKER" not in caplog.text
    assert b"PRIVATE_BILLING_MARKER" not in spend.path().read_bytes()


def test_final_stream_event_upgrades_one_row_moves_completion_day_and_ignores_late_provisional():
    provisional = event(streaming=True, final=False, billing=None, aux_task="reviewer")
    spend.post_auxiliary_call(**provisional)
    assert spend.collect(START, END)[0].unpriced == 1
    final = {**provisional, "final": True, "ended_at": END.timestamp() + 1, "billing": payload()}
    spend.post_auxiliary_stream_end(**final)
    spend.post_auxiliary_stream_end(**final)
    spend.post_auxiliary_call(**provisional)
    assert spend.collect(START, END) == ()
    line = spend.collect(END, END + timedelta(days=1))[0]
    assert line.calls == 1 and line.charged == Decimal("0.02") and line.unpriced == 0


def test_final_before_provisional_is_still_one_call_and_conflicting_bill_cannot_rewrite_it(caplog):
    final = event(streaming=True, final=True, aux_task="reviewer")
    spend.post_auxiliary_stream_end(**final)
    spend.post_auxiliary_call(**{**final, "final": False, "billing": None})
    spend.post_auxiliary_stream_end(**{**final, "billing": payload(charged="1")})
    assert spend.collect(START, END)[0].charged == Decimal("0.02")
    assert "ValueError" in caplog.text


def test_concurrent_final_deliveries_and_provisional_rows_cannot_duplicate_price():
    initial = event(streaming=True, final=False, billing=None)
    final = event(streaming=True, final=True)

    def deliver(index):
        (spend.post_auxiliary_call if index % 2 else spend.post_auxiliary_stream_end)(**(initial if index % 2 else final))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(deliver, range(32)))
    line = spend.collect(START, END)[0]
    assert line.calls == 1 and line.unpriced == 0 and line.charged == Decimal("0.02")


def test_exact_components_do_not_depend_on_decimal_precision():
    value = ("0.1234567" "8912345" "6789123" "456789")
    with localcontext() as context:
        context.prec = 3
        spend.post_api_request(**event(billing=payload(charged=value, byok=True, upstream_estimated=value)))
        line = spend.collect(START, END)[0]
        assert line.charged == line.estimated == Decimal(value)


def test_optional_stream_observer_is_registered_only_when_hermes_advertises_it(plugin, monkeypatch):
    from hermes_cli import plugins
    from test_register import RecordingContext

    monkeypatch.setattr(plugins, "VALID_HOOKS", plugins.VALID_HOOKS - {"post_auxiliary_stream_end"})
    methods = {"register_hook", "register_command", "register_approval_transport", "register_cli_command", "register_middleware",
               "register_auxiliary_task", "register_system_prompt_section", "register_locale", "register_locale_dir", "post_message",
               "register_tool", "register_skill", "register_platform", "process_role", "on_unload", "register_delegation_provider"}
    ctx = RecordingContext(methods)
    plugin.register(ctx)
    assert "post_auxiliary_stream_end" not in {args[0] for method, args, _ in ctx.calls if method == "register_hook"}
    monkeypatch.setattr(plugins, "VALID_HOOKS", plugins.VALID_HOOKS | {"post_auxiliary_stream_end"})
    ctx = RecordingContext(methods)
    plugin.register(ctx)
    assert "post_auxiliary_stream_end" in {args[0] for method, args, _ in ctx.calls if method == "register_hook"}
