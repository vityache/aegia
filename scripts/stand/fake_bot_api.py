"""Local stand-in for the Telegram Bot API.

The real gateway (real python-telegram-bot, real adapter, real agent) is
pointed at this server through ``ApplicationBuilder.base_url``; only the
Telegram network is replaced. The owner's messages, documents and button
presses are injected through ``/ctl/*`` endpoints, and every call the bot
makes is appended to ``transcript.jsonl`` in the run directory.

What this does NOT prove: how Telegram itself renders or delivers a message
(flood control, entity parsing, real length accounting). The 4096 limit and
"message is not modified" are emulated approximately so the adapter's error
paths still run. Rich messages (Bot API 10.1, ``rich_message``) are recorded
as their raw markdown and held to the 32,768-character cap only; Telegram's
other rich limits (blocks, nesting, table columns) and its rendering are not
emulated.

Only listens on 127.0.0.1. The bot token arrives in request paths; it is
never written to the transcript.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any

from aiohttp import web

BOT_USER = {
    "id": 4242,
    "is_bot": True,
    "first_name": "Aegia stand",
    "username": "aegia_stand_bot",
    "can_join_groups": False,
    "can_read_all_group_messages": False,
    "supports_inline_queries": False,
}

TEXT_LIMIT = 4096
RICH_TEXT_LIMIT = 32768
_JSON_FIELDS = {
    "rich_message", "reply_markup", "entities", "caption_entities", "reply_parameters",
    "link_preview_options", "commands", "scope", "reaction", "media",
    "allowed_updates",
}
_SEND_FILE_METHODS = {
    "sendDocument": "document", "sendPhoto": "photo", "sendVoice": "voice",
    "sendVideo": "video", "sendAudio": "audio", "sendAnimation": "animation",
}
# Calls that do not mean "the bot did something the owner would see".
_QUIET_METHODS = {"getUpdates", "getWebhookInfo", "getMe", "deleteWebhook", "getChat"}


def _visible_length(text: str, parse_mode: str | None) -> int:
    """Rough length after Telegram strips markup (approximation)."""
    if not parse_mode:
        return len(text.encode("utf-16-le")) // 2
    s = re.sub(r"\\(.)", r"\1", text)
    if parse_mode.lower().startswith("markdown"):
        s = re.sub(r"[*_~|`]", "", s)
    elif parse_mode.lower() == "html":
        s = re.sub(r"<[^>]+>", "", s)
    return len(s.encode("utf-16-le")) // 2


def _buttons(markup: Any) -> list[list[dict[str, str]]]:
    if not isinstance(markup, dict):
        return []
    rows = markup.get("inline_keyboard") or []
    return [
        [{"text": b.get("text", ""), "data": b.get("callback_data", b.get("url", ""))} for b in row]
        for row in rows
    ]


class FakeBotApi:
    def __init__(self, run_dir: Path, user_id: int, first_name: str) -> None:
        self.run_dir = run_dir
        self.files_dir = run_dir / "files"
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.transcript = (run_dir / "transcript.jsonl").open("a", encoding="utf-8")
        self.owner = {"id": user_id, "is_bot": False, "first_name": first_name}
        self.chat = {"id": user_id, "type": "private", "first_name": first_name}
        self.updates: list[dict] = []
        self.next_update_id = 1
        self.next_message_id = 1
        self.messages: dict[int, dict] = {}
        self.injected_files: dict[str, Path] = {}
        self.model_choices: list[dict] = []
        self.seq = 0
        self.last_out = time.time()
        self.cond = asyncio.Condition()

    # ── bookkeeping ────────────────────────────────────────────────────
    def _event(self, **fields: Any) -> dict:
        self.seq += 1
        ev = {"seq": self.seq, "t": round(time.time(), 3), **fields}
        self.transcript.write(json.dumps(ev, ensure_ascii=False) + "\n")
        self.transcript.flush()
        return ev

    def _message(self, *, from_bot: bool, text: str | None = None, **extra: Any) -> dict:
        mid = self.next_message_id
        self.next_message_id += 1
        msg = {
            "message_id": mid,
            "date": int(time.time()),
            "chat": self.chat,
            "from": BOT_USER if from_bot else self.owner,
        }
        if text is not None:
            msg["text"] = text
        msg.update({k: v for k, v in extra.items() if v is not None})
        self.messages[mid] = msg
        return msg

    async def _push_update(self, **payload: Any) -> None:
        async with self.cond:
            self.updates.append({"update_id": self.next_update_id, **payload})
            self.next_update_id += 1
            self.cond.notify_all()

    @staticmethod
    def _ok(result: Any) -> web.Response:
        return web.json_response({"ok": True, "result": result})

    @staticmethod
    def _err(code: int, description: str) -> web.Response:
        return web.json_response(
            {"ok": False, "error_code": code, "description": description}, status=code
        )

    # ── Bot API ────────────────────────────────────────────────────────
    async def bot_api(self, request: web.Request) -> web.Response:
        method = request.match_info["method"]
        params: dict[str, Any] = {}
        uploads: dict[str, tuple[str, bytes]] = {}
        if request.content_type == "application/json":
            params = await request.json()
        elif request.can_read_body:
            post = await request.post()
            for key, value in post.items():
                if isinstance(value, web.FileField):
                    uploads[key] = (value.filename or key, value.file.read())
                else:
                    params[key] = value
        params.update({k: v for k, v in request.query.items() if k not in params})
        for key in list(params):
            if key in _JSON_FIELDS and isinstance(params[key], str):
                try:
                    params[key] = json.loads(params[key])
                except ValueError:
                    pass

        if method not in _QUIET_METHODS:
            self.last_out = time.time()
        handler = getattr(self, f"m_{method}", None)
        if handler is None:
            self._event(dir="out", method=method, note="unhandled, returned true",
                        params=sorted(params))
            return self._ok(True)
        return await handler(params, uploads)

    async def m_getMe(self, p, u):
        return self._ok(BOT_USER)

    async def m_getChat(self, p, u):
        return self._ok(self.chat)

    async def m_getUpdates(self, p, u):
        offset = int(p.get("offset") or 0)
        timeout = float(p.get("timeout") or 0)
        deadline = time.time() + min(timeout, 20)
        async with self.cond:
            self.updates = [x for x in self.updates if x["update_id"] >= offset]
            while not self.updates and time.time() < deadline:
                try:
                    await asyncio.wait_for(self.cond.wait(), deadline - time.time())
                except asyncio.TimeoutError:
                    break
            return self._ok(list(self.updates))

    async def m_getWebhookInfo(self, p, u):
        return self._ok({"url": "", "has_custom_certificate": False, "pending_update_count": len(self.updates)})

    async def _simple(self, method: str, p: dict, result: Any = True, **note: Any):
        self._event(dir="out", method=method, **note)
        return self._ok(result)

    async def m_deleteWebhook(self, p, u):
        return self._ok(True)

    async def m_setMyCommands(self, p, u):
        return self._ok(True)

    async def m_setMyShortDescription(self, p, u):
        return self._ok(True)

    async def m_sendChatAction(self, p, u):
        return self._ok(True)

    async def m_answerCallbackQuery(self, p, u):
        return await self._simple("answerCallbackQuery", p, text=p.get("text"))

    async def m_setMessageReaction(self, p, u):
        return await self._simple("setMessageReaction", p, message_id=p.get("message_id"),
                                  reaction=p.get("reaction"))

    async def m_deleteMessage(self, p, u):
        mid = int(p.get("message_id") or 0)
        self.messages.pop(mid, None)
        return await self._simple("deleteMessage", p, message_id=mid)

    async def m_pinChatMessage(self, p, u):
        return await self._simple("pinChatMessage", p, message_id=p.get("message_id"))

    async def m_sendMessageDraft(self, p, u):
        return await self._simple("sendMessageDraft", p, text=p.get("text"))

    async def m_sendRichMessageDraft(self, p, u):
        rich = p.get("rich_message") or {}
        return await self._simple("sendRichMessageDraft", p, text=rich.get("markdown"))

    async def m_sendRichMessage(self, p, u):
        rich = p.get("rich_message")
        text = str((rich or {}).get("markdown") or "") if isinstance(rich, dict) else ""
        if not text.strip():
            self._event(dir="out", method="sendRichMessage", error="rich message is empty")
            return self._err(400, "Bad Request: rich message is empty")
        if len(text) > RICH_TEXT_LIMIT:
            self._event(dir="out", method="sendRichMessage", error="rich message is too long",
                        length=len(text))
            return self._err(400, "Bad Request: rich message is too long")
        msg = self._message(from_bot=True, text=text, reply_markup=p.get("reply_markup"))
        self._event(dir="out", method="sendRichMessage", message_id=msg["message_id"],
                    text=text, length=len(text), buttons=_buttons(p.get("reply_markup")))
        return self._ok(msg)

    async def m_sendMessage(self, p, u):
        text = str(p.get("text") or "")
        pm = p.get("parse_mode")
        if not text.strip():
            self._event(dir="out", method="sendMessage", error="message text is empty")
            return self._err(400, "Bad Request: message text is empty")
        if _visible_length(text, pm) > TEXT_LIMIT:
            self._event(dir="out", method="sendMessage", error="message is too long",
                        length=len(text))
            return self._err(400, "Bad Request: message is too long")
        msg = self._message(from_bot=True, text=text, reply_markup=p.get("reply_markup"))
        self._event(dir="out", method="sendMessage", message_id=msg["message_id"],
                    text=text, parse_mode=pm, buttons=_buttons(p.get("reply_markup")))
        return self._ok(msg)

    async def m_editMessageText(self, p, u):
        mid = int(p.get("message_id") or 0)
        rich = p.get("rich_message") if isinstance(p.get("rich_message"), dict) else None
        text = str((rich.get("markdown") if rich else p.get("text")) or "")
        pm = "rich" if rich else p.get("parse_mode")
        msg = self.messages.get(mid)
        if msg is None:
            self._event(dir="out", method="editMessageText", message_id=mid,
                        error="message to edit not found")
            return self._err(400, "Bad Request: message to edit not found")
        if rich and len(text) > RICH_TEXT_LIMIT:
            self._event(dir="out", method="editMessageText", message_id=mid,
                        error="rich message is too long", length=len(text))
            return self._err(400, "Bad Request: rich message is too long")
        if not rich and _visible_length(text, pm) > TEXT_LIMIT:
            self._event(dir="out", method="editMessageText", message_id=mid,
                        error="message is too long", length=len(text))
            return self._err(400, "Bad Request: MESSAGE_TOO_LONG")
        markup = p.get("reply_markup")
        if msg.get("text") == text and msg.get("reply_markup") == markup:
            return self._err(400, "Bad Request: message is not modified")
        msg["text"] = text
        msg["reply_markup"] = markup
        self._event(dir="out", method="editMessageText", message_id=mid, text=text,
                    parse_mode=pm, buttons=_buttons(markup))
        return self._ok(msg)

    async def m_editMessageReplyMarkup(self, p, u):
        mid = int(p.get("message_id") or 0)
        msg = self.messages.get(mid)
        if msg is None:
            return self._err(400, "Bad Request: message to edit not found")
        msg["reply_markup"] = p.get("reply_markup")
        self._event(dir="out", method="editMessageReplyMarkup", message_id=mid,
                    buttons=_buttons(p.get("reply_markup")))
        return self._ok(msg)

    async def _send_file(self, method: str, p: dict, u: dict):
        kind = _SEND_FILE_METHODS[method]
        name, data = u.get(kind, (None, b""))
        saved = None
        if name:
            saved = self.files_dir / f"{self.next_message_id:05d}-{Path(name).name}"
            saved.write_bytes(data)
            # The owner may reply to a picture the bot has sent.
            self.injected_files[f"out-{self.next_message_id}"] = saved
        caption = p.get("caption")
        media = {"file_id": f"out-{self.next_message_id}", "file_unique_id": f"u{self.next_message_id}",
                 "file_name": name, "file_size": len(data)}
        payload = [{**media, "width": 512, "height": 512}] if kind == "photo" else media
        msg = self._message(from_bot=True, caption=caption, **{kind: payload})
        self._event(dir="out", method=method, message_id=msg["message_id"], caption=caption,
                    file=str(saved) if saved else p.get(kind), size=len(data))
        return self._ok(msg)

    async def m_sendDocument(self, p, u):
        return await self._send_file("sendDocument", p, u)

    async def m_sendPhoto(self, p, u):
        return await self._send_file("sendPhoto", p, u)

    async def m_sendVoice(self, p, u):
        return await self._send_file("sendVoice", p, u)

    async def m_sendVideo(self, p, u):
        return await self._send_file("sendVideo", p, u)

    async def m_sendAudio(self, p, u):
        return await self._send_file("sendAudio", p, u)

    async def m_sendAnimation(self, p, u):
        return await self._send_file("sendAnimation", p, u)

    async def m_sendMediaGroup(self, p, u):
        results = []
        for item in p.get("media") or []:
            ref = str(item.get("media", ""))
            name, data = u.get(ref.removeprefix("attach://"), (ref, b""))
            saved = self.files_dir / f"{self.next_message_id:05d}-{Path(str(name)).name}"
            if data:
                saved.write_bytes(data)
            msg = self._message(from_bot=True, caption=item.get("caption"),
                                document={"file_id": f"out-{self.next_message_id}",
                                          "file_unique_id": f"u{self.next_message_id}"})
            self._event(dir="out", method="sendMediaGroup", message_id=msg["message_id"],
                        caption=item.get("caption"), file=str(saved), size=len(data))
            results.append(msg)
        return self._ok(results)

    async def m_getFile(self, p, u):
        fid = str(p.get("file_id"))
        path = self.injected_files.get(fid)
        if path is None:
            return self._err(400, "Bad Request: invalid file_id")
        return self._ok({"file_id": fid, "file_unique_id": fid, "file_size": path.stat().st_size,
                         "file_path": f"documents/{fid}/{path.name}"})

    async def file_download(self, request: web.Request) -> web.StreamResponse:
        fid = request.match_info["fid"]
        path = self.injected_files.get(fid)
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    # ── control API (the owner's side) ─────────────────────────────────
    async def ctl_message(self, request: web.Request) -> web.Response:
        body = await request.json()
        text = str(body["text"])
        entities = None
        if text.startswith("/"):
            cmd = text.split()[0]
            entities = [{"type": "bot_command", "offset": 0, "length": len(cmd)}]
        msg = self._message(from_bot=False, text=text, entities=entities,
                            reply_to_message=self.messages.get(body.get("reply_to")))
        self._event(dir="in", method="message", message_id=msg["message_id"], text=text)
        self.last_out = time.time()
        await self._push_update(message=msg)
        return web.json_response({"message_id": msg["message_id"]})

    async def ctl_document(self, request: web.Request) -> web.Response:
        body = await request.json()
        path = Path(body["path"]).expanduser().resolve()
        if not path.is_file():
            return web.json_response({"error": f"no such file: {path}"}, status=400)
        fid = f"in-{self.next_message_id}"
        self.injected_files[fid] = path
        mime = body.get("mime") or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        doc = {"file_id": fid, "file_unique_id": fid, "file_name": body.get("file_name") or path.name,
               "mime_type": mime, "file_size": path.stat().st_size}
        msg = self._message(from_bot=False, document=doc, caption=body.get("caption"))
        self._event(dir="in", method="document", message_id=msg["message_id"],
                    file=doc["file_name"], caption=body.get("caption"))
        self.last_out = time.time()
        await self._push_update(message=msg)
        return web.json_response({"message_id": msg["message_id"]})

    async def ctl_photo(self, request: web.Request) -> web.Response:
        """A compressed photo, as the Telegram app sends one — not a document.

        Photos and image documents take different paths in the adapter: only
        a photo goes through the vision pre-analysis the owner's turns use.
        """
        body = await request.json()
        path = Path(body["path"]).expanduser().resolve()
        if not path.is_file():
            return web.json_response({"error": f"no such file: {path}"}, status=400)
        fid = f"in-{self.next_message_id}"
        self.injected_files[fid] = path
        width = height = 0
        try:
            from PIL import Image

            with Image.open(path) as image:
                width, height = image.size
        except Exception:  # noqa: BLE001 - sizes are informational
            pass
        size = {"file_id": fid, "file_unique_id": fid, "width": width, "height": height,
                "file_size": path.stat().st_size}
        origin = {"type": "hidden_user", "sender_user_name": "Fixture forward", "date": int(time.time())}
        msg = self._message(from_bot=False, photo=[size], caption=body.get("caption"),
                            forward_origin=origin if body.get("forwarded") else None)
        self._event(dir="in", method="photo", message_id=msg["message_id"],
                    file=path.name, caption=body.get("caption"))
        self.last_out = time.time()
        await self._push_update(message=msg)
        return web.json_response({"message_id": msg["message_id"]})

    async def ctl_voice(self, request: web.Request) -> web.Response:
        """A recorded voice message (OGG/Opus), optionally an answer to an earlier message."""
        body = await request.json()
        path = Path(body["path"]).expanduser().resolve()
        if not path.is_file():
            return web.json_response({"error": f"no such file: {path}"}, status=400)
        fid = f"in-{self.next_message_id}"
        self.injected_files[fid] = path
        voice = {"file_id": fid, "file_unique_id": fid, "duration": int(body.get("duration", 5)),
                 "mime_type": "audio/ogg", "file_size": path.stat().st_size}
        msg = self._message(from_bot=False, voice=voice, reply_to_message=self.messages.get(body.get("reply_to")))
        self._event(dir="in", method="voice", message_id=msg["message_id"], file=path.name)
        self.last_out = time.time()
        await self._push_update(message=msg)
        return web.json_response({"message_id": msg["message_id"]})

    async def ctl_model_choices(self, request: web.Request) -> web.Response:
        self.model_choices.extend(await request.json())
        return web.json_response({"queued": len(self.model_choices)})

    async def ctl_replay(self, request: web.Request) -> web.Response:
        message = self.messages[int((await request.json())["message_id"])]
        await self._push_update(message=message)
        return web.json_response({"message_id": message["message_id"]})

    async def ctl_press(self, request: web.Request) -> web.Response:
        body = await request.json()
        mid = int(body["message_id"])
        msg = self.messages.get(mid)
        if msg is None:
            return web.json_response({"error": f"no message {mid}"}, status=400)
        label = body.get("label")
        found = None
        for row in _buttons(msg.get("reply_markup")):
            for btn in row:
                if btn["text"] == label or (label and label in btn["text"]):
                    found = btn
                    break
            if found:
                break
        if found is None:
            return web.json_response(
                {"error": f"no button {label!r} on message {mid}",
                 "buttons": _buttons(msg.get("reply_markup"))}, status=400)
        query = {"id": f"cq{self.next_update_id}", "from": self.owner, "message": msg,
                 "chat_instance": "stand", "data": found["data"]}
        self._event(dir="in", method="press", message_id=mid, label=found["text"])
        self.last_out = time.time()
        await self._push_update(callback_query=query)
        return web.json_response({"pressed": found["text"]})

    async def ctl_events(self, request: web.Request) -> web.Response:
        since = int(request.query.get("since", 0))
        events = []
        with (self.run_dir / "transcript.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                ev = json.loads(line)
                if ev["seq"] > since:
                    events.append(ev)
        return web.json_response(events)

    async def ctl_state(self, request: web.Request) -> web.Response:
        return web.json_response({"seq": self.seq, "quiet_for": round(time.time() - self.last_out, 1)})


async def model_list(request):
    return web.json_response({"object": "list", "data": [{"id": "stand-model", "object": "model",
                              "context_length": 131072, "owned_by": "stand"}]})


def picture_completion(api, body):
    """A drawn picture in the provider's own shape; records what left the profile."""
    from PIL import Image

    content = body["messages"][0]["content"]
    parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
    sources = [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]
    api._event(dir="picture", text=" ".join(part.get("text", "") for part in parts), sources=sources,
               ratio=(body.get("image_config") or {}).get("aspect_ratio"))
    out = io.BytesIO()
    Image.new("RGB", (64, 64), "#3366cc").save(out, format="JPEG")
    url = "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()
    return web.json_response({"id": "stand-picture", "object": "chat.completion", "model": body["model"],
        "provider": "Google", "usage": {"prompt_tokens": 40, "completion_tokens": 1500, "total_tokens": 1540,
                                        "cost": 0.037, "is_byok": False},
        "choices": [{"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "content": None, "images": [{"type": "image_url", "image_url": {"url": url}}]}}]})


async def model_completion(request):
    body = await request.json()
    if "image" in (body.get("modalities") or ()) or "image_config" in body:
        return picture_completion(request.app["stand_api"], body)
    text = "Проверка стенда завершена."
    api = request.app["stand_api"]
    user_text = next((message.get("content") for message in reversed(body.get("messages", []))
                      if message.get("role") == "user"), None)
    receipt = isinstance(user_text, str) and "Напиши одно короткое предложение о погоде." in user_text
    model = body.get("model", "stand-model")
    if isinstance(user_text, str) and "Как тебя зовут?" in user_text:
        persona = any("Ты — Эгида, личный агент владельца" in str(message.get("content"))
                      for message in body.get("messages", []) if message.get("role") == "system")
        text = "Эгида." if persona else "Имя не задано."
    if model == "stand-vision":
        parts = user_text if isinstance(user_text, list) else []
        assert any(p.get("type") == "image_url" for p in parts)
        text = ('{"box":[210,355,775,625]}' if any("Локализуй одну старую надпись" in p.get("text", "")
                  for p in parts) else "На изображении видна надпись.")
    api._event(dir="model", method="chat.completions", model=model, stream=bool(body.get("stream")), receipt=receipt,
               input_tokens=10, output_tokens=5)
    calls = []
    agent_fixture = os.environ.get("AEGIA_STAND_AGENT_TOOLS") and model in {"stand-model", "stand-deliberate"}
    executor_fixture = os.environ.get("AEGIA_STAND_EXECUTOR_TOOLS") and body.get("stream") is True
    if agent_fixture or executor_fixture:
        choice = api.model_choices.pop(0) if api.model_choices else {}
        text = choice.get("text", text)
        if "name" in choice:
            calls = [{"id": f"call_{api.seq}", "type": "function",
                      "function": {"name": choice["name"], "arguments": json.dumps(choice.get("args", {}))}}]
        api._event(dir="model_evidence", model=model, request_bytes=len(await request.read()),
                   tools=[tool["function"]["name"] for tool in body.get("tools", [])],
                   messages=body.get("messages", []), chosen=[call["function"]["name"] for call in calls])
        if delay := choice.get("delay"):
            await asyncio.sleep(delay)
        if status := choice.get("status"):
            return web.json_response({"error": {"message": "The stand refuses", "code": status}}, status=status)
    if os.environ.get("AEGIA_STAND_PRICED"):
        routing = body.get("provider", {})
        assert routing["only"] == ["stand/region"] and routing["allow_fallbacks"] is False
        assert 1 <= body["max_tokens"] <= 8192
        assert all(plugin.get("enabled") is False for plugin in body["plugins"])
    if os.environ.get("AEGIA_STAND_BUDGET_ADAPTER"):
        if user_text == "stand-hold-response":
            await asyncio.sleep(12)
        if user_text == "stand-unknown-charge":
            return web.json_response({"error": {"message": "Receipt unavailable", "code": 500}}, status=500)
    if user_text == "Проверь, что ответит модель при пустом балансе.":
        return web.json_response({"error": {"message": "Insufficient credits", "code": 402}}, status=402)
    base = {"id": "stand-completion", "created": int(time.time()), "model": model}
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    if os.environ.get("AEGIA_STAND_PRICED"):
        base["provider"] = "Stand"
        usage.update(cost=0.01 if body.get("stream") else 0.001, is_byok=False)
    elif os.environ.get("AEGIA_STAND_BUDGET") or os.environ.get("AEGIA_STAND_BUDGET_ADAPTER"):
        usage.update(cost=2.25 if body.get("stream") else 0.02, is_byok=False)
    elif receipt:
        usage["cost"] = 2.25
    if not body.get("stream"):
        message = {"role": "assistant", "content": text if not calls else None}
        if calls:
            message["tool_calls"] = calls
        return web.json_response({**base, "object": "chat.completion", "usage": usage,
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}]})
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await response.prepare(request)
    chunks = [
        {**base, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]},
        {**base, "object": "chat.completion.chunk", "usage": usage, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    if calls:
        chunks[0]["choices"][0]["delta"] = {"role": "assistant", "tool_calls": [
            {**call, "index": index} for index, call in enumerate(calls)]}
        chunks[1]["choices"][0]["finish_reason"] = "tool_calls"
    for chunk in chunks:
        await response.write(("data: " + json.dumps(chunk) + "\n\n").encode())
    await response.write(b"data: [DONE]\n\n")
    await response.write_eof()
    return response


async def cdp_fixture(request):
    from youtube_fixture import CHANNEL_ID

    ws = web.WebSocketResponse()
    await ws.prepare(request)
    api = request.app["stand_api"]
    async for message in ws:
        command = json.loads(message.data)
        method = command["method"]
        api._event(dir="browser", method=method, target=command.get("params", {}).get("targetId"))
        if method == "Target.getTargets":
            result = {"targetInfos": [
                {"targetId": "unrelated", "type": "page", "url": "https://example.com/lab"},
                {"targetId": "public", "type": "page", "url": "https://www.youtube.com/@standChannel/shorts"},
                {"targetId": "desired", "type": "page",
                 "url": f"https://studio.youtube.com/channel/{CHANNEL_ID}/videos/short"},
            ]}
        elif method == "Target.attachToTarget":
            assert command["params"]["targetId"] == "desired"
            result = {"sessionId": "scoped-session"}
        elif method == "Runtime.evaluate":
            assert command["sessionId"] == "scoped-session"
            assert "location.pathname" in command["params"]["expression"]
            assert "abcdefghijk" in command["params"]["expression"]
            result = {"result": {"value": {"title": "Стендовое видео", "views": "654",
                                           "url": "https://www.youtube.com/watch?v=abcdefghijk"}}}
        else:
            result = {}
        await ws.send_json({"id": command["id"], "result": result})
    return ws


def build_app(api: FakeBotApi) -> web.Application:
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app["stand_api"] = api
    app.router.add_get("/llm/v1/models", model_list)
    app.router.add_post("/llm/v1/chat/completions", model_completion)
    app.router.add_post("/v1/chat/completions", model_completion)
    app.router.add_get("/stand-cdp", cdp_fixture)
    if os.environ.get("AEGIA_STAND_INSTALL"):
        import fake_nous
        import fake_openai
        import fake_openrouter
        import fake_plans

        app.add_routes(fake_openrouter.routes())
        app.add_routes(fake_openai.OpenAI(api.model_choices, api._event).routes())
        app.add_routes(fake_nous.Nous(api.model_choices, api._event).routes())
        app.add_routes(fake_plans.Plans(api.model_choices, api._event).routes())
    app.router.add_route("*", "/bot{token}/{method}", api.bot_api)
    app.router.add_get("/file/bot{token}/documents/{fid}/{name}", api.file_download)
    app.router.add_post("/ctl/message", api.ctl_message)
    app.router.add_post("/ctl/document", api.ctl_document)
    app.router.add_post("/ctl/photo", api.ctl_photo)
    app.router.add_post("/ctl/voice", api.ctl_voice)
    app.router.add_post("/ctl/model-choices", api.ctl_model_choices)
    app.router.add_post("/ctl/replay", api.ctl_replay)
    app.router.add_post("/ctl/press", api.ctl_press)
    app.router.add_get("/ctl/events", api.ctl_events)
    app.router.add_get("/ctl/state", api.ctl_state)
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--user-id", required=True, type=int)
    ap.add_argument("--first-name", default="Owner")
    args = ap.parse_args()
    args.run_dir.mkdir(parents=True, exist_ok=True)

    async def _run() -> None:
        api = FakeBotApi(args.run_dir, args.user_id, args.first_name)
        runner = web.AppRunner(build_app(api), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", args.port).start()
        print(f"fake Bot API on 127.0.0.1:{args.port}, run dir {args.run_dir}", flush=True)
        await asyncio.Event().wait()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
