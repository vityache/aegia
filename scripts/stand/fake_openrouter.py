"""OpenRouter's catalog, key and sign-in for a rehearsal of the installation. Chat answers come from fake_bot_api."""

import json
import os
from pathlib import Path

from aiohttp import web

from endpoints import ENDPOINTS

KEY = "sk-or-stand-only-key-nothing-real"
RATINGS = {"anthropic/claude-sonnet-5.6": 59, "openai/gpt-6.3-astra": 61}


def catalog():
    """Fixture rows, or a saved real catalog to look at the page with."""
    if saved := os.environ.get("AEGIA_STAND_CATALOG"):
        return tuple(json.loads((Path(saved) / name).read_text())["data"] for name in ("models.json", "zdr.json"))
    return [{"id": row["model_id"], "name": row["model_id"].split("/")[1], "context_length": row["context_length"],
             "supported_parameters": row["supported_parameters"], "pricing": row["pricing"],
             "architecture": {"input_modalities": ["text", "image"] if row["model_id"].startswith("openai/") else ["text"]},
             "benchmarks": {"artificial_analysis": {"intelligence_index": RATINGS[row["model_id"]]}}}
            for row in ENDPOINTS], ENDPOINTS


def routes():
    codes = {}

    def data(value):
        async def handler(request):
            if request.headers.get("Authorization") != f"Bearer {KEY}":
                return web.json_response({"error": {"code": 401}}, status=401)
            return web.json_response({"data": value(request)})
        return handler

    async def sign_in(request):
        codes["stand-code"] = request.query["code_challenge"]
        raise web.HTTPFound(request.query["callback_url"] + "?code=stand-code")

    async def exchange(request):
        import base64
        import hashlib

        body = await request.json()
        digest = base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        if codes.pop(body["code"], None) != digest:
            return web.json_response({}, status=403)
        return web.json_response({"key": KEY})

    def endpoints(request):
        wanted = "/".join((request.match_info["author"], request.match_info["slug"]))
        return {"endpoints": [row for row in catalog()[1] if row["model_id"] == wanted]}

    async def open_list(_request):
        return web.json_response({"data": catalog()[0]})

    async def pair(request):
        return web.json_response({"pairing_id": "p1", "poll_token": "stand-poll", "suggested_username": "ana_bot",
                                  "deep_link": "https://t.me/newbot/stand"}, status=201)

    async def paired(request):
        assert request.headers["Authorization"] == "Bearer stand-poll"
        return web.json_response({"status": "ready", "bot_username": "ana_bot", "token": "1234567:AAEstandonlystandonlystandonlystand0"})

    return [web.post("/v1/telegram/pairings", pair), web.get("/v1/telegram/pairings/p1", paired),
            web.get("/llm/v1/models", open_list), web.get("/llm/v1/models/user", data(lambda _: catalog()[0])), web.get("/llm/v1/endpoints/zdr", data(lambda _: catalog()[1])),
            web.get("/llm/v1/models/{author}/{slug}/endpoints", data(endpoints)),
            web.get("/llm/v1/key", data(lambda _: {"is_free_tier": False, "limit_remaining": None})),
            web.get("/stand-auth", sign_in), web.post("/llm/v1/auth/keys", exchange)]
