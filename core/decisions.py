"""Let the owner of this turn decide a stopped step; the hook stays the gate.

Hermes bounds ``pre_tool_call`` at 30 seconds, so nobody can be waited for there.
Execution middleware runs before that hook and has no bound. It asks, and leaves a
single-use consent for this very call and these very arguments. Without a consent,
for any reason at all, the hook vetoes the step exactly as before.

After that Hermes looks at the command by itself and may ask again. Its approval transport is
how a plugin answers there: a "yes" given to this very call is passed on while the call lasts.
Anything else is left to Hermes' own card. What Hermes never allows it refuses before asking.
"""

from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
import logging
import threading

from . import approvals, connections, owner_button, plain_step, remembered
from .words import tr

logger = logging.getLogger("aegia")
MAX_STEP = 1500
FILE_STEPS = {"write_file": "Записать файл", "patch": "Изменить файл", "read_file": "Прочитать файл", "search_files": "Искать в файле",
              "cronjob_manage": "Поставить задачу по расписанию"}
GRANTED, REFUSED, UNANSWERED, TOO_LONG = "granted", "refused", "unanswered", "too_long"
_lock = threading.Lock()
_decisions = OrderedDict()
TRANSPORT = "aegia"
_running, _requests = {}, OrderedDict()  # calls allowed and now being made; Hermes' questions about them


def _key(tool_name, args, session_id="", tool_call_id="", **_ids):
    if not session_id or not tool_call_id:
        return None
    body = json.dumps(args, ensure_ascii=False, sort_keys=True)
    return session_id, tool_call_id, tool_name, hashlib.sha256(body.encode()).hexdigest()


def record(outcome, tool_name, args, ids):
    if (key := _key(tool_name, args, **ids)) is None:
        return
    with _lock:
        _decisions[key] = outcome
        while len(_decisions) > 64:
            _decisions.popitem(last=False)


def take(tool_name, args, ids):
    """The owner's word on this exact call, readable once."""
    if (key := _key(tool_name, args, **ids)) is None:
        return None
    with _lock:
        return _decisions.pop(key, None)


def step_text(tool_name, args):
    """What will run, whole. None when it does not fit: nobody approves a hidden tail."""
    from agent.redact import redact_sensitive_text

    from .tool_gate import COMMAND_KEYS

    main = COMMAND_KEYS.get(tool_name)
    if found := connections.of_tool(tool_name):
        title = tr("Сервис {name}, действие {action}", name=found[0], action=found[1])
    else:
        title = tr(FILE_STEPS.get(tool_name, tool_name))
    lines = [args[main].strip() if main else title]
    # A file step is its content too, and a command also depends on its folder.
    lines += [f"{key}: {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
              for key, value in args.items() if key != main]
    text = redact_sensitive_text("\n".join(lines), force=True)
    # Characters that hide or reorder text must be seen, not obeyed.
    text = "".join(c if c.isprintable() or c in "\n\t" else f"\\u{ord(c):04x}" for c in text)
    return text if len(text) <= MAX_STEP else None


def _as_hermes_asks(tool_name, args):
    from agent.redact import redact_approval_display

    if tool_name not in ("terminal", "execute_code"):
        return None
    text = args["command"] if tool_name == "terminal" else f"execute_code <<'PY'\n{args['code']}\nPY"
    return redact_approval_display(text, force=True)


def pre_approval_request(*, surface="", request_id="", command="", session_id="", tool_call_id="", **_):
    """Hermes is about to ask. Only here does it say which call the question is about."""
    if surface != "transport:" + TRANSPORT or not request_id:
        return
    with _lock:
        if command and _running.get((session_id, tool_call_id)) == command:
            _requests[request_id] = True
            while len(_requests) > 64:
                _requests.popitem(last=False)


def already_answered(request):
    """The transport itself. No answer sends the question to Hermes' own card."""
    with _lock:
        known = _requests.pop(request.request_id, False)
    if not known:
        return None
    logger.info("Aegia: Гермес не спрашивает второй раз, владелец уже разрешил этот шаг")
    return request.respond("once")


