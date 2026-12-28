"""A ChatGPT plan as the model: who signs in, what leaves the computer, what the owner reads when it ends."""

import asyncio
from contextlib import asynccontextmanager
from decimal import Decimal
import json
from pathlib import Path
import stat
import sys
import time

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
import pytest

from aegia_plugin.core import chatgpt, plan_adapter, spend

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "stand"))
import fake_openai  # noqa: E402

LIMIT = "subscription_sharing_usage_limit_exceeded"


@asynccontextmanager
async def outside(path):
    """OpenAI's stand-in and an account that has not signed in yet."""
    openai, app = fake_openai.OpenAI(), web.Application()
    app.add_routes(openai.routes())
    async with TestServer(app, host="127.0.0.1") as server:
        base = f"http://127.0.0.1:{server.port}"
        yield openai, chatgpt.Account(path, auth=base, api=base + "/openai/v1")


async def visit(account, port=5555):
    """The owner's browser: goes to OpenAI and comes back with its answer."""
    async with ClientSession() as browser:
        async with browser.get(account.link(port), allow_redirects=False) as answer:
            from yarl import URL
            back = URL(answer.headers["Location"])
    assert (back.host, back.port, back.path) == ("127.0.0.1", port, chatgpt.CALLBACK)
    return dict(back.query)


