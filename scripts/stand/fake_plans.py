"""The services with a key, as Hermes meets them by itself. Nothing leaves the computer."""

import json
import re
import time

from aiohttp import web

KEY = "stand-only-plan-key-nothing-real"
OTHERS = ("glm-5.3-flash", "glm-5.4", "glm-5.3", "glm-4.5-flash", "glm-5v-turbo", "kimi-k3", "minimax-m4", "gpt-6-luna", "deepseek-flash", "deepseek-v4-pro",
          "auto", "qwen4-max", "qwen3.8-flash", "qwen3-vl-plus")
MODELS = {"mistral-large-latest", "mistral-small-latest", *OTHERS}


class Plans:
    """``changes``: "status" of the chat, or "wallet" for a key without a plan."""

    def __init__(self, choices=None, event=None):
        self.choices, self.event = choices if choices is not None else [], event or (lambda **_: None)
        self.changes, self.asked = {}, []

    async def models(self, request):
        if request.headers.get("Authorization") != f"Bearer {KEY}":
            return web.json_response({"detail": "Invalid API Key"}, status=401)
        able = {"completion_chat": True, "function_calling": True}
        return web.json_response({"data": [
            {"id": "mistral-large-4-0", "aliases": ["mistral-large-latest"], "capabilities": able, "deprecation": None},
            {"id": "mistral-small-4-0", "aliases": ["mistral-small-latest"], "capabilities": able, "deprecation": None},
            {"id": "mistral-medium-3-5", "aliases": ["mistral-medium-latest"], "capabilities": able, "deprecation": "2026-10-31"},
            {"id": "mistral-ocr-latest", "capabilities": {"completion_chat": False}},
            *({"id": name} for name in OTHERS)]})

    async def chat(self, request):
        if request.headers.get("Authorization") != f"Bearer {KEY}":
            return web.json_response({"detail": "Invalid API Key"}, status=401)
        body = await request.json()
        self.asked.append(body)
        if self.changes.get("wallet"):
            return web.json_response({"error": {"code": "1113", "message": "Insufficient balance"}}, status=429)
        if status := self.changes.get("status"):
            return web.json_response({"error": {"message": "no"}}, status=status)
        wrong = [name for name in ("provider", "plugins", "session_id") if name in body]
        # Mistral takes only its own form of a call's number.
        numbers = [call["id"] for message in body["messages"] for call in message.get("tool_calls") or ()]
        wrong += [number for number in numbers if body["model"].startswith("mistral") and not re.fullmatch(r"[A-Za-z0-9]{9}", number)]
        if wrong or body["model"] not in MODELS:
            return web.json_response({"message": f"Unsupported: {wrong}"}, status=422)
        choice = self.choices.pop(0) if self.choices and ("name" not in self.choices[0] or body.get("tools")) else {}
        self.event(dir="model", method="chat.completions", model=body["model"], text=json.dumps(body, ensure_ascii=False))
        message = {"role": "assistant", "content": choice.get("text", "Проверка стенда завершена.")}
        if "name" in choice:
            message = {"role": "assistant", "content": "", "tool_calls": [{"index": 0, "id": f"Call{len(self.asked):05d}", "type": "function",
                       "function": {"name": choice["name"], "arguments": json.dumps(choice.get("args", {}))}}]}
        reason, usage = "tool_calls" if "name" in choice else "stop", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        base = {"id": f"plan-{len(self.asked)}", "model": body["model"], "created": int(time.time())}
        if not body.get("stream"):
            return web.json_response({**base, "object": "chat.completion", "usage": usage,
                                      "choices": [{"index": 0, "message": message, "finish_reason": reason}]})
        answer = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await answer.prepare(request)
        for chunk in ({"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}], "usage": usage}):
            await answer.write(f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', **chunk}, ensure_ascii=False)}\n\n".encode())
        await answer.write(b"data: [DONE]\n\n")
        await answer.write_eof()
        return answer

    def routes(self):
        return [web.get("/direct/v1/models", self.models), web.post("/direct/v1/chat/completions", self.chat)]
