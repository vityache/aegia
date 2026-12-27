"""Aegia's own chat: a gateway channel whose other end is a page in the owner's browser on this computer.

The page never decides anything. Cards are answered through the same Hermes calls the
Telegram buttons use, and a request that is no longer waiting cannot be approved.
"""

import asyncio
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

from agent.i18n import t
from gateway.config import Platform
from gateway.platforms import base
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent, MessageType

from ..core import desktop
from ..core.channels import CHAT
from ..core.words import tr
from . import server
from .journal import Journal, kind_of

log = logging.getLogger(__name__)
AEGIA = "aegia"
# Aegia's own questions quote commands and texts: a star in them is a star, not slanted letters.
PLAIN = "plain"
# Hermes has words for its own tools only; of ours it shows the inner name and a piece of the request.
STEP = re.compile(r'^(\S+) (aegia_[a-z_]+)(?:\.\.\.|: |\().*$', re.MULTILINE)


def _step(found):
    known = {"aegia_install": tr("Подбираю, чем это сделать"), "aegia_role": tr("Готовлю роль"),
             "aegia_executor": tr("Передаю работу другому агенту"), "aegia_picture_redraw": tr("Переделываю картинку")}
    return f"{found[1]} " + known.get(found[2], tr("Выполняю шаг"))


class Attachment:
    """A file of the page in the shape Aegia already reads Telegram attachments."""

    def __init__(self, path):
        self.path, self.file_size = Path(path), Path(path).stat().st_size
        self.file_name = self.path.name
        self.mime_type = None

    async def get_file(self):
        return self

    async def download_as_bytearray(self):
        return bytearray(await asyncio.to_thread(self.path.read_bytes))


