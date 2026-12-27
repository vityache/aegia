"""Owner-authorized executor actions shared by Telegram commands and agent tools."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import logging
import re
import sqlite3
from threading import Lock
from time import monotonic
from uuid import NAMESPACE_URL, uuid4, uuid5

from agent.i18n import t

from . import channels, task_budget
from .executor_contract import Refused, Unavailable, checked_id
from .executor_registry import MUTATIONS, Registry
from .executor_store import Binding, Store
from .profile import home
from .words import means, tr

log = logging.getLogger(__name__)
FAILURES = (Unavailable, OSError, sqlite3.Error, TimeoutError, ValueError, TypeError)
TERMINAL = frozenset({"completed", "interrupted", "failed"})
PRIVATE_RESULT = "Локальный ответ исполнителя."
SENSITIVE = re.compile(
    r"(?im)```[\s\S]*?(?:```|\Z)|-----BEGIN [^-]+-----[\s\S]*?(?:-----END [^-]+-----|\Z)"
    r"|\b(?:authorization|token|password|passwd|secret|api[ _-]?key|токен|пароль|секрет)\b[^\n]*"
    r"|\b(?:sk|ghp|github_pat|xox[baprs]|AIza)[_-]?[A-Za-z0-9_-]{12,}"
    r"|\b\d{7,}:\S{16,}|(?:https?://|(?:~|\.{1,2})?/|[A-Za-z]:\\)[^\s]*"
    r"|\b[A-Za-z0-9_+=-]{24,}\b|\b[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}\b"
)


def copy(key, **kwargs):
    return t("aegia.executors." + key, **kwargs)


def safe_text(value, size):
    if not isinstance(value, str):
        return ""
    value = SENSITIVE.sub("…", value[:32_000])
    value = "".join(c for c in value if c in "\n\t" or (c.isprintable() and c not in "<>[]`"))
    return value.replace("MEDIA:", "MEDIA∶").strip()[:size]


def owner(source, settings):
    owners = settings.get("owners")
    user = str(source.get("user_id") or "")
    if (channels.own(source) and source.get("chat_type") == "dm"
            and not any(source.get(k) for k in ("is_bot", "thread_id", "shared_session", "profile"))
            and user.isdecimal() and user == str(source.get("chat_id"))
            and isinstance(owners, list) and user in {str(value) for value in owners}):
        return user
    return None


@dataclass(frozen=True)
class Draft:
    actor: str
    binding: Binding
    operation: str
    text: str
    update: str
    expires: float
    loop: asyncio.AbstractEventLoop | None = None
    deliver: object = None
    expected_turn: str | None = None


class Executors:
    def __init__(self, settings, ask, *, registry=None, store_path=None):
        self.settings = settings
        self.ask = ask
        self.registry = registry or Registry()
        self.store_path = store_path
        self.drafts = OrderedDict()
        self.draft_lock = Lock()
        self.watchers = {}

    def store(self):
        return Store(self.store_path or home() / "plugin-data/aegia/codex.sqlite3")

    def access(self, source):
        settings = self.settings()
        actor = owner(source, settings)
        return actor, self.registry.entries(settings) if actor else {}

    @staticmethod
    def selected(entries, binding, requested=None):
        if not binding or (requested is not None and requested != binding.executor):
            return None
        entry = entries.get(binding.executor)
        if entry and binding.target and binding.target == entry.target(binding.project):
            return entry
        return None

    def fresh(self, source, actor, binding):
        actual_actor, entries = self.access(source)
        return actual_actor == actor and self.selected(entries, binding) and self.store().binding(actor) == binding

    @staticmethod
    def budget():
        try:
            day = next((p for p in task_budget.Ledger().periods() or () if p.scope == "day"), None)
            remaining = f"${day.remaining:f}" if day and day.remaining is not None else copy("amount_unknown")
        except (OSError, sqlite3.Error, ValueError):
            remaining = copy("amount_unknown")
        return copy("aegia_budget", amount=remaining)

    @staticmethod
    def name(dialog):
        return safe_text(dialog.name, 75) or copy("unnamed")

    @staticmethod
    def result(turn):
        if turn and turn.state == "completed":
            return safe_text(turn.result, 1450) or copy("no_result")
        return copy(turn.state if turn and turn.state in {"running", "failed", "interrupted"} else "no_result")

    def describe(self, entry, binding, dialog):
        args = dict(executor=entry.adapter.label, project=binding.project)
        if dialog is None:
            reply = copy("project_ready", **args)
        else:
            state = dialog.state if dialog.state in {"approval", "running", "idle", "unloaded", "failed"} else "unknown"
            reply = copy("summary", **args, name=self.name(dialog), dialog=dialog.id, status=copy(state),
                         result=self.result(dialog.turns[-1] if dialog.turns else None))
        if entry.write_enabled and binding.active:
            hint = "mode_on" if "steer" in entry.operations else "mode_on_start"
            reply += "\n" + copy(hint, code=binding.revision[:12])
        return reply

    async def read(self, session, entry, binding):
        project = entry.cwd(binding.project)
        if project is None:
            raise Refused
        dialog = await session.read(project, binding.dialog)
        if dialog.id != binding.dialog or dialog.project != project:
            raise Refused
        return dialog

    async def list(self, entry, project):
        cwd = entry.cwd(project)
        if cwd is None:
            raise Refused
        async with entry.adapter.open() as session:
            return [item for item in (await session.list(cwd))[:12]
                    if item.project == cwd and checked_id(item.id)]

    async def status(self, source, actor, entry, binding):
        if "status" not in entry.operations:
            return copy("unsupported")
        async with entry.adapter.open() as session:
            try:
                _, quota = await session.allowance()
            except (Unavailable, Refused):
                quota = "quota_unknown"
            dialog = await self.read(session, entry, binding) if binding.dialog else None
        if not self.fresh(source, actor, binding):
            return copy("stale")
        deferred = self.store().deferred(actor, binding) if entry.write_enabled and binding.active else None
        return "\n".join(filter(None, (tr(PRIVATE_RESULT), self.describe(entry, binding, dialog),
                                       copy(quota, executor=entry.adapter.label), self.budget(),
                                       copy("mode_deferred", code=binding.revision[:12]) if deferred else "",
                                       "" if entry.write_enabled else copy("read_only"))))

    def command(self, raw_args, *, source=None, executor=None, **_kwargs):
        source = source if isinstance(source, dict) else source.to_dict() if source else {}
        try:
            actor, entries = self.access(source)
            if not actor:
                return copy("owner_only")
            args = raw_args.strip().split(maxsplit=1)
            store = self.store()
            binding = store.binding(actor)
            entry = self.selected(entries, binding, executor)
            if args and args[0].casefold() == "confirm" and len(args) == 2:
                return self.confirm(source, actor, entry, binding, args[1])
            action = next((name for name in ("exit", "status") if len(args) == 1 and means(name, args[0])), None)
            if not action:
                choices = [("choose", "choose"), ("status", "status"), ("exit", "exit")]
                if entry:
                    choices.extend((key, "action_" + key) for key in ("new", "stop") if key in entry.operations)
                action = self.ask(copy("menu") + "\n" + self.budget(),
                                  [{"value": key, "label": copy(label)} for key, label in choices])
            if self.access(source)[0] != actor or self.store().binding(actor) != binding:
                return copy("stale")
            if action == "exit":
                if binding and (executor is None or binding.executor == executor):
                    if not store.choose(actor, binding.executor, binding.target, binding.project,
                                        binding.dialog, False, binding):
                        return copy("stale")
                return copy("mode_off")
            if action == "status":
                return asyncio.run(self.status(source, actor, entry, binding)) if entry else copy("choose_first")
            if action in {"new", "stop"} and entry and action in entry.operations:
                return asyncio.run(self.prepare(source, actor, entry, binding, action, "",
                                                "menu-" + uuid4().hex))
            if action == "choose":
                return self.choose(source, actor, entries, binding, executor)
            return copy("help")
        except Refused:
            return copy("rejected")
        except FAILURES:
            return copy("unavailable") + "\n" + self.budget()

    def choose(self, source, actor, entries, binding, requested):
        candidates = [entry for key, entry in entries.items() if (requested is None or key == requested)
                      and "list" in entry.operations]
        if not candidates:
            return copy("disabled")
        key = candidates[0].key if len(candidates) == 1 else self.ask(
            copy("choose_executor"), [{"value": e.key, "label": e.adapter.label} for e in candidates])
        entry = next((option for option in candidates if option.key == key), None)
        if entry is None:
            return copy("choose_first")
        project = next(iter(entry.projects)) if len(entry.projects) == 1 else self.ask(
            copy("projects"), [{"value": label, "label": label} for label in entry.projects])
        if project not in entry.projects:
            return copy("choose_first")
        rows = asyncio.run(self.list(entry, project))
        choice = self.ask(copy("dialogs", executor=entry.adapter.label, project=project), [
            {"value": f"dialog-{index}", "label": f"{self.name(item)} ({item.id[-8:]})"}
            for index, item in enumerate(rows)
        ] + [{"value": "project", "label": copy("project_only")}])
        selected = next((item for index, item in enumerate(rows) if choice == f"dialog-{index}"), None)
        if selected is None and choice != "project":
            return copy("help")
        executor_id, configured = self.access(source)
        live_entry = configured.get(entry.key)
        if executor_id != actor or live_entry is None or live_entry.target(project) != entry.target(project):
            return copy("stale")
        if selected is None and entry.write_enabled and getattr(entry.adapter, "project_tasks", False):
            async def create_project_dialog():
                async with entry.adapter.open() as session:
                    return await session.create(entry.projects[project])

            selected = asyncio.run(create_project_dialog())
        if not self.store().choose(actor, entry.key, entry.target(project), project,
                                   selected.id if selected else None, True, binding):
            return copy("stale")
        return asyncio.run(self.status(source, actor, entry, self.store().binding(actor)))

    async def prepare(self, source, actor, entry, binding, operation, text, update, deliver=None):
        if not self.fresh(source, actor, binding) or not binding.active:
            return copy("stale")
        if operation not in entry.operations:
            return copy("unsupported" if entry.write_enabled else "read_only")
        if operation != "new" and not binding.dialog:
            return copy("choose_first")
        if operation in ("start", "steer") and not 0 < len(text.encode()) <= 8000:
            return copy("text_length")
        expected_turn = None
        if operation in ("stop", "steer"):
            async with entry.adapter.open() as session:
                dialog = await self.read(session, entry, binding)
            expected_turn = self.owned_turn(actor, binding, dialog)
            if not expected_turn:
                return copy("no_owned_turn")
        shown_text = safe_text(text, 1500)
        if text and (len(text) > 1500 or shown_text != text.strip()):
            # A hidden portion of an instruction must never ride on a confirmation.
            return copy("use_direct")
        key = uuid4().hex[:16]
        draft = Draft(actor, binding, operation, text, update, monotonic() + 180,
                      asyncio.get_running_loop() if deliver else None, deliver, expected_turn)
        with self.draft_lock:
            while self.drafts and (len(self.drafts) >= 64 or next(iter(self.drafts.values())).expires <= monotonic()):
                self.drafts.popitem(last=False)
            self.drafts[key] = draft
        return copy("confirm", action=copy("action_" + operation), executor=entry.adapter.label,
                    project=binding.project, dialog=binding.dialog or copy("project_only"), turn=expected_turn or "—",
                    text=shown_text, code=key)

    def confirm(self, source, actor, entry, binding, key):
        with self.draft_lock:
            draft = self.drafts.get(key)
            if not (draft and draft.actor == actor and draft.binding == binding and draft.expires > monotonic() and entry):
                return copy("stale")
            self.drafts.pop(key)
        call = self.act(source, actor, entry, binding, draft.update, draft.operation, draft.text, draft.deliver,
                        expected_turn=draft.expected_turn)
        if draft.loop and draft.loop.is_running():
            return asyncio.run_coroutine_threadsafe(call, draft.loop).result(timeout=24)
        return asyncio.run(call)

    def owned_turn(self, actor, binding, dialog):
        owned = {turn for _, turn in self.store().pending(actor, binding)}
        active = [turn.id for turn in dialog.turns if turn.state == "running"]
        return active[0] if len(active) == 1 and active[0] in owned else None

    async def submit_project(self, source, actor, entry, binding, project, dialog, workspace, update, text, deliver):
        if "start" not in entry.operations:
            return copy("read_only")
        store = self.store()
        if store.attempted(actor, update):
            return copy("repeat")
        selected = self.selected({entry.key: entry}, binding, entry.key)
        same_project = selected and binding.active and binding.project == project and binding.dialog
        if dialog is not None and (workspace == "new" or not same_project or dialog != binding.dialog):
            return copy("choose_first")
        if workspace == "selected" and not same_project:
            return copy("choose_first")
        if workspace == "new" or not same_project:
            if binding and store.pending(actor, binding):
                return copy("busy")
            cwd = entry.cwd(project)
            if cwd is None:
                return copy("rejected")
            async with entry.adapter.open() as session:
                created = await session.create(cwd)
            if created.project != cwd:
                return copy("rejected")
            if not store.choose(actor, entry.key, entry.target(project), project, checked_id(created.id), True, binding):
                return copy("stale")
            binding = store.binding(actor)
        return await self.act(source, actor, entry, binding, update, "start", text, deliver)

    async def act(self, source, actor, entry, binding, update, operation, text, deliver=None, expected_turn=None):
        if not binding.active or operation not in entry.operations or operation not in MUTATIONS:
            return copy("unsupported" if entry.write_enabled else "read_only")
        if operation != "new" and not binding.dialog:
            return copy("choose_first")
        if operation in ("start", "steer") and not 0 < len(text.encode()) <= 8000:
            return copy("text_length")
        store = self.store()
        if store.attempted(actor, update):
            return copy("repeat")
        try:
            async with asyncio.timeout(22), entry.adapter.open() as session:
                project = entry.cwd(binding.project)
                if project is None:
                    return copy("rejected")
                if operation != "stop":
                    allowed, notice = await session.allowance()
                    if not allowed:
                        return copy(notice, executor=entry.adapter.label)
                current = await self.read(session, entry, binding) if operation != "new" else None
                turn = None
                if operation == "start":
                    if current.state not in ("idle", "unloaded") or any(t.state == "running" for t in current.turns):
                        return copy("busy")
                    await session.prepare_start(project, current.id)
                if operation in ("stop", "steer"):
                    turn = self.owned_turn(actor, binding, current)
                    if not turn or (expected_turn is not None and turn != expected_turn):
                        return copy("no_owned_turn")
                if not self.fresh(source, actor, binding):
                    return copy("stale")
                why = store.claim(actor, update, operation, binding, turn)
                if why:
                    return copy(why)
                dialog = binding.dialog
                request_id = str(uuid5(NAMESPACE_URL, f"{actor}/{binding.revision}/{update}"))
                try:
                    if operation == "new":
                        created = await session.create(project)
                        if created.project != project:
                            raise Refused
                        dialog = checked_id(created.id)
                    elif operation == "start":
                        turn = checked_id(await session.start(dialog, text, request_id))
                    elif operation == "steer":
                        await session.steer(dialog, turn, text, request_id)
                    else:
                        await session.stop(dialog, turn)
                    store.finish(actor, update, "accepted", dialog=dialog, turn=turn)
                except asyncio.CancelledError:
                    store.finish(actor, update, "uncertain")
                    raise
                except (Refused, *FAILURES):
                    store.finish(actor, update, "uncertain")
                    return copy("uncertain")
                if operation == "new":
                    if not store.choose(actor, entry.key, binding.target, binding.project, dialog, True, binding):
                        return copy("stale")
                    return self.describe(entry, store.binding(actor), created)
                if deliver:
                    self.watch(source, actor, entry, binding, deliver)
                return copy({"start": "started", "steer": "steered", "stop": "stopping"}[operation],
                            executor=entry.adapter.label, project=binding.project, dialog=dialog, turn=turn)
        except Refused as exc:
            if exc.args == ("executor_busy",):
                return copy("busy")
            return copy("resume_refused" if exc.args == ("resume_refused",) else "rejected")
        except FAILURES:
            return copy("unavailable")

    async def direct(self, source, update, text, deliver):
        command, _, payload = text.partition(" ")
        if command not in {">", ">>"}:
            return None
        code, _, instruction = payload.partition(" ")
        actor, entries = self.access(source)
        if not actor:
            return None
        binding = self.store().binding(actor)
        entry = self.selected(entries, binding)
        if not entry or not binding.active or code != binding.revision[:12]:
            return copy("stale")
        operation = "steer" if command == ">>" else "start"
        store = self.store()
        deferred = store.deferred(actor, binding) if operation == "start" and not instruction.strip() else None
        request = deferred[1] if deferred else instruction.strip()
        reply = await self.act(source, actor, entry, binding, update, operation, request, deliver)
        if deferred and store.awaiting_result(actor, update):
            store.clear_deferred(actor, deferred[0])
        return reply

    def watch(self, source, actor, entry, binding, deliver):
        if not binding.dialog or not self.store().pending(actor, binding):
            return
        key = (actor, binding.executor, binding.dialog, binding.revision)
        if key not in self.watchers:
            task = asyncio.create_task(self.watch_turns(source, actor, entry, binding, deliver))
            self.watchers[key] = task
            task.add_done_callback(lambda _: self.watchers.pop(key, None))

    async def watch_turns(self, source, actor, entry, binding, deliver):
        store = self.store()
        approval = False
        deadline = monotonic() + 300
        try:
            while monotonic() < deadline and self.fresh(source, actor, binding):
                pending = store.pending(actor, binding)
                if not pending:
                    return
                try:
                    async with entry.adapter.open() as session:
                        current = await self.read(session, entry, binding)
                except Unavailable:
                    await asyncio.sleep(4)
                    continue
                if not self.fresh(source, actor, binding):
                    return
                if not approval and current.state == "approval":
                    approval = True
                    await deliver(copy("approval"))
                by_id = {row.id: row for row in current.turns}
                for update, turn in pending:
                    row = by_id.get(turn)
                    if row and row.state in TERMINAL and store.claim_result(actor, binding, update, turn):
                        message = copy("finished", executor=entry.adapter.label, project=binding.project,
                                       dialog=binding.dialog, turn=turn, result=self.result(row))
                        if row.files:
                            await deliver(message, files=row.files)
                        else:
                            await deliver(message)
                await asyncio.sleep(2)
        except (Refused, *FAILURES):
            log.info("Executor result remains available through the selected dialog status")
