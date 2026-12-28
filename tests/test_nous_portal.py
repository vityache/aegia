"""Nous Portal under the owner's ceiling, and the local door of a Grok plan."""

import asyncio
from contextlib import asynccontextmanager
from decimal import Decimal
import json
from pathlib import Path
import sys

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
import pytest

from aegia_plugin.core import budget_adapter, device_sign_in, limits, nous_route, openrouter_route, spend, task_budget

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "stand"))
import fake_nous  # noqa: E402

MODEL = "anthropic/claude-sonnet-5.6"
PRICE = (Decimal("1.8") * 1000 + 9 * 100) / 1_000_000  # the stub's thousand and hundred tokens


def row(**changes):
    return {**fake_nous.catalog()[0], **changes}


# --- Prices


@pytest.mark.parametrize("text", ["hola", "привет", "こんにちは"])
def test_the_bound_covers_the_usual_price_not_the_sale(text):
    found = nous_route.route(row(), zdr=False)
    outbound, upper = found.prepare({"model": MODEL, "messages": [{"role": "user", "content": text}], "max_tokens": 1000, "stream": True,
                                     "provider": {"only": ["x"]}, "tags": ["mine"]})
    assert upper >= Decimal("0.01")  # a thousand tokens at the price before the sale
    assert outbound["provider"] == {"data_collection": "deny"} and outbound["tags"] != ["mine"]
    assert outbound["stream_options"] == {"include_usage": True} and "plugins" not in outbound


def test_a_conversation_keeps_its_machine_and_another_gets_its_own():
    found = nous_route.route(row(), zdr=True)

    def session(*texts):
        body = {"model": MODEL, "messages": [{"role": "user", "content": text} for text in texts]}
        return found.prepare(body)[0]["session_id"]

    assert session("uno", "dos") == session("uno", "dos", "tres") != session("otro", "dos")


def test_the_bill_counts_the_cache_and_prefers_the_stated_sum():
    found = nous_route.route(row(pricing={"prompt": "0.000002", "completion": "0.00001", "input_cache_read": "0.0000002"}), zdr=False)
    usage = {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 900}}
    assert found.bill(usage, None) == Decimal("0.00138")
    assert found.bill({**usage, "cost": Decimal("0.002")}, None) == Decimal("0.002")
    assert found.bill({**usage, "cost": 0}, None) == Decimal("0.00138")  # a zero is no proof that nothing was taken
    assert found.bill(None, None) is None and found.bill({"completion_tokens": 3}, None) is None


@pytest.mark.parametrize("changes", [
    {"pricing": {"prompt": "-1", "completion": "1"}}, {"pricing": {"prompt": "0.1"}}, {"pricing": None}, {"supported_parameters": ["tools"]},
    {"context_length": None}, {"endpoints": ["/api/v1/embeddings"]}])
def test_a_model_with_an_unclear_price_is_not_offered(changes):
    assert nous_route.route(row(**changes), zdr=False) is None


# --- The adapter


def live(test):
    def run(tmp_path, monkeypatch):
        for name in ("HERMES_PORTAL_BASE_URL", "NOUS_INFERENCE_BASE_URL"):
            monkeypatch.setenv(name, "")
        limits.settings_path().write_text('limits: {enabled: true, timezone: UTC, per_day: "1", on_limit: stop, zdr: false}\n')
        asyncio.run(test())
    run.__name__ = test.__name__
    return run


async def signed(check):
    for _ in range(500):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen")


@asynccontextmanager
async def door():
    nous, app = fake_nous.Nous(), web.Application()
    app.add_routes(nous.routes())
    async with TestServer(app, host="127.0.0.1") as outside:
        base = nous_route.rehearse(f"http://127.0.0.1:{outside.port}")
        entrance = device_sign_in.SignIn("nous")
        await entrance.link()
        assert entrance.code == "ABCD-1234"
        await signed(lambda: entrance.signed_in)

        async def fetch(_path):
            return fake_nous.catalog()

        prices = nous_route.Catalog(fetch, limits.settings)
        await prices.refresh()
        app = budget_adapter.build_app(
            base + "/chat/completions", "local", prices.route, contract=openrouter_route.NOUS, listing=prices.listing,
            main_model=lambda: MODEL, service="Nous Portal", account_key=device_sign_in.nous_key,
            signed_out=device_sign_in.refusal("nous", 5555))
        app.add_routes(device_sign_in.routes("nous"))
        async with TestServer(app, host="127.0.0.1") as server, ClientSession(base_url=f"http://127.0.0.1:{server.port}") as client:
            async def ask(path="/llm/v1/chat/completions", key="local", **body):
                async with client.post(path, headers={"Authorization": f"Bearer {key}"}, json={
                        "model": MODEL, "messages": [{"role": "user", "content": "hola"}], "max_tokens": 1000, "stream": True, **body}) as answer:
                    return answer.status, await answer.text()
            yield nous, client, ask


def spent():
    day = task_budget.Ledger().periods()[0]
    return day.limit - day.remaining


@live
async def test_every_answer_is_paid_from_the_ceiling_and_named_in_the_report():
    async with door() as (nous, client, ask):
        assert (await ask(key="guess"))[0] == 401 and not nous.asked
        assert "[DONE]" in (await ask())[1]
        assert (await ask("/llm/task/compression/v1/chat/completions", stream=False))[0] == 200
        assert spent() == 2 * PRICE
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        lines = spend.collect(now - timedelta(hours=1), now + timedelta(hours=1))
        assert {(line.provider, line.task) for line in lines} == {("nous", ""), ("nous", "compression")}
        assert (await ask(model="nousresearch/hermes-5"))[0] == 400 and len(nous.asked) == 2