class ChatAdapter(BasePlatformAdapter):
    MAX_MESSAGE_LENGTH = 100_000
    supports_code_blocks = True

    def __init__(self, config):
        super().__init__(config, Platform(CHAT))
        extra = config.extra or {}
        self.port, self.owner = int(extra["port"]), str(extra["owner"])
        self.own_id = AEGIA
        self.journal = Journal()
        self.cards = {}  # what every card on the page is waiting for, by its message number
        self.dealing = asyncio.Lock()  # a card is seen on the page a moment before it is written down here
        self._knocks = set()
        self.typing = False
        self.pages = 0
        self.news = asyncio.Condition()
        self._server = None

    # --- Life

    async def connect(self, *, is_reconnect=False):
        await asyncio.to_thread(self.journal.close_cards, tr("Эгида перезапускалась, вопрос больше не ждёт ответа."))
        try:
            self._server = await server.start(self)
        except OSError as exc:
            self._set_fatal_error("chat_port", f"The chat page could not open port {self.port}: {type(exc).__name__}", retryable=True)
            return False
        self._mark_connected()
        self._wire_plugin_handlers(None)
        return True

    async def disconnect(self):
        self._mark_disconnected()
        if self._server is not None:
            await self._server.cleanup()
            self._server = None

    async def get_chat_info(self, chat_id):
        return {"name": "Aegia", "type": "dm"}

    async def _tell_pages(self):
        async with self.news:
            self.news.notify_all()

    # --- From Aegia to the page

    async def _post(self, text, **more):
        try:
            ident = await asyncio.to_thread(lambda: self.journal.add(text, **more))
        except OSError as exc:
            return SendResult(success=False, error=type(exc).__name__)
        await self._tell_pages()
        if not self.pages:
            # Beside the message, not before it: a notice takes seconds on some systems.
            knock = asyncio.create_task(self._knock(text or more.get("name") or ""))
            self._knocks.add(knock)
            knock.add_done_callback(self._knocks.discard)
        return SendResult(success=True, message_id=str(ident))

    async def _knock(self, text):
        """Nobody looks at the page, so the desktop says that something has come."""
        if (asked := desktop.notice(tr("Эгида"), " ".join(text.split())[:180] or tr("Новый файл"))) is None:
            return
        try:
            process = await asyncio.create_subprocess_exec(
                *asked[0], env=asked[1], **desktop.QUIET)
            await asyncio.wait_for(process.wait(), timeout=15)
        except (OSError, TimeoutError):
            log.info("The desktop did not take the notice")

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        if str(chat_id) != self.owner:
            return SendResult(success=False, error="chat not found")
        return await self._post(STEP.sub(_step, content), reply=_number(reply_to))

    async def edit_message(self, chat_id, message_id, content, *, finalize=False):
        done = await asyncio.to_thread(lambda: self.journal.change(_number(message_id), text=STEP.sub(_step, content)))
        await self._tell_pages()
        return SendResult(success=done, message_id=str(message_id), error=None if done else "message to edit not found")

    async def delete_message(self, chat_id, message_id):
        done = await asyncio.to_thread(lambda: self.journal.change(_number(message_id), gone=True))
        await self._tell_pages()
        return done

    async def send_typing(self, chat_id, metadata=None):
        if not self.typing:
            self.typing = True
            await self._tell_pages()

    async def stop_typing(self, chat_id):
        if self.typing:
            self.typing = False
            await self._tell_pages()

    async def _file(self, chat_id, path, caption, name=None, reply_to=None, voice=False):
        if str(chat_id) != self.owner:
            return SendResult(success=False, error="chat not found")
        try:
            stored, name = await asyncio.to_thread(self.journal.keep, path, name)
        except OSError as exc:
            return SendResult(success=False, error=type(exc).__name__)
        return await self._post(caption or "", file=stored, name=name, kind=kind_of(name, voice), reply=_number(reply_to))

    async def send_document(self, chat_id, file_path, caption=None, file_name=None, reply_to=None, metadata=None, **_kwargs):
        return await self._file(chat_id, file_path, caption, file_name, reply_to)

    async def send_image_file(self, chat_id, image_path, caption=None, reply_to=None, metadata=None, **_kwargs):
        return await self._file(chat_id, image_path, caption, None, reply_to)

    async def send_video(self, chat_id, video_path, caption=None, reply_to=None, metadata=None, **_kwargs):
        return await self._file(chat_id, video_path, caption, None, reply_to)

    async def send_voice(self, chat_id, audio_path, caption=None, reply_to=None, metadata=None, **_kwargs):
        return await self._file(chat_id, audio_path, caption, None, reply_to, voice=True)

    # --- Cards

    async def _card(self, text, buttons, waiting, many=False, kind=None):
        async with self.dealing:
            sent = await self._post(text, card={"buttons": buttons, "many": many}, kind=kind)
            if sent.success:
                self.cards[int(sent.message_id)] = waiting
        return sent

    async def _send_exec_approval_prompt(self, prompt):
        buttons = [[choice, label, style] for label, choice, style in prompt.actions]
        return await self._card(prompt.text, buttons,
                                {"kind": "approval", "session": prompt.session_key, "request": prompt.request_id})

    async def send_slash_confirm(self, chat_id, title, message, session_key, confirm_id, metadata=None):
        buttons = [["once", t("platform.telegram.slash_confirm.approve_once"), "primary"],
                   ["always", t("platform.telegram.slash_confirm.always_approve"), ""], ["cancel", t("platform.telegram.slash_confirm.cancel"), "danger"]]
        text = message if title and title in message else f"{title}\n\n{message}" if title else message
        return await self._card(text, buttons, {"kind": "slash", "session": session_key, "request": confirm_id})

    async def send_clarify(self, chat_id, question, choices, clarify_id, session_key, metadata=None):
        if not choices:
            return await self._post(question, kind=PLAIN)
        from approval.clarify_gateway import get_pending
        from tools.clarify_tool import strip_recommended

        many = bool(getattr(get_pending(clarify_id), "multi_select", False))
        # Hermes marks the first choice in English, even where nothing can be recommended, such as a country.
        buttons = [[str(index), strip_recommended(choice), ""] for index, choice in enumerate(choices)]
        # A question of Aegia herself is yes or no; anything typed is understood there too.
        buttons.append(["other", t("platform.telegram.prompt.other"), "quiet"])
        return await self._card(question, buttons, {"kind": "clarify", "session": session_key, "request": clarify_id}, many, PLAIN)

    async def retire_clarify_card(self, clarify_id, notice):
        for ident, waiting in list(self.cards.items()):
            if waiting["kind"] == "clarify" and waiting["request"] == clarify_id:
                await self._settle(ident, notice)

    async def _settle(self, ident, note):
        self.cards.pop(ident, None)
        row = await asyncio.to_thread(self.journal.get, ident)
        if row:
            await asyncio.to_thread(lambda: self.journal.change(ident, text=f"{row['text']}\n\n" + (note if row["kind"] == PLAIN else f"**{note}**")))
            await self._tell_pages()

    async def press(self, ident, picked):
        """picked: the names of the pressed buttons, several only on a card that allows it."""
        async with self.dealing:
            waiting = self.cards.get(ident)
        row = await asyncio.to_thread(self.journal.get, ident)
        card = json.loads(row["card"]) if row and row["card"] else None
        labels = {name: label for name, label, _style in card["buttons"]} if card else {}
        if not waiting or not picked or any(name not in labels for name in picked) or len(picked) > 1 and not card["many"]:
            if row and row["card"] and not waiting:
                await self._settle(ident, tr("Этот вопрос больше не ждёт ответа."))
            return False
        settled = await getattr(self, "_press_" + waiting["kind"])(waiting, picked)
        if settled == "typing":
            return True
        await self._settle(ident, ", ".join(labels[name] for name in picked) if settled else tr("Этот вопрос больше не ждёт ответа."))
        return bool(settled)

    async def _press_approval(self, waiting, picked):
        from approval.gate import resolve_gateway_approval_card

        return resolve_gateway_approval_card(waiting["session"], picked[0], waiting["request"],
                                             actor_id=self.owner, extra=self.config.extra)

    async def _press_slash(self, waiting, picked):
        from approval import slash_confirm

        entry = slash_confirm.get_pending(waiting["session"])
        if not entry or entry.get("confirm_id") != waiting["request"]:
            return False
        answer = await slash_confirm.resolve(waiting["session"], waiting["request"], picked[0])
        if answer:
            await self._post(answer)
        return True

    async def _press_clarify(self, waiting, picked):
        from approval import clarify_gateway

        entry = clarify_gateway.get_pending(waiting["request"])
        if entry is None:
            return False
        if picked == ["other"]:
            return "typing" if clarify_gateway.mark_awaiting_text(waiting["request"]) else False
        chosen = [str(entry.choices[int(name)]).strip() for name in picked if name != "other"]
        text = json.dumps(chosen, ensure_ascii=False) if entry.multi_select else entry.choices[int(picked[0])]
        return clarify_gateway.resolve_gateway_clarify(waiting["request"], text)

    # --- From the page to Aegia

    async def receive(self, text, files=(), voice=False, reply=None):
        """files: [(name, bytes)]. The owner's message in the shape every Hermes channel gives."""
        urls, types, kinds, stored = [], [], [], []
        for name, data in files:
            name = Path(name).name or "file"
            kind = kind_of(name, voice)
            suffix = Path(name).suffix.lower()
            if kind == "sound":
                path = await base.cache_audio_from_bytes_async(data, suffix or ".ogg")
            elif kind == "picture":
                path = await base.cache_image_from_bytes_async(data, suffix)
            elif kind == "video":
                path = await base.cache_video_from_bytes_async(data, suffix)
            else:
                path = await base.cache_document_from_bytes_async(data, name)
            urls.append(path)
            types.append(_mime(name, kind))
            kinds.append(kind)
            stored.append(await asyncio.to_thread(self.journal.keep, path, name))
        first = stored[0] if stored else (None, None)
        ident = await asyncio.to_thread(lambda: self.journal.add(
            text, mine=True, file=first[0], name=first[1], kind=kinds[0] if kinds else None, reply=reply))
        for (file, name), kind in zip(stored[1:], kinds[1:]):
            await asyncio.to_thread(lambda file=file, name=name, kind=kind: self.journal.add("", mine=True, file=file, name=name, kind=kind))
        await self._tell_pages()
        await self.handle_message(await self._event(ident, text, urls, types, kinds, voice, reply))

    async def _event(self, ident, text, urls, types, kinds, voice, reply):
        from plugins.platforms.telegram.telegram_media_fetch import TYPED_ATTR

        quoted = await asyncio.to_thread(self.journal.get, reply) if reply else None
        pictures = tuple(Attachment(path) for path, kind in zip(urls, kinds) if kind == "picture")
        raw = self._raw(text, True, pictures, voice)
        if quoted:
            shown = self.journal.files / quoted["file"] if quoted["kind"] == "picture" else None
            raw.reply_to_message = self._raw(quoted["text"], bool(quoted["mine"]), (Attachment(shown),) if shown and shown.exists() else (), False)
        kind = (MessageType.COMMAND if text.startswith("/") else MessageType.VOICE if voice else MessageType.TEXT if not kinds else
                {"picture": MessageType.PHOTO, "sound": MessageType.AUDIO, "video": MessageType.VIDEO}.get(kinds[0], MessageType.DOCUMENT))
        event = MessageEvent(
            text=text, message_type=kind, message_id=str(ident), raw_message=raw, media_urls=urls, media_types=types,
            media_text_inlined=[False] * len(urls),
            source=self.build_source(chat_id=self.owner, chat_type="dm", user_id=self.owner, message_id=str(ident)),
            reply_to_message_id=str(reply) if quoted else None, reply_to_text=(quoted["text"] or None) if quoted else None,
            reply_to_is_own_message=bool(quoted and not quoted["mine"]))
        setattr(event, TYPED_ATTR, text)
        return event

    def _raw(self, text, mine, pictures, voice):
        """The few facts Aegia reads from a Telegram message: who wrote it, to whom, and which picture."""
        return SimpleNamespace(
            from_user=SimpleNamespace(id=self.owner if mine else AEGIA, is_bot=not mine), chat=SimpleNamespace(id=self.owner),
            text=text, caption=None, photo=pictures, document=None, voice=voice or None, reply_to_message=None,
            forward_origin=None, is_automatic_forward=False, media_group_id=None)


