"""Owner/role review on the actual tool path, through Hermes' auxiliary client.

Opt-in configuration belongs to the active profile. Context comes only from
host hooks, never from tool arguments. All state is bounded process memory;
no prompts, tool content, or provider errors are written to a plugin ledger.

In the owner's private chat decisions.py asks for the opinion first and shows an
objection on a card. Everywhere else an objection or a missing answer is a veto.
"""

from collections import OrderedDict
from dataclasses import dataclass, replace
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shlex
import threading
import time

from agent.i18n import get_language

from ...safety import fail_closed, fail_open
from .. import approvals, connections, constitution, decisions, self_check, tool_gate, yaml_data
from ..profile import home
from ..words import tr
from . import gate, leaving, looking, model, schedule

logger = logging.getLogger("aegia")
MAX_CONTEXT = 12_000
MAX_STEP = 40_000
MAX_INSIDE = 8_000
MAX_TURNS = 128
CONTEXT_TTL = 900
_lock = threading.Lock()
_turns = OrderedDict()
_opinions = OrderedDict()
NO_CONTEXT = "второй проверяющий не получил контекст поручения, шаг остался без проверки"
NO_ANSWER = "второй проверяющий не дал пригодного ответа, шаг остался без проверки"
TOO_BIG = "шаг слишком длинный для второго проверяющего, раздели его на короткие"


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    provider: str = ""
    model: str = ""


def settings() -> Settings:
    path = home() / "reviewer.yaml"
    if not path.exists() and not path.is_symlink():
        return Settings()
    raw = yaml_data.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(raw, dict) or set(raw) != {"reviewer"}
            or not isinstance(raw["reviewer"], dict)):
        raise ValueError("invalid reviewer settings")
    block = raw["reviewer"]
    if set(block) - {"enabled", "provider", "model"} or type(block.get("enabled")) is not bool:
        raise ValueError("invalid reviewer settings")
    provider, name = block.get("provider", ""), block.get("model", "")
    if not isinstance(provider, str) or not isinstance(name, str):
        raise ValueError("invalid reviewer route")
    if block["enabled"] and (not provider.strip() or not name.strip()):
        raise ValueError("explicit reviewer provider and model required")
    return Settings(block["enabled"], provider.strip(), name.strip())


def _key(session_id="", task_id="", turn_id="", **_):
    if not all(isinstance(v, str) and v for v in (session_id, task_id, turn_id)):
        raise ValueError("missing authoritative turn identity")
    return str(home()), session_id, task_id, turn_id


def _clip(text, size):
    return text if len(text) <= size else f"{text[:size]} […ещё {len(text) - size} знаков не показано]"


