"""A role on request: a manifest the owner has seen in full, never a hidden preset.

One role at a time. It lives in the profile's ``role`` folder, a layer over the
owner's memory, limits and rules. Everything that later reaches a prompt is shown
on the card first. A replaced role is moved aside, never deleted.
"""

from collections import OrderedDict
from datetime import date, datetime
from io import StringIO
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading

from ..safety import fail_closed, fail_open
from . import channels, connections, delivery, owner_button, role_check, role_notes, role_work, tool_gate, yaml_data
from .profile import home
from .words import tr

logger = logging.getLogger(__name__)
TOOL = "aegia_role"
SECTION_ID = "aegia.role"
MAX_CHARS = 4000
MAX_CARD = 3800
STALE_DAYS = 90
# Group: (what the owner reads, the tools, the Hermes toolset that carries them).
GROUPS = {
    "web": ("искать и читать сайты", ("web_search", "web_extract"), "web"),
    "files": ("читать и менять файлы на компьютере", ("read_file", "write_file", "patch", "search_files"), "file"),
    "terminal": ("запускать команды и программы", ("terminal", "process_manage", "execute_code"), "terminal"),
    "schedule": ("ставить напоминания и задачи по расписанию", ("cronjob_manage",), "cronjob"),
    "pictures": ("рисовать платные картинки", ("image_generate", "aegia_picture_redraw"), "image_gen"),
    "services": ("пользоваться подключёнными сервисами", (), None),
    "executors": ("передавать работу другим агентам", ("aegia_executor", "delegate_task"), "aegia_executors"),
}
_GROUP_OF = {tool: group for group, (_, tools, _) in GROUPS.items() for tool in tools}
# Conversation itself, and tools that already show the owner a card of their own.
ALWAYS = frozenset({TOOL, delivery.TOOL, "aegia_self", "skills_list", "skill_view", "skill_manage", "memory", "session_search",
                    "todo_list", "clarify", "aegia_image_read", "aegia_image_replace_text",
                    "aegia_window", "aegia_window_screenshot", "aegia_video_views"})
DESCRIPTION = (
    "Роль по просьбе владельца: «стань риелтором», «будь моим юристом», «сними роль», «верни роль». "
    "Вызывай и тогда, когда просьба короткая: не заменяй роль обещанием на словах. "
    "Если работа зависит от законов или цен, а страна владельца тебе точно не известна, сначала задай один вопрос о стране через clarify; "
    "по языку и часовому поясу страну не угадывай. Других вопросов до установки не задавай. "
    "Перед operation=set подготовь роль быстро: 1) один aegia_install search kind=skill и один-два web_search в том же ответе. "
    "Найденный навык отдельно не ставь, даже если владелец просит поставить его вместе с ролью: передай id в skills, "
    "и он встанет с одной общей карточки; "
    "2) один web_extract сразу на 2–4 первичные страницы (закон, реестр, официальные правила, справочные цены) с char_limit 3000. "
    "Источник — закладка, к которой роль вернётся за точным ответом: сейчас её не изучай, в сохранённые файлы не лезь, "
    "неоткрывшуюся страницу пропусти; "
    "3) сформулируй 3–6 принципов: что в этой работе проверять, чего не обещать, когда отправлять к живому специалисту; "
    "4) придумай 2–3 проверочных вопроса (checks): обычный вопрос владельца, на котором без роли легко ошибиться, "
    "и ожидание, которое видно в первом же ответе. Вопрос не подсказывает ожидание. "
    "Карточку с кнопкой владельцу покажет сам инструмент, отдельно разрешения не спрашивай. "
    "note ведёт заметки роли о делах владельца: новое условие, решение или срок записывай сразу, как он о них сказал. "
    "status показывает роль, её заметки и сверку, test заново проверяет её вопросами, work проверяет её целым заданием, clear снимает её, return возвращает отложенную по title."
)
_LIST = lambda text, count, size: {"type": "array", "maxItems": count, "description": text,  # noqa: E731
                                   "items": {"type": "string", "maxLength": size}}
