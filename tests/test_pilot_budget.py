"""Explain a closed paid route before the turn, without touching a free local one."""

from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from aegia_plugin.core import pilot_budget


@pytest.mark.asyncio
async def test_loopback_local_override_survives_paid_outage():
    local = {"model": "qwen3-vl:8b", "base_url": "http://127.0.0.1:11434/v1"}
    gateway = SimpleNamespace(_session_model_override=lambda key: local if key == "active" else None)
    store = SimpleNamespace(get_model_override=lambda key: local if key == "restored" else {
        "model": "qwen3-vl:8b", "base_url": "https://provider.invalid/v1",
    })

    async def free(key, store=store):
        return pilot_budget.is_local(await pilot_budget.session_override(key, gateway, store))
    assert await free("active") and await free("restored")
    assert not await free("remote") and not await free("unset", None)
    # The paid adapter is local too, yet its models cost money.
    local.update(base_url="http://127.0.0.1:8788/llm/v1", model="anthropic/claude-sonnet-5.6")
    assert not await free("active")


@pytest.mark.asyncio
async def test_the_refusal_is_about_the_model_of_this_conversation(monkeypatch):
    asked, answer = [], {}

    async def health(request):
        asked.append(request.query["model"])
        return web.json_response({"ready": True, "paid_ready": True, **answer})

    app = web.Application()
    app.router.add_get("/health", health)
    async with TestServer(app) as server:
        address = f"http://127.0.0.1:{server.port}/llm/v1"
        monkeypatch.setattr(pilot_budget, "load_config_readonly",
                            lambda: {"model": {"default": "vendor/main", "base_url": address}})
        monkeypatch.setattr(pilot_budget, "_calendar_denial", lambda least: f"least {least}" if least else None)
        settings = {"calendar_transport": True}
        assert await pilot_budget.unavailable(settings) is None
        answer.update(paid_ready=False, refusal="Дороже предела")
        assert await pilot_budget.unavailable(settings, {"model": "vendor/dear", "base_url": address}) == "Дороже предела"
        answer.update(paid_ready=True, least="0.4")
        assert await pilot_budget.unavailable(settings) == "least 0.4"
        assert await pilot_budget.unavailable({}) is None
        assert await pilot_budget.unavailable(settings, {"model": "x", "base_url": "https://provider.invalid/v1"}) is None
    assert asked == ["vendor/main", "vendor/dear", "vendor/main"]
