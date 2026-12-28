"""Physical streaming attempts and crash-safe spend projection."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from contextlib import closing
import sqlite3

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from aegia_plugin.core import (adapter_receipts, budget_adapter, calendar_budget, limits, openrouter_route,
                               provider_gate, spend, task_budget)

from test_openrouter_route import MODEL, served

HOLD = Decimal("0.22528")


def policy():
    limits.settings_path().write_text('limits: {enabled: true, timezone: UTC, per_day: "3", on_limit: stop}\n')
    return limits.settings()


def test_attested_unknown_carries_whole_hold_and_reconciles_using_attempt_id():
    config = policy()
    ledger = task_budget.Ledger()
    member = provider_gate.reserve_profile_attempt(ledger, config, 'bounded', HOLD, role='main', adapter_contract=openrouter_route.CONTRACT)
    adapter_receipts.reconcile(ledger, recover=True)
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    with closing(sqlite3.connect(ledger.path)) as db:
        day, = calendar_budget.collect(db, config, tomorrow)
        assert (day.held, day.remaining, day.unknown) == (HOLD, Decimal('2.77472'), 1)
    with pytest.raises(task_budget.BudgetDenied, match='calendar_day_limit'):
        provider_gate.reserve_profile_attempt(ledger, config, 'too_much', Decimal('2.8'), role='title_generation')
    shadow = task_budget.Ledger()
    provider_gate.reserve_profile_attempt(shadow, config, 'independent', Decimal('2.70'), role='title_generation')
    assert shadow.periods()[0].remaining == Decimal('0.07472')
    shadow.settle(member, 'bounded', Decimal('0.03'))
    shadow.settle(member, 'bounded', Decimal('0.030'))
    with pytest.raises(task_budget.BudgetError, match='conflicting_invoice'):
        shadow.settle(member, 'bounded', Decimal('0.04'))
    adapter_receipts.reconcile(shadow, recover=True)
    adapter_receipts.reconcile(shadow)
    with closing(sqlite3.connect(spend.path())) as db:
        assert db.execute('SELECT ident,charged,billing_incomplete FROM attempts').fetchall() == [('bounded', '0.03', 0)]
    assert shadow.periods()[0].remaining == Decimal('0.27')


def test_late_receipt_upgrades_existing_legacy_start_time():
    config, contract = policy(), "ionstream-text-single-completion-v1"
    ledger = task_budget.Ledger()
    member = provider_gate.reserve_profile_attempt(ledger, config, "legacy", HOLD, role="main", adapter_contract=contract)
    ledger.settle(member, "legacy", None)
    original_timestamp = datetime.now(timezone.utc).timestamp() - .02
    spend.record(spend.Attempt(ident="legacy", at=original_timestamp, kind="api", task="",
                               model=openrouter_route.LEGACY[contract], provider="openrouter", billing_incomplete=True))
    ledger.settle(member, "legacy", Decimal(".04"))
    adapter_receipts.reconcile(ledger)
    adapter_receipts.reconcile(ledger, recover=True)
    with closing(sqlite3.connect(spend.path())) as db:
        assert db.execute("SELECT at,charged,billing_incomplete FROM attempts").fetchall() == [
            (original_timestamp, "0.04", 0),
        ]


@pytest.mark.parametrize('drop_client', [False, True])
@pytest.mark.asyncio
async def test_usage_survives_sse_without_done(drop_client):
    policy()
    requests = []
    release_receipt = asyncio.Event()
    upstream_done = asyncio.Event()

    async def upstream(request):
        requests.append(await request.json())
        response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
        await response.prepare(request)
        await response.write(b'data: {"provider":"Vendor","choices":[]}\n\n')
        await release_receipt.wait()
        receipt = b'data: {"usage":{"cost":0.01,"is_byok":false},"choices":[]}\n\n'
        await response.write(receipt + receipt)
        upstream_done.set()
        return response

    provider = web.Application()
    provider.router.add_post('/completions', upstream)
    async with TestServer(provider) as endpoint:
        app = budget_adapter.build_app(str(endpoint.make_url('/completions')), 'synthetic', served())
        # Exercise the cancellation path as well as a plain disconnect during write.
        async with TestClient(TestServer(app, handler_cancellation=drop_client)) as client:
            response = await client.post('/llm/v1/chat/completions', headers={'Authorization': 'Bearer synthetic'},
                                         json={'model': MODEL, 'stream': True,
                                               'messages': [{'role': 'user', 'content': 'Fixture'}]})
            assert b'Vendor' in await response.content.readline()
            if drop_client:
                response.close()
                await asyncio.sleep(.05)
            release_receipt.set()
            await asyncio.wait_for(upstream_done.wait(), 3)
            if not drop_client:
                await response.read()
            for _ in range(50):
                day, = task_budget.Ledger().periods()
                if day.charged:
                    break
                await asyncio.sleep(.02)
            assert (day.charged, day.held, day.unknown) == (Decimal('0.01'), Decimal('0'), 0)
    assert len(requests) == 1
    assert requests[0]['provider']['allow_fallbacks'] is False
    with closing(sqlite3.connect(spend.path())) as db:
        assert db.execute('SELECT charged,billing_incomplete FROM attempts').fetchall() == [('0.01', 0)]


@pytest.mark.asyncio
async def test_local_health_stays_ready_while_catalog_blocks_main_and_auxiliary():
    policy()

    app = budget_adapter.build_app("http://127.0.0.1:1", "synthetic", served(None), main_model=lambda: MODEL)
    async with TestClient(TestServer(app)) as client:
        async with client.get("/health") as response:
            assert response.status == 200 and await response.json() == {"ready": True, "paid_ready": False}
        async with client.get("/health/paid") as response:
            assert response.status == 503
        body = {"model": MODEL, "messages": [{"role": "user", "content": "Fixture"}]}
        for route in ("/llm/v1/chat/completions", "/llm/task/title_generation/v1/chat/completions"):
            async with client.post(route, json=body, headers={"Authorization": "Bearer synthetic"}) as response:
                assert response.status == 400
                assert (await response.json())["error"]["code"] == "catalog_unverified"
    assert not task_budget.path().exists()


def interrupted(ledger, config, ident, generation=None, refused=False, *, minutes_ago=0):
    member = provider_gate.reserve_profile_attempt(
        ledger, config, ident, HOLD, role="main",
        adapter_contract=openrouter_route.CONTRACT)
    if generation:
        ledger.note_generation(ident, generation, refused=refused)
    ledger.settle(member, ident, None)
    if minutes_ago:
        at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        with closing(sqlite3.connect(ledger.path)) as db, db:
            db.execute("UPDATE attempts SET admitted_at=? WHERE id=?", (at.isoformat(), ident))


@pytest.mark.parametrize("contract", openrouter_route.CONTRACTS)
def test_an_interrupted_answer_never_blocks_the_next_request(contract):
    config, ledger = policy(), task_budget.Ledger()
    for index in range(2):
        member = provider_gate.reserve_profile_attempt(
            ledger, config, f"stopped-{index}", HOLD, role="main", adapter_contract=contract)
        ledger.settle(member, f"stopped-{index}", None)
    day, = ledger.periods()
    assert (day.unknown, day.held, day.remaining) == (2, 2 * HOLD, 3 - 2 * HOLD)


@pytest.mark.asyncio
async def test_receipts_release_only_what_the_provider_proves():
    config, ledger = policy(), task_budget.Ledger()
    interrupted(ledger, config, "stopped", "gen-stopped")
    interrupted(ledger, config, "refused", "gen-refused", True, minutes_ago=2)
    interrupted(ledger, config, "refused-now", "gen-refused-now", True)
    interrupted(ledger, config, "lost", "gen-lost", minutes_ago=30)
    interrupted(ledger, config, "anonymous")

    async def lookup(generation):
        return Decimal("0.0000258") if generation == "gen-stopped" else adapter_receipts.MISSING

    assert await adapter_receipts.collect(ledger, lookup) == 2
    assert await adapter_receipts.collect(ledger, lookup) == 0
    day, = ledger.periods()
    # A fresh refusal, a lost receipt and an unnumbered attempt keep their full hold.
    assert (day.charged, day.unknown, day.held) == (Decimal("0.0000258"), 3, 3 * HOLD)
    with closing(sqlite3.connect(spend.path())) as db:
        rows = dict(db.execute("SELECT ident,charged FROM attempts"))
    assert rows == {"stopped": "0.0000258", "refused": "0", "refused-now": None, "lost": None, "anonymous": None}


def test_a_receipt_must_name_this_generation_and_a_plain_charge():
    data = {"id": "gen-1", "is_byok": False, "total_cost": Decimal("0.02")}
    assert adapter_receipts.amount({"data": data}, "gen-1") == Decimal("0.02")
    assert adapter_receipts.amount({"data": dict(data, total_cost=0)}, "gen-1") == 0
    for wrong in ({"id": "gen-2"}, {"is_byok": True}, {"is_byok": None}, {"total_cost": None},
                  {"total_cost": Decimal("-1")}, {"total_cost": Decimal("NaN")}, {"total_cost": True}):
        assert adapter_receipts.amount({"data": dict(data, **wrong)}, "gen-1") is None


@pytest.mark.asyncio
async def test_a_stopped_stream_is_priced_by_receipt_and_the_next_request_passes(monkeypatch):
    monkeypatch.setattr(budget_adapter, "RECEIPT_DRAIN_SECONDS", .05)
    monkeypatch.setattr(budget_adapter, "RECEIPT_POLL_SECONDS", .05)
    policy()
    asked = []

    async def upstream(request):
        asked.append(await request.json())
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream",
                                               "X-Generation-Id": f"gen-{len(asked)}"})
        await response.prepare(request)
        await response.write(b'data: {"provider":"Vendor","choices":[]}\n\n')
        if len(asked) == 1:
            await asyncio.sleep(30)
        await response.write(b'data: {"usage":{"cost":0.01,"is_byok":false},"choices":[]}\n\ndata: [DONE]\n\n')
        return response

    async def lookup(generation):
        return Decimal("0.0002") if generation == "gen-1" else adapter_receipts.MISSING

    provider = web.Application()
    provider.router.add_post("/completions", upstream)
    async with TestServer(provider) as endpoint:
        app = budget_adapter.build_app(str(endpoint.make_url("/completions")), "synthetic", served(), receipt_lookup=lookup)
        async with TestClient(TestServer(app, handler_cancellation=True)) as client:
            async def ask():
                return await client.post("/llm/v1/chat/completions", headers={"Authorization": "Bearer synthetic"},
                                         json={"model": MODEL, "stream": True,
                                               "messages": [{"role": "user", "content": "Fixture"}]})
            response = await ask()
            await response.content.readline()
            response.close()
            for _ in range(100):
                day, = task_budget.Ledger().periods()
                if day.charged:
                    break
                await asyncio.sleep(.02)
            assert (day.charged, day.held, day.unknown) == (Decimal("0.0002"), 0, 0)
            response = await ask()
            assert response.status == 200 and b"[DONE]" in await response.read()
    assert len(asked) == 2


def test_the_report_names_the_model_that_was_paid_and_reads_old_rows():
    config, ledger = policy(), task_budget.Ledger()
    old, dear = "openrouter-zdr-text-single-completion-v2", "anthropic/claude-sonnet-5.6"
    for ident, contract, model in (("old", old, None), ("new", openrouter_route.CONTRACT, dear)):
        member = provider_gate.reserve_profile_attempt(ledger, config, ident, HOLD, role="main",
                                                       adapter_contract=contract, model=model)
        ledger.settle(member, ident, Decimal("0.01"))
    adapter_receipts.reconcile(ledger)
    with closing(sqlite3.connect(spend.path())) as db:
        assert dict(db.execute("SELECT ident,model FROM attempts")) == {"old": openrouter_route.LEGACY[old], "new": dear}