@live
async def test_an_answer_that_broke_off_counts_as_its_bound():
    async with door() as (nous, client, ask):
        nous.changes["cut"] = True
        await ask()
        assert spent() >= Decimal("0.01")  # no receipt will come later, so the ceiling closes early and never late


@live
async def test_a_refused_request_costs_nothing_and_says_what_to_do():
    async with door() as (nous, client, ask):
        nous.changes["status"] = 402
        status, text = await ask()
        assert status == 400 and nous_route.BILLING in text and spent() == 0
        nous.changes["status"] = 429
        assert (await ask())[0] == 429 and spent() == 0


@live
async def test_the_ceiling_stops_before_the_request_leaves():
    async with door() as (nous, client, ask):
        limits.settings_path().write_text('limits: {enabled: true, timezone: UTC, per_day: "0.001", on_limit: stop, zdr: false}\n')
        assert (await ask())[0] == 400 and not nous.asked


@live
async def test_a_stale_key_is_renewed_once_and_an_ended_sign_in_leads_to_the_page():
    async with door() as (nous, client, ask):
        nous.access = "another"  # the Portal forgot the key before its time
        assert "[DONE]" in (await ask())[1] and nous.refreshed == 1 and spent() == PRICE
        nous.access, nous.changes["ended"] = "another", True
        status, text = await ask()
        assert status == 400 and "http://127.0.0.1:5555/sign-in" in text and spent() == PRICE
        health = await (await client.get("/health")).json()
        assert health["paid_ready"] is False and "/sign-in" in health["refusal"]
        nous.changes.clear()
        async with client.get("/sign-in", allow_redirects=False) as answer:
            assert answer.status == 303 and answer.headers["Location"].endswith("/device?user_code=ABCD-1234")
        await signed(lambda: device_sign_in.SignIn("nous").signed_in)
        assert "[DONE]" in (await ask())[1]


# --- The door of a Grok plan


def test_the_grok_door_tells_whether_the_sign_in_is_alive(monkeypatch):
    alive = False
    monkeypatch.setattr(device_sign_in.SignIn, "signed_in", property(lambda self: alive))

    async def run():
        nonlocal alive
        async with TestServer(device_sign_in.door("grok", 5555), host="127.0.0.1") as server:
            async with ClientSession(base_url=f"http://127.0.0.1:{server.port}") as client:
                seen = await (await client.get("/health")).json()
                assert seen["ready"] and not seen["paid_ready"] and "http://127.0.0.1:5555/sign-in" in seen["refusal"]
                assert (await client.get("/health/paid")).status == 503
                alive = True
                assert "refusal" not in await (await client.get("/health")).json()
                assert (await client.get("/health/paid")).status == 200
    asyncio.run(run())


def test_the_owner_learns_in_the_chat_that_the_grok_sign_in_ended(monkeypatch):
    from aegia_plugin.core import pilot_budget
    from hermes_cli.config import get_config_path

    monkeypatch.setattr(device_sign_in.SignIn, "signed_in", property(lambda self: False))

    async def run():
        async with TestServer(device_sign_in.door("grok", 5555), host="127.0.0.1") as server:
            get_config_path().write_text(json.dumps({"model": {"provider": "xai-oauth", "default": "grok-4.7"}}))
            settings = {"calendar_transport": True, "plan": "grok", "door": server.port}
            assert "http://127.0.0.1:5555/sign-in" in await pilot_budget.unavailable(settings)
    asyncio.run(run())


@pytest.mark.parametrize("status, admitted", [(200, True), (403, False), (429, True)])
def test_only_a_plain_refusal_means_that_the_plan_does_not_fit(monkeypatch, status, admitted):
    from hermes_cli import auth

    async def answer(request):
        body = await request.json()
        assert request.headers["Authorization"] == "Bearer token" and body["store"] is False and body["model"] == "grok-4.7"
        return web.Response(status=status)

    async def run():
        app = web.Application()
        app.router.add_post("/v1/responses", answer)
        async with TestServer(app, host="127.0.0.1") as server:
            monkeypatch.setattr(auth, "resolve_xai_oauth_runtime_credentials",
                                lambda: {"api_key": "token", "base_url": f"http://127.0.0.1:{server.port}/v1"})
            assert await device_sign_in.grok_admits("grok-4.7") is admitted
    asyncio.run(run())


def test_a_grok_plan_is_reported_without_invented_dollars(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from aegia_plugin.core import pilot, spend_prices

    monkeypatch.delenv("AEGIA_BUDGET_SOURCE", raising=False)
    monkeypatch.setattr(spend_prices, "catalog_estimate", lambda *_: Decimal("5"))
    monkeypatch.setattr(pilot, "config", lambda: {"plan": "grok"})
    now = datetime.now(timezone.utc)
    spend.post_api_request(started_at=now.timestamp() - 1, ended_at=now.timestamp(), api_request_id="r1", provider="xai-oauth",
                           model="grok-4.7", usage={"prompt_tokens": 1000, "output_tokens": 100})
    line, = spend.collect(now - timedelta(hours=1), now + timedelta(hours=1))
    assert (line.provider, line.calls, line.estimated, line.unpriced) == ("Grok", 1, Decimal(0), 0)


@pytest.mark.parametrize("plan, name", [("grok", "Grok"), ("chatgpt", "ChatGPT"), ("zai", "Z.ai")])
def test_she_knows_whose_plan_she_works_on(monkeypatch, plan, name):
    from aegia_plugin.core import about, pilot, plans

    monkeypatch.setattr(pilot, "config", lambda: {"plan": plan})
    assert name in about._money() and plans.PLANS[plan].page in about._money()
