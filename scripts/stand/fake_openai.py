"""OpenAI's sign-in and Responses API for a ChatGPT plan, as strict as its published rules. Nothing leaves the computer."""

import base64
from functools import cache
import hashlib
import json
import time

from aiohttp import web

CLIENT = "oaiapp_stand"
PLAN = "chatgpt.tokens.use.direct"
FORBIDDEN = {"background", "conversation", "max_output_tokens", "max_tool_calls", "metadata", "moderation", "multi_agent",
             "previous_response_id", "prompt", "prompt_cache_retention", "safety_identifier", "temperature", "top_logprobs",
             "top_p", "truncation", "user"}
MODELS = [{"slug": "gpt-6.2-sol", "display_name": "GPT-6.2 Sol", "visibility": "list", "context_window": 272000,
           "description": "Everyday work."},
          {"slug": "gpt-6.3-astra", "display_name": "GPT-6.3 Astra", "visibility": "list", "context_window": 272000,
           "description": "Hard problems."},
          {"slug": "secret", "display_name": "Hidden", "visibility": "hide"}]


@cache
def signer():
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class OpenAI:
    """``changes`` alters one answer: "sub", "scope", "nonce", "deny" or "error" (a Responses error code)."""

    def __init__(self, choices=None, event=None):
        self.choices, self.event = choices if choices is not None else [], event or (lambda **_: None)
        self.changes, self.codes, self.access, self.refresh, self.count = {}, {}, None, None, 0
        self.asked, self.refreshed = [], 0

    def base(self, request):
        return f"http://{request.host}"

    async def authorize(self, request):
        query = request.query
        assert query["client_id"] in ("dynamic_agent_client", CLIENT)
        assert ("agent_name_hint" in query) == (query["client_id"] == "dynamic_agent_client")
        assert query["ext_agent_host_id"].startswith("urn:uuid:") and query["code_challenge_method"] == "S256"
        assert query["redirect_uri"].startswith("http://127.0.0.1:") and query["redirect_uri"].endswith("/auth/callback")
        assert PLAN in query["scope"].split() and query["resource"] == "https://api.openai.com/v1"
        if self.changes.get("deny"):
            raise web.HTTPFound(f"{query['redirect_uri']}?error=access_denied&state={query['state']}")
        self.count += 1
        code = f"code-{self.count}"
        self.codes[code] = dict(query)
        raise web.HTTPFound(f"{query['redirect_uri']}?code={code}&state={query['state']}&client_id={CLIENT}")

    def _tokens(self, **more):
        self.count += 1
        self.access, self.refresh = f"stand-access-{self.count}", f"stand-refresh-{self.count}"
        return web.json_response({"access_token": self.access, "refresh_token": self.refresh, "token_type": "Bearer",
                                  "expires_in": self.changes.get("expires_in", 3600),
                                  "scope": self.changes.get("scope", f"openid profile email offline_access {PLAN}"), **more})

    async def token(self, request):
        import jwt

        form = await request.post()
        if form["client_id"] != CLIENT:
            return web.json_response({"error": "invalid_client"}, status=401)
        if form["grant_type"] == "refresh_token":
            self.refreshed += 1
            if form["refresh_token"] != self.refresh:
                return web.json_response({"error": {"code": "refresh_token_reused"}}, status=401)
            return self._tokens()
        asked = self.codes.pop(form["code"], None)
        digest = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        if not asked or asked["code_challenge"] != digest or asked["redirect_uri"] != form["redirect_uri"]:
            return web.json_response({"error": "invalid_grant"}, status=400)
        now = int(time.time())
        person = {"iss": self.base(request), "aud": CLIENT, "sub": self.changes.get("sub", "user-stand"), "iat": now,
                  "exp": now + 3600, "nonce": self.changes.get("nonce", asked["nonce"]), "email": "ana@example.com"}
        return self._tokens(id_token=jwt.encode(person, signer(), algorithm="RS256", headers={"kid": "stand"}))

    async def keys(self, _request):
        from jwt.algorithms import RSAAlgorithm

        return web.json_response({"keys": [{**json.loads(RSAAlgorithm.to_jwk(signer().public_key())), "kid": "stand",
                                            "use": "sig", "alg": "RS256"}]})

    def _known(self, request):
        return self.access and request.headers.get("Authorization") == f"Bearer {self.access}"

    async def models(self, request):
        return web.json_response({"models": MODELS}) if self._known(request) else web.json_response({"detail": "no"}, status=401)

    async def responses(self, request):
        if not self._known(request):
            return web.json_response({"detail": "no"}, status=401)
        body = await request.json()
        self.asked.append(body)
        wrong = sorted(FORBIDDEN & set(body))
        wrong += [] if body.get("store") is False and body.get("stream") is True and isinstance(body.get("input"), list) else ["store, stream or input"]
        wrong += [item["type"] for item in body.get("tools", []) if item["type"] not in ("namespace", "web_search")]
        wrong += ["system" for item in body["input"] if item.get("role") == "system"]
        wrong += ["namespace" for item in body["input"] if item.get("type") == "function_call" and item.get("namespace") != "hermes"]
        if wrong or body["model"] not in [row["slug"] for row in MODELS]:
            return web.json_response({"error": {"code": "subscription_sharing_unsupported_capability",
                                                "message": "Unsupported", "param": ", ".join(wrong)}}, status=400)
        if (code := self.changes.get("error")) and not self.changes.get("late"):
            status = {"subscription_sharing_usage_limit_exceeded": 429, "subscription_sharing_usage_unavailable": 503}.get(code, 403)
            return web.json_response({"error": {"code": code, "message": "OpenAI says no"}}, status=status)
        # A tool call is for the conversation itself: helper requests, sent at the same time, offer no tools.
        choice = self.choices.pop(0) if self.choices and ("name" not in self.choices[0] or body.get("tools")) else {}
        self.event(dir="model", method="responses", model=body["model"], text=json.dumps(body, ensure_ascii=False))
        self.count += 1
        base = {"id": f"resp_{self.count}", "object": "response", "model": body["model"], "created_at": int(time.time())}
        if "name" in choice:
            item = {"type": "function_call", "id": f"fc_{self.count}", "call_id": f"call_{self.count}", "namespace": "hermes",
                    "name": choice["name"], "arguments": json.dumps(choice.get("args", {})), "status": "completed"}
        else:
            item = {"type": "message", "id": f"msg_{self.count}", "role": "assistant", "status": "completed", "content": [
                {"type": "output_text", "text": choice.get("text", "Проверка стенда завершена."), "annotations": []}]}
        events = [{"type": "response.created", "response": {**base, "status": "in_progress", "output": []}},
                  {"type": "response.output_item.added", "output_index": 0, "item": {**item, "status": "in_progress", **(
                      {"content": []} if item["type"] == "message" else {"arguments": ""})}}]
        if item["type"] == "message":
            events.append({"type": "response.output_text.delta", "item_id": item["id"], "output_index": 0, "content_index": 0,
                           "delta": item["content"][0]["text"]})
        if self.changes.get("late"):
            events.append({"type": "response.failed", "response": {**base, "status": "failed", "error": {
                "code": self.changes["error"], "message": "OpenAI says no"}}})
        else:
            events += [{"type": "response.output_item.done", "output_index": 0, "item": item},
                       {"type": "response.completed", "response": {**base, "status": "completed", "output": None, "usage": {
                           "input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}}]
        answer = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await answer.prepare(request)
        for number, event in enumerate(events):
            await answer.write(f"event: {event['type']}\ndata: {json.dumps({**event, 'sequence_number': number}, ensure_ascii=False)}\n\n".encode())
        await answer.write_eof()
        return answer

    def routes(self):
        return [web.get("/api/accounts/authorize", self.authorize), web.post("/api/accounts/oauth/token", self.token),
                web.get("/.well-known/jwks.json", self.keys), web.get("/openai/v1/models", self.models),
                web.post("/openai/v1/responses", self.responses)]
