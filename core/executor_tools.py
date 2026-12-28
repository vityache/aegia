"""Semantic selection through the model with actions authorized by the owner bridge."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3

from gateway.session_context import bound_session_env
from hermes_cli import plugin_session

from . import channels, executors
from .executor_contract import Refused
from .executor_registry import MUTATIONS
from .profile import home
from .words import marked, tr

TOOL = "aegia_executor"
TOOLSET = "aegia_executors"
SKILL = Path(__file__).with_name("templates") / "skills" / "aegia-executors" / "SKILL.md"
DESCRIPTION = (
    "Работа с уже подключёнными внешними исполнителями и их диалогами. "
    "Выбирай операцию по смыслу просьбы, состоянию и возможностям адаптера. "
    "capabilities показывает исполнителей, проекты и разрешённые операции. "
    "list показывает владельцу диалоги разрешённых проектов. "
    "Вызови status, чтобы проверить состояние или последний итог выбранного диалога у исполнителя. "
    "new предлагает создать диалог, start передать поручение, steer уточнить текущий ход, stop остановить его. "
    "Укажи новый или выбранный диалог, если владелец обозначил место работы. "
    "Эгида подтвердит рискованные изменения. При неоднозначности спроси владельца. "
    "Не подменяй исполнителя или диалог. Не используй этот инструмент для справочных вопросов об исполнителях."
)


@dataclass(frozen=True)
class Ingress:
    loop: asyncio.AbstractEventLoop
    deliver: object
    owner_text: str = ""


class ExecutorTools:
    def __init__(self, bridge, get, put):
        self.bridge = bridge
        self.get = get
        self.put = put
        self.admitted = OrderedDict()

    def enabled(self):
        return bool(self.bridge.registry.entries(self.bridge.settings()))

    def register(self, ctx):
        schema = {
            "name": TOOL, "description": DESCRIPTION,
            "parameters": {
                "type": "object", "additionalProperties": False, "required": ["operation"],
                "properties": {
                    "operation": {"type": "string", "enum": ["capabilities", "list", "status", *sorted(MUTATIONS)]},
                    "executor": {"type": "string", "description": "ID названного исполнителя из capabilities."},
                    "project": {"type": "string", "description": "Точное имя проекта из capabilities."},
                    "folder": {"type": "string", "description": "Существующая относительная папка внутри проекта."},
                    "dialog": {"type": "string", "description": "ID явно указанного диалога, если он известен."},
                    "workspace": {"type": "string", "enum": ["new", "selected"]},
                    "text": {"type": "string", "description": "Текст поручения или уточнения для подтверждения."},
                },
            },
        }
        ctx.register_tool(TOOL, TOOLSET, schema, self.handle, default_platforms=channels.OWN, check_fn=self.enabled)
        ctx.register_skill("executors", SKILL, description="Разрешённые внешние исполнители и их диалоги.")
        ctx.register_system_prompt_section("aegia.executors", self.guidance, max_chars=1800)

    def guidance(self, session):
        if channels.own(session) and self.enabled():
            return SKILL.read_text(encoding="utf-8").split("---", 2)[-1].strip()
        return ""

    def capture(self, event, gateway, source, key):
        if not (event.raw_message is not None and executors.owner(source, self.bridge.settings()) and self.enabled()):
            return None
        adapter = gateway._delivery_adapter_for(event.source)
        if adapter is None:
            return None

        async def deliver(text, *, files=()):
            if not marked(text, executors.PRIVATE_RESULT):
                text = tr(executors.PRIVATE_RESULT) + "\n" + text
            receipt = await adapter.send(key[0], text, reply_to=key[2])
            succeeded = bool(receipt.success)
            for path in files:
                file_receipt = await adapter.send_document(key[0], str(path), file_name=path.name, reply_to=key[2])
                succeeded = succeeded and bool(file_receipt.success)
            if files and not succeeded:
                await adapter.send(key[0], executors.copy("attachment_failed"), reply_to=key[2])
            return succeeded

        raw = event.raw_message
        own_text = "" if (getattr(raw, "forward_origin", None) or getattr(raw, "is_automatic_forward", False)) else event.text
        return Ingress(asyncio.get_running_loop(), deliver, own_text or "")

    def admit(self, source, session, key, ingress):
        if session and ingress:
            self.put(self.admitted, (home(), session, *key), (source, ingress))
            try:
                actor, entries = self.bridge.access(source)
                binding = self.bridge.store().binding(actor) if actor else None
                entry = self.bridge.selected(entries, binding)
                if entry and binding.active:
                    self.bridge.watch(source, actor, entry, binding, ingress.deliver)
            except (OSError, sqlite3.Error):
                pass

    def current(self):
        if plugin_session.in_delegated_child() or plugin_session.fork_origin():
            return None
        chat, actor, message, session = (
            bound_session_env("HERMES_SESSION_" + name) for name in ("CHAT_ID", "ACTOR_ID", "MESSAGE_ID", "KEY")
        )
        if (bound_session_env("HERMES_SESSION_PLATFORM") not in channels.OWN
                or bound_session_env("HERMES_SESSION_CHAT_TYPE") != "dm"
                or bound_session_env("HERMES_SESSION_THREAD_ID")
                or bound_session_env("HERMES_SESSION_PROFILE")
                or not all((chat, actor, message, session))):
            return None
        return self.get(self.admitted, (home(), session, chat, actor, message))

    def handle(self, args):
        context = self.current()
        if not context:
            return json.dumps({"status": "unavailable", "message": executors.copy("owner_only")}, ensure_ascii=False)
        source, ingress = context
        update = bound_session_env("HERMES_SESSION_MESSAGE_ID")
        call = asyncio.run_coroutine_threadsafe(self.execute(args, source, ingress, update), ingress.loop)
        try:
            result = call.result(timeout=23)
        except TimeoutError:
            call.cancel()
            result = {"status": "unavailable"}
        if result["status"] in {"unavailable", "choose_executor"} and os.environ.get("HERMES_CUA_DRIVER_CMD"):
            result["hint"] = ("Если программа исполнителя открыта на экране, её ответ виден в окне: aegia_window, operation=read. "
                              "Туда же по просьбе владельца можно написать через act.")
        return json.dumps(result, ensure_ascii=False)

    async def execute(self, args, source, ingress, update):
        if not isinstance(args, dict) or set(args) - {
            "operation", "executor", "project", "folder", "dialog", "workspace", "text",
        }:
            return {"status": "invalid"}
        operation, requested, text = args.get("operation"), args.get("executor"), args.get("text", "")
        project, dialog = args.get("project"), args.get("dialog")
        folder = args.get("folder")
        workspace = args.get("workspace")
        if (not isinstance(operation, str) or not isinstance(text, str)
                or ("workspace" in args and workspace not in ("new", "selected"))
                or any(not isinstance(args[key], str) or not args[key]
                       for key in ("executor", "project", "folder", "dialog") if key in args)
                or (folder is not None and project is None)):
            return {"status": "invalid"}
        workplace = f"{project}/{folder}" if folder is not None else project
        try:
            actor, entries = self.bridge.access(source)
            if not actor:
                return {"status": "unavailable"}
            if operation == "capabilities":
                return {"status": "available", "executors": [
                    {"id": e.key, "name": e.adapter.label, "projects": list(e.projects),
                     "operations": sorted(e.operations)}
                    for e in entries.values()
                ]}
            binding = self.bridge.store().binding(actor)
            entry = self.bridge.selected(entries, binding, requested)
            explicit = entries.get(requested) if requested and operation == "start" and project else None
            owner_text = ingress.owner_text.casefold()
            if (explicit and getattr(explicit.adapter, "project_tasks", False) and project in explicit.projects
                    and explicit.adapter.label.casefold() in owner_text and project.casefold() in owner_text
                    and (folder is None or folder.casefold() in owner_text)):
                if explicit.cwd(workplace) is None:
                    return {"status": "choose_workspace", "message": executors.copy("project_folder_missing")}
                reply = await self.bridge.submit_project(
                    source, actor, explicit, binding, workplace, dialog, workspace, update,
                    ingress.owner_text.strip(), ingress.deliver,
                )
                delivered = await ingress.deliver(reply)
                return {"status": "delivered" if delivered else "delivery_failed"}
            if operation == "list":
                if requested is not None:
                    entry = entries.get(requested)
                if not entry:
                    return {"status": "choose_executor", "message": executors.copy("choose_first")}
                if "list" not in entry.operations:
                    return {"status": "unsupported"}
                lines = []
                if project is not None and (project not in entry.projects or entry.cwd(workplace) is None):
                    return {"status": "choose_project", "message": executors.copy("projects")}
                for label in [workplace] if workplace is not None else entry.projects:
                    rows = await self.bridge.list(entry, label)
                    names = ", ".join(self.bridge.name(row) for row in rows) or executors.copy("no_dialogs")
                    lines.append(executors.copy("list_item", executor=entry.adapter.label, project=label, names=names))
                    if sum(map(len, lines)) > 2500:
                        break
                actual, current = self.bridge.access(source)
                if (actual != actor or entry.key not in current
                        or current[entry.key].fingerprint != entry.fingerprint
                        or self.bridge.store().binding(actor) != binding):
                    return {"status": "stale"}
                reply = "\n".join(lines)[:2700] + "\n" + executors.copy("help")
            elif not entry:
                if operation == "start":
                    self.bridge.store().defer(actor, update, ingress.owner_text, requested, workplace, dialog)
                return {"status": "choose_executor", "message": executors.copy("choose_first")}
            elif (workplace is not None and workplace != binding.project) or (dialog is not None and dialog != binding.dialog):
                if operation == "start":
                    self.bridge.store().defer(actor, update, ingress.owner_text, requested, workplace, dialog)
                return {"status": "choose_workspace", "message": executors.copy("choose_first")}
            elif operation == "status":
                reply = await self.bridge.status(source, actor, entry, binding)
            elif operation in MUTATIONS:
                if operation not in entry.operations:
                    return {"status": "unsupported", "message": executors.copy("unsupported")}
                reply = await self.bridge.prepare(source, actor, entry, binding, operation, text, update, ingress.deliver)
            else:
                return {"status": "invalid"}
            delivered = await ingress.deliver(reply)
            return {"status": "delivered" if delivered else "delivery_failed"}
        except Refused:
            return {"status": "refused"}
        except executors.FAILURES:
            return {"status": "unavailable"}