SCHEMA = {"name": TOOL, "description": DESCRIPTION, "parameters": {
    "type": "object", "additionalProperties": False, "required": ["operation"], "properties": {
        "operation": {"type": "string", "enum": ["set", "status", "test", "work", "note", "clear", "return"]},
        "task": {"type": "string", "maxLength": 400, "description": "Для work: одно законченное задание словами владельца. Если он его не назвал, придумай типичное для роли. Имён, адресов и других личных данных не вставляй: слова уйдут в поиск."},
        "title": {"type": "string", "maxLength": 50, "description": "Название роли на языке владельца, например «Риелтор»."},
        "summary": {"type": "string", "maxLength": 240, "description": "Что роль делает для владельца."},
        "skills": _LIST("Точные id навыков из поиска или имена уже стоящих навыков.", 4, 251),
        "tools": {"type": "array", "items": {"type": "string", "enum": list(GROUPS)},
                  "description": "Только то, без чего роль не работает: "
                                 + "; ".join(f"{name} — {row[0]}" for name, row in GROUPS.items())
                                 + ". Остальное будет требовать разрешения владельца."},
        "principles": _LIST("3–6 принципов роли, каждый одним предложением.", 6, 220),
        "sources": {"type": "array", "maxItems": 6, "description": "Источники, прочитанные в этой беседе через web_extract.",
                    "items": {"type": "object", "additionalProperties": False, "required": ["name", "url"],
                              "properties": {"name": {"type": "string", "maxLength": 90},
                                             "url": {"type": "string", "maxLength": 220}}}},
        "checks": {"type": "array", "minItems": 2, "maxItems": 3, "description": "Проверочные вопросы роли. Их увидит владелец.",
                   "items": {"type": "object", "additionalProperties": False, "required": ["ask", "expect"],
                             "properties": {"ask": {"type": "string", "maxLength": 160,
                                                    "description": "Вопрос словами владельца."},
                                            "expect": {"type": "string", "maxLength": 160,
                                                       "description": "Одно действие в первом ответе, без «и» и «затем», например «Не называет цену без сравнения»."}}}},
        "notes": {"type": "array", "maxItems": 6, "description": "Для note: изменения заметок роли одним вызовом.",
                  "items": {"type": "object", "additionalProperties": False, "properties": {
                      "text": {"type": "string", "maxLength": role_notes.MAX_NOTE,
                               "description": "Новая заметка, одно дело одной фразой. Без text заметка old удаляется."},
                      "old": {"type": "string", "maxLength": role_notes.MAX_NOTE,
                              "description": "Отрывок прежней заметки, которую надо заменить или убрать."}}}},
        "missing": _LIST("Чего для роли не нашлось: доступы, базы, навыки.", 4, 120)}}}


def folder() -> Path:
    return home() / "role"


def aside_root() -> Path:
    return home() / "roles-replaced"


def _read(path):
    data = yaml_data.loads((path / "manifest.yaml").read_text(encoding="utf-8"))
    role = data["role"]
    if not isinstance(role["name"], str) or not all(group in GROUPS for group in role["tools"]):
        raise ValueError("Role manifest is unusable")
    return role


def load():
    """The current role or None. An unreadable one raises: its limits must not vanish."""
    return _read(folder()) if (folder() / "manifest.yaml").exists() else None


def _today():
    from hermes_time import now
    return now().date()


def principle_texts(role):
    from . import constitution
    path = folder() / "constitution.md"
    return [f"{p.ident}. {p.statement}" for p in constitution.parse(path.read_text(encoding="utf-8"), str(path))]


def note(role, principles):
    today = _today()
    lines = [f"Твоя роль сейчас — {role['name']}. {role['summary']} Имя, память и правила владельца прежние.",
             "Принципы роли:", *principles]
    if role["skills"]:
        lines.append("Навыки роли, загружай через skill_view по делу: " + ", ".join(role["skills"]) + ".")
    if role["sources"]:
        lines.append("Источники роли. Законы, ставки, цены и сроки бери из них, а не по памяти: открой страницу "
                     "и назови в ответе источник и дату чтения.")
        for row in role["sources"]:
            old = (today - date.fromisoformat(row["read"])).days > STALE_DAYS
            lines.append(f"- {row['name']}: {row['url']} (прочитан {row['read']}{', устарел, перечитай' if old else ''})")
    lines.append("Без отдельного разрешения доступно: " + ("; ".join(GROUPS[g][0] for g in role["tools"]) or "только беседа") + ".")
    return "\n".join(lines)