def live(test):
    def run(tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        asyncio.run(test(tmp_path))
    run.__name__ = test.__name__
    return run


@live
async def test_signing_in_needs_no_key_and_is_kept_private(tmp_path):
    path = tmp_path / ".secrets" / "chatgpt.json"
    async with outside(path) as (openai, account):
        assert not account.signed_in
        await account.back(await visit(account))
        assert account.signed_in and account.saved["email"] == "ana@example.com" and account.saved["client_id"] == fake_openai.CLIENT
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert [row["id"] for row in await account.models()] == ["gpt-6.2-sol", "gpt-6.3-astra"]
        host = account.saved["host"]
        again = chatgpt.Account(path, auth=account.auth, api=account.api)
        await again.back(await visit(again, 5556))  # the stand checks that the registration is reused
        assert again.saved["host"] == host


@live
async def test_only_the_answer_to_our_own_question_is_taken(tmp_path):
    async with outside(tmp_path / "c.json") as (openai, account):
        for spoil in ({"state": "guess"}, {"client_id": "dynamic_agent_client"}, {"code": "guess"}, {"code": ""}):
            with pytest.raises(chatgpt.NotSignedIn, match="failed"):
                await account.back({**await visit(account), **spoil})
        for changes, why in (({"nonce": "other"}, "failed"), ({"deny": True}, "declined"), ({"scope": "openid email"}, "no_plan")):
            openai.changes = changes
            with pytest.raises(chatgpt.NotSignedIn, match=why):
                await account.back(await visit(account))
            assert not account.signed_in
        openai.changes = {}
        await account.back(await visit(account))
        with pytest.raises(chatgpt.NotSignedIn):
            await account.back({"state": "", "code": "code-1"})
        assert account.signed_in


@live
async def test_the_sign_in_is_renewed_once_and_survives_a_restart(tmp_path):
    async with outside(tmp_path / "c.json") as (openai, account):
        await account.back(await visit(account))
        account.saved["until"] = time.time() + 5
        tokens = await asyncio.gather(*(account.token() for _ in range(5)))
        assert openai.refreshed == 1 and set(tokens) == {openai.access}
        assert chatgpt.Account(account.path).saved["refresh_token"] == openai.refresh
        # Someone switched Aegia off in ChatGPT's settings.
        openai.refresh = "gone"
        with pytest.raises(chatgpt.SignedOut):
            await account.token(refused=openai.access)
        assert not chatgpt.Account(account.path).signed_in


def test_a_request_is_put_into_the_only_shape_a_plan_takes():
    body = {"model": "m", "instructions": "i", "temperature": 1, "max_output_tokens": 5, "user": "u", "store": True,
            "prompt_cache_key": "k", "reasoning": {"effort": "low"}, "tool_choice": {"type": "function", "name": "a"},
            "tools": [{"type": "function", "name": "a"}, {"type": "web_search"}, {"type": "image_generation"}],
            "input": [{"role": "system", "content": "s"}, {"type": "function_call", "name": "a", "call_id": "1", "arguments": "{}"}]}
    before = json.dumps(body)
    sent = chatgpt.prepare(body)
    assert json.dumps(body) == before and not set(sent) & set(chatgpt.UNSUPPORTED)
    assert sent["store"] is False and sent["stream"] is True and sent["prompt_cache_key"] == "k"
    assert [tool["type"] for tool in sent["tools"]] == ["web_search", "namespace"]
    assert sent["input"][0]["role"] == "developer" and sent["input"][1]["namespace"] == sent["tool_choice"]["namespace"] == "hermes"
    assert "tool_choice" not in chatgpt.prepare({"model": "m", "input": "hola", "tool_choice": "auto"})


@asynccontextmanager
async def door(tmp_path):
    async with outside(tmp_path / "c.json") as (openai, account):
        await account.back(await visit(account))
        async with TestServer(plan_adapter.build_app(account, "local", 5555, lambda: "gpt-6.2-sol"), host="127.0.0.1") as server:
            async with ClientSession(base_url=f"http://127.0.0.1:{server.port}") as client:
                async def ask(path="/llm/v1/responses", key="local", **body):
                    async with client.post(path, headers={"Authorization": f"Bearer {key}"}, json={
                            "model": "gpt-6.2-sol", "input": [{"role": "user", "content": "hola"}], "stream": True, **body}) as answer:
                        return answer.status, await answer.text()
                yield openai, account, client, ask


@live
async def test_answers_pass_through_and_cost_nothing_extra(tmp_path):
    async with door(tmp_path) as (openai, account, client, ask):
        assert (await ask(key="guess"))[0] == 401 and not openai.asked
        openai.choices.append({"text": "Привет " * 60_000})  # one event far longer than a network line
        status, text = await ask(temperature=0.5)
        assert status == 200 and text.count("response.completed") == 2 and "Привет" in text
        status, whole = await ask("/llm/task/compression/v1/responses", stream=False)
        assert json.loads(whole)["output"][0]["content"][0]["text"].startswith("Проверка")
        account.saved["access_token"] = "stale"  # refused once, renewed, repeated
        assert (await ask())[0] == 200 and openai.refreshed == 1
        await asyncio.sleep(0.1)  # the last attempt is noted after its answer has left
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        lines = spend.collect(now - timedelta(hours=1), now + timedelta(hours=1))
        assert {(line.provider, line.task) for line in lines} == {("ChatGPT", ""), ("ChatGPT", "compression")}
        assert sum(line.calls for line in lines) == 3 and all(line.estimated == Decimal(0) and not line.unpriced for line in lines)


@live
async def test_the_owner_reads_why_it_stopped_and_what_to_do(tmp_path):
    async with door(tmp_path) as (openai, account, client, ask):
        openai.changes = {"error": LIMIT}
        status, text = await ask()
        assert status == 400 and chatgpt.USAGE in text and "OpenAI says no" not in text
        openai.changes["late"] = True
        status, text = await ask()
        assert status == 200 and chatgpt.USAGE in text and "OpenAI says no" not in text
        openai.changes = {"error": "subscription_sharing_usage_unavailable"}
        assert (await ask())[0] == 503
        openai.changes, openai.refresh, account.saved["until"] = {}, "gone", 0
        status, text = await ask()
        assert status == 400 and "http://127.0.0.1:5555/chatgpt" in text
        async with client.get("/health") as answer:
            health = await answer.json()
        assert health["paid_ready"] is False and "/chatgpt" in health["refusal"]


@live
async def test_signing_in_again_accepts_only_the_same_account(tmp_path):
    async with door(tmp_path) as (openai, account, client, ask):
        openai.refresh = "gone"
        with pytest.raises(chatgpt.SignedOut):
            await account.token(refused=openai.access)
        openai.changes = {"sub": "stranger"}
        async with client.get("/chatgpt", allow_redirects=False) as answer:
            link = answer.headers["Location"]
        assert "ana@example.com" not in link
        for changes, inside in (({"sub": "stranger"}, False), ({}, True)):
            openai.changes = changes
            async with client.get(chatgpt.CALLBACK, params=await visit(account)) as answer:
                assert answer.status == 200
            assert account.signed_in is inside
        assert (await ask())[0] == 200