def _number(value):
    return int(value) if value is not None and str(value).isdecimal() else None


def _mime(name, kind):
    import mimetypes

    guessed = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return "audio/" + guessed.split("/")[1] if kind == "sound" and not guessed.startswith("audio/") else guessed


async def send_alone(config, chat_id, message, *, thread_id=None, media_files=None, force_document=False):
    """A scheduled job of another process writes straight into the journal; the page looks there by itself."""
    if str(chat_id) != str((config.extra or {}).get("owner")):
        return {"error": "chat not found"}
    journal = Journal()
    ident = journal.add(message) if message else None
    for item in media_files or ():
        path, voice = item if isinstance(item, tuple) else (item, False)
        file, name = journal.keep(path)
        ident = journal.add("", file=file, name=name, kind=kind_of(name, voice))
    return {"success": True, "message_id": str(ident)}


def configured(config):
    extra = config.extra or {}
    return str(extra.get("port") or "").isdecimal() and str(extra.get("owner") or "").isdecimal()


def register(ctx):
    ctx.register_platform(
        name=CHAT, label="Aegia", adapter_factory=ChatAdapter, check_fn=lambda: True, validate_config=configured,
        is_connected=configured, config_connected_fn=configured, standalone_sender_fn=send_alone,
        allowed_users_env="AEGIA_CHAT_ALLOWED_USERS", cron_deliver_env_var="AEGIA_CHAT_HOME_CHANNEL",
        display_tier="high", pii_safe=True, emoji="💬",
        platform_hint="Ты общаешься с владельцем в личном чате Эгиды: это страница в браузере на его компьютере. "
                      "Markdown работает: списки, таблицы, блоки кода. Файл отправляй строкой MEDIA:/абсолютный/путь.")