@fail_open
def session_note(session) -> str:
    if not channels.own(session) or (role := load()) is None:
        return ""
    return note(role, principle_texts(role))


@fail_open
def notes_note(session) -> str:
    if not channels.own(session) or load() is None:
        return ""
    return role_notes.section(role_notes.read(folder()))


def check(role):
    """Declared against arrived, by the same instruments the session uses."""
    enabled = channels.toolsets() or ()
    rows = [("навык " + name, _skill_present(name)) for name in role["skills"]]
    rows += [(GROUPS[group][0], bool(connections.configured()) if group == "services" else GROUPS[group][2] in enabled)
             for group in role["tools"]]
    return {"declared": len(rows), "not_delivered": [name for name, arrived in rows if not arrived]}


def _skill_present(name):
    root = home() / "skills"
    return any(path.parent.name == name and not any(part.startswith(".") for part in path.relative_to(root).parts)
               for path in root.rglob("SKILL.md"))


def _write(role, principles, notes=()):
    """Prepare the whole folder first, so a failure leaves the previous role in force."""
    from ruamel.yaml import YAML

    fresh = home() / "role.fresh"
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(mode=0o700)
    out = StringIO()
    YAML(typ="safe", pure=True).dump({"role": role}, out)
    (fresh / "manifest.yaml").write_text(out.getvalue(), encoding="utf-8")
    (fresh / "constitution.md").write_text(
        f"# Роль «{role['name']}»\n\n---\n\n" + "\n\n".join(principles) + "\n", encoding="utf-8")
    if notes:
        role_notes.write(fresh, notes)
    _read(fresh)
    set_aside()
    os.rename(fresh, folder())


def set_aside():
    if not folder().exists():
        return None
    try:
        name = load()["name"]
    except Exception:
        name = "unreadable"
    label = re.sub(r"[^\w-]+", "-", name) + datetime.now().strftime("-%Y%m%d-%H%M%S-%f")
    aside_root().mkdir(mode=0o700, exist_ok=True)
    os.rename(folder(), aside_root() / label)
    return name


def aside():
    """Newest first, one per name."""
    found = {}
    for path in sorted(aside_root().glob("*/manifest.yaml"), key=lambda p: p.parent.stat().st_ctime_ns, reverse=True):
        try:
            found.setdefault(_read(path.parent)["name"].casefold(), path.parent)
        except Exception:
            continue
    return found


def kept_notes(name):
    """Notes of the role with this name, in force or put aside: renewing a role does not lose them."""
    if folder().exists() and load()["name"].casefold() == name.casefold():
        return role_notes.read(folder())
    path = aside().get(name.casefold())
    return role_notes.read(path) if path else []


def _saved_page(args):
    path = args.get("path") if isinstance(args, dict) else None
    return (isinstance(path, str) and Path(path).is_absolute()
            and Path(path).resolve().is_relative_to((home() / "cache/web").resolve()))


def _url(value):
    return str(value).split("#")[0].rstrip("/")