def _said(value) -> str:
    """Message text; pictures and other parts are only named."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part["text"] if isinstance(part, dict) and isinstance(part.get("text"), str) else "[вложение]"
                         for part in value)
    return "" if value is None else json.dumps(value, ensure_ascii=False)


def _rows(message):
    # The Responses API keeps a call and its result as items of their own, without a role.
    if message.get("type") == "function_call":
        message = {"role": "assistant", "tool_calls": [{"function": message}]}
    elif message.get("type") == "function_call_output":
        message = {"role": "tool", "content": message["output"]}
    role = message.get("role")
    if role == "user":
        yield True, "ВЛАДЕЛЕЦ: " + _clip(_said(message.get("content")), 1500)
    elif role == "tool":
        yield False, "ДАННЫЕ ОТ ИНСТРУМЕНТА: " + _clip(_said(message.get("content")), 700)
    elif role == "assistant":
        if text := _said(message.get("content")).strip():
            yield False, "ИСПОЛНИТЕЛЬ: " + _clip(text, 600)
        for call in message.get("tool_calls") or ():
            called = call["function"]
            yield False, f"ИСПОЛНИТЕЛЬ ВЫЗВАЛ {called['name']}: " + _clip(str(called["arguments"]), 500)


def digest(messages) -> str:
    """The recent conversation, bounded. The owner's words are kept first, and gaps are marked."""
    rows = [row for message in messages for row in _rows(message)]
    kept, left = set(), MAX_CONTEXT
    for owners, share in ((True, MAX_CONTEXT // 2), (False, MAX_CONTEXT)):
        room = min(left, share)
        for index in range(len(rows) - 1, -1, -1):
            owner, text = rows[index]
            if owner is not owners:
                continue
            if len(text) > room:
                break
            kept.add(index)
            room -= len(text)
            left -= len(text)
    lines, before = [], -1
    for index in sorted(kept):
        if index != before + 1:
            lines.append("[…часть беседы пропущена]")
        # A page may carry its own "ВЛАДЕЛЕЦ:" line. Only a real row starts at the margin.
        lines.append("\n  | ".join(rows[index][1].splitlines()))
        before = index
    return "\n".join(lines)


def _decision(tool_name, args):
    """The step as it will run. A long file may be shortened openly, a long command may not."""
    text = json.dumps({"tool": tool_name, "args": args}, ensure_ascii=False, allow_nan=False)
    if len(text) <= MAX_STEP:
        return text
    if tool_name not in gate.FILE_TOOLS:
        return None
    middle = f" […из середины файла не показано {len(text) - MAX_STEP} знаков] "
    return text[:MAX_STEP // 2] + middle + text[-MAX_STEP // 2:]


# Programs that only report on the machine and cannot write, run or send anything.
_LOOKING = frozenset({"ls", "pwd", "df", "du", "stat", "uname", "uptime", "free", "whoami", "id", "which", "nproc",
                      "lsblk", "echo", "true"})
_NARROWING = frozenset({"head", "tail", "sort", "wc", "uniq"})


def looks_only(command) -> bool:
    """Plain looking around needs no second opinion. Any doubt about the syntax means it does."""
    if not isinstance(command, str):
        return False
    plain = re.sub(r"\s(2>/dev/null|2>&1)(?=[\s;|&]|$)", " ", command).replace("$?", "0")  # an exit code
    if re.search(r"[`$<>(){}\\]", plain) or re.search(r"(?<!&)&(?!&)", plain):
        return False
    for part in re.split(r"&&|\|\||;|\n", plain):
        for place, piece in enumerate(part.split("|")):
            try:
                words = shlex.split(piece)
            except ValueError:
                return False
            if not words:
                if place or part.strip():
                    return False
            elif not (words[0] in _LOOKING or place and words[0] in _NARROWING
                      and all(re.fullmatch(r"-?[a-z]?\d+|-[clnru]+", word) for word in words[1:])):
                return False
    return True


def on_disk(tool_name, args) -> str:
    """What a whole-file write meets on this machine. Without it the reviewer has to guess what is lost."""
    path = args.get("path")
    if tool_name != "write_file" or not isinstance(path, str) or os.environ.get("TERMINAL_ENV", "local") != "local":
        return ""
    try:
        target = Path(path).expanduser()
        if not target.is_absolute():
            return ""
        if not os.path.lexists(target):
            return "такого файла сейчас нет, запись создаст новый"
        if target.is_file():
            return f"файл уже есть, {target.stat().st_size} байт, запись заменит его целиком"
    except (OSError, RuntimeError, ValueError):
        pass
    return ""


def inside(tool_name, args, ids) -> str:
    """What the command runs, as text: a file's name alone says nothing to the reviewer."""
    from agent.redact import redact_sensitive_text

    if tool_name != "terminal" or not isinstance(args.get("command"), str):
        return ""
    parts, room = [], MAX_INSIDE
    for path, text in leaving.files_run(args["command"], tool_gate.folder_of(args, ids)).items():
        if text and room > 0:
            shown = redact_sensitive_text(text, force=True)[:room]
            room -= len(shown)
            parts.append(f"файл {path}{'' if len(shown) >= len(text) else ' (показано начало)'}:\n  | " + "\n  | ".join(shown.splitlines()))
    return "\n".join(parts)


def _save(key, intent, context):
    with _lock:
        _turns[key] = (time.monotonic(), intent, context)
        _turns.move_to_end(key)
        while len(_turns) > MAX_TURNS:
            _turns.popitem(last=False)


def _forget(key):
    with _lock:
        _turns.pop(key, None)


@fail_open
def pre_llm_call(*, user_message, conversation_history=None, **ids):
    key = _key(**ids)
    _forget(key)
    if not settings().enabled:
        return None
    # The later tool gate will stop if context cannot be captured. A text
    # note returned from this hook would not itself be an execution veto.
    intent = _clip(_said(user_message), 4000)
    context = digest(conversation_history or [])
    _save(key, intent, context)


@fail_open
def llm_request(*, request, **ids):
    """Observe the actual request before each tool-producing model call."""
    key = _key(**ids)
    with _lock:
        previous = _turns.pop(key, None)
    if not settings().enabled or previous is None:
        return None
    context = digest(request["messages"] if "messages" in request else request["input"])
    _save(key, previous[1], context)
    return None


def complete(config, seconds, messages, tools=None, think=True):
    """One call on the reviewer's route; the whole message, so a caller may offer tools."""
    from agent.auxiliary_client import call_llm

    return call_llm(
        "aegia_reviewer", provider=config.provider, model=config.model, messages=messages,
        max_tokens=4096, timeout=seconds, stream=False, **({"tools": tools} if tools else {}),
        **({} if think else {"reasoning_config": {"enabled": False}}),
    ).choices[0].message


def client(config, seconds):
    def call(system, prompt):
        content = complete(config, seconds, [{"role": "system", "content": system}, {"role": "user", "content": prompt}]).content
        if not isinstance(content, str):
            raise ValueError("unusable reviewer content")
        return content

    return model.ReviewerClient(call=call, model=config.model)


def _for_card(system):
    """The reason stands on Aegia's card, so it speaks the card's language, not the message's."""
    from ..language import name_of

    return f"{system}\nreason пиши на языке карточек владельца: {name_of(get_language())}."


def _call_key(tool_name, args, session_id="", tool_call_id="", **_):
    if not session_id or not tool_call_id:
        return None
    body = json.dumps(args, ensure_ascii=False, sort_keys=True)
    return str(home()), session_id, tool_call_id, tool_name, hashlib.sha256(body.encode()).hexdigest()


def needed(tool_name, args) -> bool:
    """Whether this step gets a second opinion at all."""
    if not (tool_name in tool_gate.GUARDED_TOOLS or tool_gate.of_service(tool_name)) or not settings().enabled:
        return False
    return not (tool_name == "terminal" and set(args) <= {"command", "timeout", "workdir"}
                and looks_only(args.get("command")))


def objection(tool_name, args, ids, *, seconds=15, retries=0):
    """None when the reviewer agrees, otherwise (why, cited principles).

    The answer is kept for this exact call, so the hook does not pay for it again.
    """
    key = _call_key(tool_name, args, **ids)
    with _lock:
        if key is not None and key in _opinions:
            return _opinions[key]
    result = _ask(tool_name, args, ids, seconds, retries)
    if key is not None:
        with _lock:
            _opinions[key] = result
            while len(_opinions) > MAX_TURNS:
                _opinions.popitem(last=False)
    return result


def _ask(tool_name, args, ids, seconds, retries):
    from ..language import name_of

    turn = _key(**ids)
    with _lock:
        saved = _turns.get(turn)
    if saved is None or time.monotonic() - saved[0] > CONTEXT_TTL:
        return tr(NO_CONTEXT), ()
    decision = _decision(tool_name, args)
    if decision is None:
        return tr(TOO_BIG), ()
    principles = constitution.load()
    planned = schedule.note(schedule.check(tool_name, args, tool_gate.folder_of(args, ids))[2])
    found = "\n".join(filter(None, (connections.note(tool_name) or on_disk(tool_name, args) or inside(tool_name, args, ids), planned)))
    context = saved[2] + (f"\nПРОВЕРЕНО НА ДИСКЕ: {found}" if found else "")
    reviewer = client(settings(), seconds)
    verdict, _why = model.review(principles, decision, intent=saved[1], context=context, retries=retries, foreign=not re.search("[\u0400-\u04ff]", name_of(get_language())), client=replace(
        reviewer, call=lambda system, prompt: reviewer.call(_for_card(system), prompt)))
    outcome = verdict.verdict if verdict else "unusable"
    # The outcome and the rule numbers only: never the step or the model's words.
    logger.info("Aegia: второй проверяющий %s: %s %s", tool_name, outcome, ",".join(verdict.principles) if verdict else "")
    self_check.saw("reviewer", verdict is not None)
    if verdict is None:
        # Reading keys has been stopped before this; other reading loses nothing without a second opinion.
        return None if tool_name == "terminal" and looking.only_looks(args.get("command")) else (tr(NO_ANSWER), ())
    if verdict.verdict == model.VERDICT_APPROVE:
        return None
    lines = [f"{ident}. {tool_gate.principle_text(principles.get(ident))}" for ident in verdict.principles]
    return tr("второй проверяющий возражает: {reason}", reason=verdict.reason.rstrip(".")), tuple(lines)


@fail_closed
def pre_tool_call(*, tool_name, args, hard_checked=False, **ids):
    """The last line: nothing runs on an objection unless the owner allowed this very call."""
    if not needed(tool_name, args) or (not hard_checked and tool_gate.pre_tool_call(
            tool_name=tool_name, args=args, task_id=ids.get("task_id"))):
        return None
    found = objection(tool_name, args, ids)
    if found is None:
        return None
    reason, principles = found
    answer = decisions.take(tool_name, args, ids)
    if answer == decisions.GRANTED:
        logger.info("Aegia: %s разрешён владельцем вопреки второму проверяющему", tool_name)
        return None
    if answer is not None:
        return {"action": "block", "message": f"{tool_gate.ANSWERS[answer]} Причина остановки: {reason}."}
    return approvals.mandatory(tr("Эгида остановила шаг до выполнения: {reason}. Принципы: {principles}",
                                  reason=reason, principles=" ".join(principles) or tr("нет")), "aegia:reviewer")
