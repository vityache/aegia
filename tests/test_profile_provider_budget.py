"""The profile allowance is independent of task, provider and credential."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import subprocess
import sys
from threading import Barrier, Event

import pytest

from aegia_plugin.core import limits, provider_gate, task_budget


def enable():
    limits.settings_path().write_text('limits: {enabled: true, per_day: "3", timezone: UTC, on_limit: stop}\n')


def check(ident, upper, **fields):
    with provider_gate.quote_scope(lambda _event: upper):
        return provider_gate.pre_provider_attempt(attempt_id=ident, **fields)


def finish(ident, amount=None, *, started=True):
    invoice = None if amount is None else dict(
        version=1, currency="USD", status="actual", source="provider_usage",
        charged=str(amount), estimated=None, byok=False, upstream_estimated=None,
    )
    provider_gate.provider_attempt_finished(attempt_id=ident, network_started=started, billing=invoice)


def test_physical_retries_and_background_share_calendar_across_routes():
    enable()
    assert check("main", Decimal("2.50"), provider="first", model="one",
                 credential_tag="common-key", role="main")["action"] == "allow"
    finish("main", "1.25")
    assert check("background", Decimal("1.50"), provider="second", model="two",
                 credential_tag="rotated-key", role="title_generation")["action"] == "allow"
    with ThreadPoolExecutor(max_workers=1) as pool:
        # A fresh entry context and Ledger still see the previous hold.
        denied = pool.submit(check, "retry", Decimal("0.26"), provider="second",
                             model="two", role="retry").result()
    assert denied["action"] == "block" and "$0.25" in denied["message"]
    finish("background", started=False)
    assert task_budget.Ledger().periods()[0].remaining == Decimal("1.75")
    assert check("retry2", Decimal("1.75"), role="retry")["action"] == "allow"


def test_two_concurrent_physical_attempts_cannot_reuse_available_amount():
    enable()
    barrier = Barrier(2)

    def try_reserving(ident):
        barrier.wait()
        return check(ident, Decimal("2"), role=ident)["action"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(try_reserving, ("main", "aux")))
    assert sorted(results) == ["allow", "block"]
    assert task_budget.Ledger().periods()[0].held == Decimal("2")


def test_unknown_receipt_is_not_refunded_and_late_allow_cannot_resurrect():
    enable()
    assert check("no-price", None)["action"] == "block"
    finish("not-sent", started=False)
    assert check("not-sent", Decimal("1"))["action"] == "block"
    assert check("lost-connection", Decimal("1.20"))["action"] == "allow"
    finish("lost-connection")
    window = task_budget.Ledger().periods()[0]
    assert window.unknown == 1 and window.held == Decimal("1.20")
    assert check("after-restart", Decimal("0.01"))["action"] == "block"


def test_fresh_process_keeps_charges_and_open_holds():
    enable()
    assert check("settled", Decimal("1.10"))["action"] == "allow"
    finish("settled", "0.60")
    assert check("in-flight", Decimal("1.50"))["action"] == "allow"
    probe = '''
from decimal import Decimal
from aegia_plugin.core import provider_gate, task_budget

window = task_budget.Ledger().periods()[0]
assert window.charged == Decimal("0.60") and window.held == Decimal("1.50")
with provider_gate.quote_scope(lambda event: Decimal("0.91")):
    result = provider_gate.pre_provider_attempt(attempt_id="new-process")
assert result["action"] == "block" and "$0.90" in result["message"]
'''
    subprocess.run([sys.executable, "-c", probe], check=True, timeout=20)


def transport_policy(ctx):
    pytest.importorskip("agent.provider_attempt_transport")
    ctx.register_hook("pre_provider_attempt", provider_gate.pre_provider_attempt)
    ctx.register_hook("provider_attempt_finished", provider_gate.provider_attempt_finished)


def test_sdk_retry_stops_at_transport_and_other_app_with_same_key_is_independent(p4_context, monkeypatch):
    from httpx import Client, MockTransport, Response
    from openai import OpenAI

    transport_policy(p4_context)
    from agent.provider_attempt_context import ProviderAttemptStopped, provider_attempt_scope
    from agent.provider_attempt_transport import protect_transport

    enable()
    calls = []

    def network(request):
        calls.append(request.headers["Authorization"])
        return Response(500, json={"error": {"message": "simulated provider failure"}})

    with OpenAI(api_key="shared-fixture", base_url="https://provider.invalid/v1", max_retries=2,
                http_client=Client(transport=protect_transport(MockTransport(network)))) as sdk:
        monkeypatch.setattr(sdk, "_calculate_retry_timeout", lambda *a, **k: 0)
        with provider_gate.quote_scope(lambda _event: Decimal("2")), provider_attempt_scope(provider="openrouter"):
            with pytest.raises(ProviderAttemptStopped, match="provider_attempt_stopped") as stopped:
                sdk.chat.completions.create(model="pay-model", messages=[])
    assert "неопределённые списания" in stopped.value.public_message
    assert calls == ["Bearer shared-fixture"]
    before = task_budget.Ledger().periods()[0]
    assert before.held == Decimal("2") and before.unknown == 1
    with Client(transport=MockTransport(network)) as other_app:
        other_app.post("https://provider.invalid/v1/chat/completions", headers={"Authorization": "Bearer shared-fixture"})
    assert calls == ["Bearer shared-fixture"] * 2
    assert task_budget.Ledger().periods()[0] == before


def test_parallel_transport_and_explicit_loopback_route(p4_context):
    from httpx import Client, MockTransport, Response
    from openai import OpenAI

    transport_policy(p4_context)
    from agent.auxiliary_hooks import run_with_aux_hooks
    from agent.provider_attempt_context import ProviderAttemptStopped, provider_attempt_scope
    from agent.provider_attempt_transport import protect_transport

    limits.settings_path().write_text(
        'limits: {enabled: true, per_day: "3", timezone: UTC, on_limit: stop, '
        'free_local_route: {model: "qwen3-vl:8b", chat_endpoint: "http://127.0.0.1:11434/v1/chat/completions"}}\n'
    )
    entered, finish_first = Event(), Event()
    paid = "https://provider.invalid/v1/chat/completions"
    local = "http://127.0.0.1:11434/v1/chat/completions"
    calls = []

    def network(request):
        calls.append(str(request.url))
        if str(request.url) == paid:
            entered.set()
            assert finish_first.wait(8)
        return Response(200, json={"usage": {"cost": "2", "is_byok": False}})

    def send(url, model, provider, *, direct=True, key="first-fixture"):
        with Client(transport=protect_transport(MockTransport(network), direct=direct)) as client:
            with provider_gate.quote_scope(lambda event: None if event["provider"] == "custom" else Decimal("2")):
                with provider_attempt_scope(provider=provider):
                    return client.post(url, headers={"Authorization": f"Bearer {key}"}, json={"model": model})

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(send, paid, "pay-model", "openrouter")
        try:
            assert entered.wait(8)
            with OpenAI(api_key="first-fixture", base_url="https://provider.invalid/v1",
                        http_client=Client(transport=protect_transport(MockTransport(network)))) as sdk:
                kwargs = {"model": "pay-model", "messages": []}

                def quote_auxiliary(event):
                    assert event["role"] == "title_generation"
                    return Decimal("2")

                with provider_gate.quote_scope(quote_auxiliary), pytest.raises(ProviderAttemptStopped) as stopped:
                    run_with_aux_hooks(lambda: sdk.chat.completions.create(**kwargs), aux_task="title_generation",
                                       metadata={}, client=sdk, kwargs=kwargs, provider="openrouter",
                                       model="pay-model", api_mode="chat_completions")
            assert "Дневной остаток $1" in stopped.value.public_message
            assert send(local, "qwen3-vl:8b", "custom").status_code == 200
            for url, model, direct in [(local, "different-model", True), (local, "qwen3-vl:8b", False),
                                       (local.replace("11434", "8000"), "qwen3-vl:8b", True)]:
                with pytest.raises(ProviderAttemptStopped):
                    send(url, model, "custom", direct=direct)
        finally:
            finish_first.set()
        assert first.result().status_code == 200
    with pytest.raises(ProviderAttemptStopped) as stopped:
        send("https://other.invalid/v1/chat/completions", "different-model", "alternate-provider", key="rotated-fixture")
    assert "Дневной остаток $1" in stopped.value.public_message
    assert calls == [paid, local]
    window = task_budget.Ledger().periods()[0]
    assert window.charged == Decimal("2") and window.held == 0
