"""Nous Portal: sign-in by a short code, the open price list and strict chat. Nothing leaves the computer."""

import json
import os
from pathlib import Path
import time

from aiohttp import web

MODELS = [("anthropic/claude-sonnet-5.6", "0.0000018", "0.000009"), ("openai/gpt-6.3-astra", "0.0000072", "0.000036"),
          ("nousresearch/hermes-5", "0.0000001", "0.0000004")]


def catalog():
    """Fixture rows, or a saved real catalog to look at the page with."""
    if (saved := os.environ.get("AEGIA_STAND_CATALOG")) and (Path(saved) / "nous.json").exists():
        return json.loads((Path(saved) / "nous.json").read_text())["data"]
    return [{"id": name, "name": name.split("/")[1], "context_length": 1_000_000, "top_provider": {"max_completion_tokens": 64_000},
             "supported_parameters": ["tools", "tool_choice", "reasoning", "max_tokens"], "endpoints": ["/api/v1/chat/completions"],
             "pricing": {"prompt": prompt, "completion": completion, "original": {"prompt": "0.000002", "completion": "0.00001"}}}
            for name, prompt, completion in MODELS]


class Nous:
    """``changes`` alters one answer: "confirm" (an OAuth error, or None to keep waiting), "status" of the chat, "empty", "cut"."""

    def __init__(self, choices=None, event=None):
        self.choices, self.event = choices if choices is not None else [], event or (lambda **_: None)
        self.changes, self.access, self.refresh, self.count, self.asked, self.refreshed = {}, None, None, 0, [], 0

    async def code(self, request):
        form = await request.post()
        assert form["scope"] == "inference:invoke" and form["client_id"]
        self.count += 1
        page = f"http://{request.host}/device"
        return web.json_response({"device_code": f"device-{self.count}", "user_code": "ABCD-1234", "verification_uri": page,
                                  "verification_uri_complete": page + "?user_code=ABCD-1234", "expires_in": 600, "interval": 1})

    async def token(self, request):
        import jwt

        form = await request.post()
        if form["grant_type"] == "refresh_token":
            if request.headers.get("x-nous-refresh-token") != self.refresh or self.changes.get("ended"):
                return web.json_response({"error": "invalid_grant"}, status=400)
            self.refreshed += 1
        elif refused := self.changes.get("confirm"):
            return web.json_response({"error": refused}, status=400)
        else:
            assert form["device_code"] == f"device-{self.count}"
        self.count += 1
        now = int(time.time())
        self.access = jwt.encode({"sub": "user-stand", "scope": "inference:invoke", "iat": now, "exp": now + 3600, "n": self.count},
                                 "stand-only-secret-of-thirty-two-bytes", algorithm="HS256")
        self.refresh = f"stand-nous-refresh-{self.count}"
        return web.json_response({"access_token": self.access, "refresh_token": self.refresh, "token_type": "Bearer", "expires_in": 3600,
                                  "refresh_token_expires_in": 2_592_000, "scope": "inference:invoke",
                                  "inference_base_url": f"http://{request.host}/nous/v1"})

    def _known(self, request):
        return self.access and request.headers.get("Authorization") == f"Bearer {self.access}"

    async def account(self, request):
        if not self._known(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        paid = not self.changes.get("empty")
        return web.json_response({"user": {"email": "ana@example.com"}, "paid_service_access": {"allowed": paid, "paid_access": paid}})

    async def models(self, _request):
        return web.json_response({"data": catalog()})

    async def chat(self, request):
        if not self._known(request):
            return web.json_response({"error": {"message": "Unauthorized"}}, status=401)
        body = await request.json()
        self.asked.append(body)
        wrong = sorted(set(body["provider"]) - {"data_collection", "zdr"}) + [name for name in ("plugins", "models") if name in body]
        if wrong or not body.get("tags") or body["model"] not in [row[0] for row in MODELS]:
            return web.json_response({"error": {"message": f"Unsupported: {wrong}"}}, status=400)
        if status := self.changes.get("status"):
            return web.json_response({"error": {"message": "no"}}, status=status)
        choice = self.choices.pop(0) if self.choices and ("name" not in self.choices[0] or body.get("tools")) else {}
        self.event(dir="model", method="chat.completions", model=body["model"], text=json.dumps(body, ensure_ascii=False))
        self.count += 1
        message = {"role": "assistant", "content": choice.get("text", "Проверка стенда завершена.")}
        if "name" in choice:
            message = {"role": "assistant", "content": None, "tool_calls": [{"index": 0, "id": f"call_{self.count}", "type": "function",
                       "function": {"name": choice["name"], "arguments": json.dumps(choice.get("args", {}))}}]}
        reason = "tool_calls" if "name" in choice else "stop"
        usage = {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100, "prompt_tokens_details": {"cached_tokens": 0}}
        base = {"id": f"nous-{self.count}", "model": body["model"], "created": int(time.time())}
        if not body.get("stream"):
            return web.json_response({**base, "object": "chat.completion", "usage": usage,
                                      "choices": [{"index": 0, "message": message, "finish_reason": reason}]})
        assert body["stream_options"] == {"include_usage": True}
        answer = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await answer.prepare(request)
        chunks = [{"choices": [{"index": 0, "delta": message, "finish_reason": None}]}]
        if not self.changes.get("cut"):
            chunks += [{"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}, {"choices": [], "usage": usage}]
        for chunk in chunks:
            await answer.write(f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', **chunk}, ensure_ascii=False)}\n\n".encode())
        if not self.changes.get("cut"):
            await answer.write(b"data: [DONE]\n\n")
        await answer.write_eof()
        return answer

    async def device(self, _request):
        return web.Response(text="Confirmed")

    def routes(self):
        return [web.post("/api/oauth/device/code", self.code), web.post("/api/oauth/token", self.token), web.get("/device", self.device),
                web.get("/api/oauth/account", self.account), web.get("/nous/v1/models", self.models),
                web.post("/nous/v1/chat/completions", self.chat)]