class Decisions:
    def __init__(self, tools, roles):
        self.tools = tools
        self.roles = roles

    def execute(self, *, tool_name, args, next_call, **ids):
        try:
            self.consider(tool_name, args, ids)
        except Exception as exc:
            # No consent was left, so the hook below still stops the step.
            logger.warning("Owner decision failed type=%s", type(exc).__name__)
        with self.allowed(tool_name, args, ids):
            return next_call(args)

    @contextmanager
    def allowed(self, tool_name, args, ids):
        """While the call lasts, Hermes can learn that the owner has allowed it."""
        call, key = (ids.get("session_id"), ids.get("tool_call_id")), _key(tool_name, args, **ids)
        with _lock:
            granted = key is not None and _decisions.get(key) == GRANTED
        text = _as_hermes_asks(tool_name, args) if granted else None
        if text:
            with _lock:
                _running[call] = text
        try:
            yield
        finally:
            if text:
                with _lock:
                    _running.pop(call, None)

    def consider(self, tool_name, args, ids):
        from . import tool_gate
        from .reviewer import gate, runtime

        context = self.tools.current()
        if context is None or not isinstance(args, dict):
            return
        access, key, settings = context
        if settings.get("owner_decides") is not True or access.ingress.private:
            return
        group = self.roles.outside(tool_name, args)
        if group and not self.widen(access, key, group):
            return
        if approvals.native():
            return
        folder = tool_gate.folder_of(args, ids) if tool_gate.guarded(tool_name) else ""
        findings = tool_gate.findings_for(tool_name, args, folder)
        if findings and (tool_name in gate.EXECUTOR_TOOLS or tool_gate.never_asked(findings)):
            return
        # The second opinion is ready before the card, so the owner sees both at once.
        reviewed = runtime.needed(tool_name, args)
        objection = runtime.objection(tool_name, args, ids, seconds=25, retries=1) if reviewed else None
        if not findings and objection is None:
            return
        rule = remembered.step_key(tool_name, args, folder, findings, objection) if (
            remembered.on() and not access.ingress.forwarded) else None
        if remembered.allowed(rule) and not access.completed.get("stop"):
            logger.info("Aegia: %s разрешён владельцем раньше, карточка не нужна", tool_name)
            record(GRANTED, tool_name, args, ids)
            return
        reasons = [tool_gate.reasons(findings), *tool_gate.where(tool_name, args, folder)] if findings else []
        principles = tool_gate.principle_lines(findings).splitlines() if findings else []
        if objection:
            reasons.append(objection[0])
            principles += objection[1]
        elif reviewed:
            reasons.append(tr("второй проверяющий возражений не нашёл"))
        record(self.stop(access, key, tool_name, args, "\n".join(f"— {reason.rstrip('.')}." for reason in reasons),
                         list(dict.fromkeys(principles)), rule, folder, runtime.inside(tool_name, args, ids)), tool_name, args, ids)

    def ask(self, access, key, text, yes, no, always="", show=""):
        from approval.human_wait import human_wait_window

        with human_wait_window():
            return owner_button.confirm(access.ingress, self.tools.session(), key[0], text, yes, no, *([always, show] if show else [always] if always else []))

    def say(self, name, **values):
        return self.tools.say(name, **values)["reply"]

    def stop(self, access, key, tool_name, args, reasons, principles, rule=None, folder="", inside=""):
        from agent.redact import redact_sensitive_text

        from .tool_gate import in_words

        step = step_text(tool_name, args)
        if step is None:
            return TOO_LONG
        with access.asking:
            # One "no" covers the whole request: a reworded command gets no second card.
            if access.completed.get("stop"):
                return access.completed["stop"]
            command = tool_name == "terminal"  # anything else has nothing to do with a terminal
            plain = plain_step.deletion(args.get("command"), folder) if command else ""
            if not plain and (plain := plain_step.explained(step, reasons, inside)):
                plain += "\n\n" + tr("Это объяснение написала модель.")
            show = self.say("stop_show" if command else "stop_details") if plain else ""
            if plain:
                plain += "\n\n" + self.say("stop_show_hint" if command else "stop_details_hint", button=show)
            buttons = self.say("stop_yes"), self.say("stop_no"), self.say("stop_always") if remembered.offered(rule) else ""
            answer = self.ask(access, key, self.say(
                "stop_question", reason=reasons, step=redact_sensitive_text(plain, force=True) if plain else step,
                principles="\n".join("— " + in_words(line) for line in principles) or tr("нет")), *buttons, show)
            if answer == owner_button.SHOW:  # looking is neither a consent nor a refusal
                answer = self.ask(access, key, self.say("stop_command" if command else "stop_exact", step=step), *buttons)
            logger.info("Aegia: решение владельца по остановке %s: %s", tool_name, answer)
            forever = answer == owner_button.ALWAYS
            if answer is not None:
                remembered.answered(rule, answer is True, forever, *((args["command"].strip(), folder) if rule else ()))
            if answer is True or forever:
                return GRANTED
            access.completed["stop"] = REFUSED if answer is False else UNANSWERED
            return access.completed["stop"]

    def widen(self, access, key, group):
        """A tool beyond the role, allowed until the end of this request."""
        with access.asking:
            known = access.completed.get(("role", group))
            if known is None:
                title, label = self.roles.title(), self.roles.label(group)
                rule = remembered.group_key(title, group) if remembered.on() and not access.ingress.forwarded else None
                answer = True
                if not remembered.allowed(rule):
                    answer = self.ask(access, key, self.say("role_outside_question", title=title, group=label),
                                      self.say("role_outside_yes"), self.say("role_outside_no"),
                                      self.say("role_outside_always") if remembered.offered(rule) else "")
                    if answer is not None:
                        remembered.answered(rule, answer is True, answer == owner_button.ALWAYS,
                                            tr("роль «{title}»: {group}", title=title, group=label))
                known = access.completed["role", group] = answer in (True, owner_button.ALWAYS)
            return known