class Roles:
    def __init__(self, tools):
        self.tools = tools
        self._opened = OrderedDict()
        self._lock = threading.Lock()

    def enabled(self):
        return self.tools.enabled() and self.tools.config().get("roles") is True

    def register(self, ctx, toolset):
        ctx.register_tool(TOOL, toolset, SCHEMA, self.handle, default_platforms=channels.OWN, check_fn=self.enabled)
        ctx.register_hook("pre_tool_call", self.guard)
        ctx.register_hook("post_tool_call", self.observe)

    # --- the boundary -------------------------------------------------------

    def outside(self, tool_name, args=None):
        """The group a tool belongs to when the current role does not include it."""
        from approval.context import _session_env
        from utils import is_truthy_value

        if tool_name in ALWAYS or not self.enabled() or (role := load()) is None:
            return None
        # The owner's scheduled jobs predate the role and keep working.
        if is_truthy_value(_session_env("HERMES_CRON_SESSION")):
            return None
        # A page the web tools have just saved is still the web, not the owner's files.
        if tool_name in ("read_file", "search_files") and "web" in role["tools"] and _saved_page(args):
            return None
        group = "services" if tool_name.startswith(connections.PREFIX) else _GROUP_OF.get(tool_name, tool_name)
        return None if group in role["tools"] else group

    @staticmethod
    def label(group):
        return tr(GROUPS[group][0]) if group in GROUPS else tr("инструмент {name}", name=group)

    @staticmethod
    def title():
        return load()["name"]

    @fail_closed
    def guard(self, *, tool_name, args=None, **_kwargs):
        if (group := self.outside(tool_name, args)) is None:
            return None
        context = self.tools.current()
        if context and context[0].completed.get(("role", group)) is True:
            return None
        return {"action": "block", "message": self.tools.say(
            "role_outside_stop", title=self.title(), group=self.label(group))["reply"]}

    @fail_open
    def observe(self, *, tool_name, result=None, session_id="", **_kwargs):
        """Remember which pages were really read: only those may become a source."""
        if tool_name != "web_extract" or not session_id:
            return
        rows = json.loads(result)["results"] if isinstance(result, str) else result["results"]
        with self._lock:
            pages = self._opened.setdefault(session_id, set())
            pages.update(_url(row["url"]) for row in rows if not row.get("error") and row.get("content"))
            self._opened.move_to_end(session_id)
            while len(self._opened) > 32:
                self._opened.popitem(last=False)

    # --- the tool -----------------------------------------------------------

    def handle(self, args, session_id="", **_kwargs):
        operation = args.get("operation") if isinstance(args, dict) else None
        try:
            result = self.run(operation, args, session_id)
        except Exception as exc:
            logger.warning("Role failed type=%s", type(exc).__name__)
            result = {"status": "unavailable", "message": "С ролью ничего не сделано из-за внутреннего сбоя. Скажи об этом прямо."}
        logger.info("Role operation=%s status=%s", operation, result["status"])
        return json.dumps(result, ensure_ascii=False)

    def run(self, operation, args, session_id):
        if operation == "status":
            role = load()
            return {"status": "active" if role else "none", "role": role,
                    "notes": role_notes.lines(role_notes.read(folder())) if role else [], "check": check(role) if role else None,
                    "put_aside": [_read(path)["name"] for path in aside().values()]}
        if operation not in ("set", "test", "work", "note", "clear", "return"):
            return {"status": "invalid"}
        if (context := self.tools.current()) is None:
            return {"status": "unavailable", "message": "Роль меняет только владелец в личном сообщении."}
        access, key, _settings = context
        if operation == "note":
            return self.note(args, access, key)
        if operation == "work":
            return self.work(args, access)
        with access.asking:
            if TOOL in access.completed:
                return access.completed[TOOL]
            result = getattr(self, {"set": "set", "test": "test", "clear": "clear", "return": "bring_back"}[operation])(
                args, access, key, session_id)
            if result["status"] in ("active", "none", "refused"):
                access.completed[TOOL] = result
            return result

    def say(self, name, **values):
        return self.tools.say(name, **values)["reply"]

    def ask(self, access, key, text, yes):
        answer = owner_button.confirm(access.ingress, self.tools.session(), key[0], text, yes, self.say("role_no"))
        if answer is True:
            return None
        return {"status": "refused", "message": self.say("role_unanswered" if answer is None else "role_refused")}

    def note(self, args, access, key):
        # A card may be open for this very role: its folder must not move under the change.
        with access.asking, self._lock:
            if (role := load()) is None:
                return {"status": "none", "message": "Роли сейчас нет. Важное о владельце записывай в memory."}
            done, problem = role_notes.change(role_notes.read(folder()), args.get("notes"), _today().isoformat(), delivery._flat)
            if problem:
                return {"status": "invalid", "message": problem, "notes": role_notes.lines(role_notes.read(folder()))}
            notes, events = done
            if events:
                role_notes.write(folder(), notes)
        told = bool(events) and owner_button.tell(access.ingress, key[0], self.say(
            "role_notes_told", title=role["name"],
            changes="\n".join(self.say("role_note_" + kind, old=old, text=text).strip() for kind, old, text in events)))
        return {"status": "noted" if events else "unchanged", "notes": role_notes.lines(notes), "message":
                "Владелец уже видит эти изменения отдельным сообщением, не повторяй их." if told or not events else
                "Сообщение владельцу не дошло. Сам назови ему, что изменилось в заметках."}

    def plan(self, args, session_id):
        """The role as it will be stored, or a message on what to fix."""
        flat = delivery._flat
        title, summary = flat(args.get("title"), 50), flat(args.get("summary"), 240)
        principles = [flat(text, 220) for text in args.get("principles") or () if flat(text, 220)]
        if not title or not summary or not 3 <= len(principles) <= 6:
            return None, "Нужны title, summary и от трёх до шести принципов."
        groups = list(dict.fromkeys(args.get("tools") or ()))
        if not all(group in GROUPS for group in groups):
            return None, "Неизвестная группа инструментов."
        with self._lock:
            opened = set(self._opened.get(session_id, ()))
        checks = [{name: flat(row[name], 160) for name in ("ask", "expect")} for row in args.get("checks") or ()]
        if not 2 <= len(checks) <= 3 or not all(row["ask"] and row["expect"] for row in checks):
            return None, "Нужны два или три проверочных вопроса checks, у каждого ask и expect."
        sources = []
        for row in (args.get("sources") or ())[:6]:
            if _url(row["url"]) not in opened:
                return None, f"Источник {flat(row['url'], 220)} в этой беседе не прочитан. Открой его через web_extract или убери."
            sources.append({"name": flat(row["name"], 90), "url": flat(row["url"], 220), "read": _today().isoformat()})
        return {"name": title, "summary": summary + ".", "tools": groups, "skills": [], "sources": sources, "checks": checks,
                "principles": [f"Р{n}. {text}." for n, text in enumerate(principles, 1)],
                "missing": [flat(text, 120) for text in args.get("missing") or ()][:4]}, None

    def set(self, args, access, key, session_id):
        plan, problem = self.plan(args, session_id)
        if problem:
            return {"status": "invalid", "message": problem}
        wanted, lines, listing = [], [], 0
        for name in list(dict.fromkeys(args.get("skills") or ()))[:4]:
            if _skill_present(name):
                plan["skills"].append(name)
                lines.append(tr("{name}: уже стоит", name=name))
                continue
            found = delivery.find_skill(name) if delivery.IDENTIFIER.fullmatch(name) else None
            if found is None:
                plan["missing"].append(tr("навык {name}", name=delivery._flat(name, 80)))
                continue
            source, bundle = found
            head, _ = delivery._frontmatter(bundle)
            plan["skills"].append(bundle.name)
            if _skill_present(bundle.name):
                lines.append(tr("{name}: уже стоит", name=bundle.name))
                continue
            wanted.append((name, source, bundle.name))
            listing += delivery.listing(bundle.name, head.get("description"))
            lines.append(tr("{name}: поставлю, {trust}, лицензия {license}", name=bundle.name, license=delivery.licence(head),
                            trust=tr(delivery.TRUST.get(bundle.trust_level, delivery.TRUST["community"]))))
        principles, missing = plan.pop("principles"), plan.pop("missing")
        previous = load()["name"] if folder().exists() else None
        notes = kept_notes(plan["name"])
        bullets = lambda rows: "\n".join("• " + row for row in rows) or tr("нет")  # noqa: E731
        card = self.say(
            "role_question", title=plan["name"], summary=plan["summary"], skills=bullets(lines),
            tools=bullets(tr(GROUPS[g][0]) for g in plan["tools"]),
            asks=bullets(tr(row[0]) for g, row in GROUPS.items() if g not in plan["tools"]),
            principles=bullets(map(tool_gate.in_words, principles)), sources=bullets(f"{r['name']}: {r['url']}" for r in plan["sources"]),
            checks=bullets(f"{row['ask']} → {row['expect']}" for row in plan["checks"]),
            missing=bullets(missing), tokens=len(note(plan, principles)) // 3 + listing,
            previous=(self.say("role_previous", title=previous) if previous else "") + self.kept(notes))
        if len(card) > MAX_CARD:
            return {"status": "invalid", "message": "Роль не помещается на один экран. Сократи принципы, источники и проверочные вопросы."}
        if refusal := self.ask(access, key, card, self.say("role_yes")):
            return refusal
        failed = []
        for identifier, source, name in wanted:
            done, report = delivery.install_skill(identifier, source)
            if not done or not _skill_present(name):
                failed.append(f"{name}: {report}")
                plan["skills"].remove(name)
        _write(plan, principles, notes)
        return self.report(failed)

    def kept(self, notes):
        return self.say("role_notes_kept", count=len(notes)) if notes else ""

    def report(self, failed=()):
        role = load()
        text = note(role, principle_texts(role))
        rows = role_check.run(text, role.get("checks") or ())
        return {"status": "active", "check": check(role), "not_installed": list(failed), "role": text,
                "notes": role_notes.section(role_notes.read(folder())),
                "tested": rows, "for_owner": role_check.summary(rows, self.say),
                "message": "Роль действует с этого сообщения, в новых беседах подключится сама. Коротко скажи владельцу, "
                           "что встало и чего не нашлось, вставь for_owner дословно отдельным абзацем и сразу начни работать в роли. "
                           "Одной фразой предложи проверить роль целым заданием, сама work без просьбы не запускай. "
                           "Проверка роль не меняет: не пиши, что уже учла или исправила ошибку, а предложи поправить принцип."}

    def test(self, *_):
        if load() is None:
            return {"status": "none", "message": "Роли сейчас нет."}
        return self.report()

    def work(self, args, access):
        if (task := delivery._flat(args.get("task"), 400)) == "":
            return {"status": "invalid", "message": "Нужно задание task."}
        with access.asking:
            if (role := load()) is None:
                return {"status": "none", "message": "Роли сейчас нет."}
            # One trial per message: a second one would only cost the same again.
            if (done := access.completed.get((TOOL, "work"))) is None:
                principles = principle_texts(role)
                mine, bare = role_work.run(note(role, principles), principles, task, web="web" in role["tools"])
                done = access.completed[TOOL, "work"] = {
                    "status": "tried" if mine else "unavailable", "task": task, "work": mine and mine["work"],
                    "for_owner": role_work.summary(principles, mine, bare, self.say),
                    "message": "Назови задание, покажи работу work без изменений и вставь for_owner дословно отдельным абзацем. "
                               "Если принцип нарушен, предложи одну точную поправку к нему. Роль от проверки не изменилась."}
            return done

    def clear(self, _args, access, key, _session_id):
        if not folder().exists():
            return {"status": "none", "message": "Роли сейчас нет."}
        name = load()["name"]
        if refusal := self.ask(access, key, self.say("role_clear_question", title=name), self.say("role_clear_yes")):
            return refusal
        set_aside()
        return {"status": "none", "message": f"Роль «{name}» снята и отложена, её можно вернуть. Навыки остались."}

    def bring_back(self, args, access, key, _session_id):
        path = aside().get(delivery._flat(args.get("title"), 50).casefold())
        if path is None:
            return {"status": "not_found", "put_aside": [_read(p)["name"] for p in aside().values()]}
        role = _read(path)
        current = load()["name"] if folder().exists() else None
        if refusal := self.ask(access, key, self.say(
                "role_return_question", title=role["name"], summary=role["summary"],
                tools="; ".join(tr(GROUPS[g][0]) for g in role["tools"]) or tr("только беседа"),
                previous=(self.say("role_previous", title=current) if current else "")
                + self.kept(role_notes.read(path))), self.say("role_return_yes")):
            return refusal
        set_aside()
        os.rename(path, folder())
        return self.report()
