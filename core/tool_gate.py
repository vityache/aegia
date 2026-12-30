"""Layer [0] at Hermes' shared pre-tool entry, including agent-loop tools.

Findings are vetoes until Hermes exposes a mandatory human approval policy
that cannot be bypassed by yolo/off or permanent grants, or
until the owner of this very turn has allowed this very call (decisions.py).
No private approval internals, monkeypatching, model calls or state writes.
"""

from __future__ import annotations

import functools
import logging
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..safety import fail_closed
from .reviewer import credentials, gate, hard, leaving, looking, python_commands, schedule, scripts
from . import approvals, connections, constitution, decisions
from .words import tr

logger = logging.getLogger("aegia")
COMMAND_KEYS = {"terminal": "command", "execute_code": "code"}
SERVICE = hard.Finding("действие в подключённом сервисе", ("П1",),
                       "действие в подключённом сервисе. Оно может изменить там данные или отправить их другим от вашего имени")
MAX_PLACES, MAX_LINE = 6, 300
# No answer on a card can lift these.
NEVER_ASKED = {"правка отложенного проекта", "правка журнала бюджета", "правка разрешений владельца", "неопределённый путь записи"}
ANSWERS = {
    decisions.REFUSED: "Владелец увидел карточку и отказал. Шаг не выполнен, другим способом его не делай. Скажи об этом на языке его последнего сообщения.",
    decisions.UNANSWERED: "Владелец не ответил на карточку. Шаг не выполнен, другим способом его не делай. Скажи об этом на языке его последнего сообщения.",
    decisions.TOO_LONG: "Шаг не выполнен: он слишком длинный, чтобы владелец увидел его целиком. Раздели на короткие.",
}
NAMED_BETTER = {leaving.DELETE: {"рекурсивное удаление", "удаление каталога", "удаление по своей инициативе"},
                leaving.PUBLISH: {"переписывание истории в общей ветке"}}
# Reading is free of the second reviewer: a model call per opened file would be too much.
READ_TOOLS = frozenset({"read_file", "search_files"})
# The schedule runs a script later, when nobody can be asked, so it is read when the task is made.
SCHEDULE = "cronjob_manage"
WATCHED = READ_TOOLS | {SCHEDULE}
GUARDED_TOOLS = gate.FILE_TOOLS | gate.EXECUTOR_TOOLS | frozenset(COMMAND_KEYS)


@fail_closed
def pre_tool_call(*, tool_name: str, args: Mapping[str, Any], **kwargs: Any) -> dict | None:
    """Return a Hermes veto, or no opinion; accept additive hook payloads."""
    if not guarded(tool_name):
        return None
    findings = findings_for(tool_name, args, folder_of(args, kwargs))
    if not findings:
        return None
    answer = None if never_asked(findings) else decisions.take(tool_name, args, kwargs)
    if answer == decisions.GRANTED:
        logger.info("Aegia: %s разрешён владельцем один раз: %s", tool_name, "; ".join(f.rule for f in findings))
        return None
    if answer is not None:
        return {"action": "block", "message": ANSWERS[answer] + " Причина остановки: " + reasons(findings) + "."}
    return directive_for_findings(tool_name, findings, where(tool_name, args, folder_of(args, kwargs)))


def of_service(tool_name) -> bool:
    return isinstance(tool_name, str) and tool_name.startswith(connections.PREFIX)


def guarded(tool_name) -> bool:
    return tool_name in GUARDED_TOOLS | WATCHED or of_service(tool_name)


def folder_of(args, ids) -> str:
    """Where this command starts: a file named without its folder is looked for there."""
    from agent.runtime_cwd import resolve_agent_cwd
    from tools.terminal_tool import tool_session_cwd

    given = args.get("workdir") if isinstance(args, Mapping) else None
    given = os.path.expanduser(given) if isinstance(given, str) else ""
    if os.path.isabs(given):
        return given
    try:
        return os.path.join(tool_session_cwd(ids.get("task_id")) or str(resolve_agent_cwd()), given)
    except OSError:
        return given


def _views(tool_name, text):
    return (text,) if tool_name == "terminal" else python_commands.literal_commands(text)


def where(tool_name, args, folder="") -> list[str]:
    """The very lines that matter when they stand in a file and not in the command."""
    from agent.redact import redact_sensitive_text

    if tool_name == SCHEDULE:
        places = [place for path in _scheduled(args) for place in leaving.look_at_file(path, _starts(args))[1]]
    elif tool_name in COMMAND_KEYS:
        places = [place for view in _views(tool_name, args.get(COMMAND_KEYS[tool_name]) or "") for place in leaving.look(view, folder)[1]]
    elif tool_name in gate.FILE_TOOLS:
        places = []
    else:
        return []
    lines, names = [], ()
    if tool_name != SCHEDULE:
        _found, later, names = schedule.check(tool_name, args, folder)
        places += later
    for place in list(dict.fromkeys(places))[:MAX_PLACES]:
        line = "".join(c if c.isprintable() else " " for c in redact_sensitive_text(place.line, force=True))
        line = line if len(line) <= MAX_LINE else line[:MAX_LINE] + " […]"
        name = place.path.replace(str(Path.home()) + os.sep, "~/", 1)
        lines.append(tr("в файле {name}, строка {number}: {line}", name=name, number=place.number, line=line) if place.number
                     else tr("в файле {name}: {line}", name=name, line=line) if line else tr("в файле {name}", name=name))
    return lines + ([tr("файл запускается по расписанию без вас, задача: {names}", names=", ".join(names)[:MAX_LINE])] if names else [])


def _starts(args) -> str:
    given = args.get("workdir")
    return os.path.expanduser(given) if isinstance(given, str) and given.strip() else ""


def _scheduled(args) -> list[str]:
    root = scripts.home() / "scripts"
    return [str(root / os.path.expanduser(args[key])) for key in ("script", "monitor_script") if isinstance(args.get(key), str) and args[key].strip()]


def findings_for(tool_name, args, folder="") -> tuple:
    """Everything layer [0] has to say about one call; shared by the card and the veto."""
    if not guarded(tool_name):
        return ()
    if not isinstance(args, Mapping):
        raise TypeError("Tool arguments must be a mapping")
    if of_service(tool_name):
        return () if connections.reads_only(tool_name) else (SERVICE,)
    if tool_name in READ_TOOLS:
        return (credentials.SECRET,) if _opens_secret(tool_name, args) else ()
    findings = gate.findings_for_tool(tool_name, args)
    if tool_name == SCHEDULE:
        return tuple(dict.fromkeys(finding for path in _scheduled(args) for finding in leaving.look_at_file(path, _starts(args))[0]))
    if tool_name in COMMAND_KEYS:
        text = args.get(COMMAND_KEYS[tool_name], "")
        if not isinstance(text, str):
            raise TypeError("Command or code must be text")
        code = tool_name == "execute_code"
        views = (text,) + (python_commands.literal_commands(text) if code else ())
        findings = tuple(dict.fromkeys(
            finding for view in (looking.changing_code(view) if code and view is text else looking.changing(view) for view in views)
            for finding in hard.check(view) + gate.identity_findings_for_command(view)
        ))
        folder = folder or (args.get("workdir") if isinstance(args.get("workdir"), str) else "")
        leaves = leaving.check(text, folder) if tool_name == "terminal" else tuple(
            finding for view in views[1:] for finding in leaving.check(view, folder)) + leaving.check_code(text)
        # The older rules name a deletion or a forced push more exactly.
        known = {finding.rule for finding in findings}
        findings += tuple(finding for finding in dict.fromkeys(leaves)
                          if not NAMED_BETTER.get(finding, set()) & known)
    if tool_name in COMMAND_KEYS or tool_name in gate.FILE_TOOLS:
        findings += tuple(finding for finding in schedule.check(tool_name, args, folder)[0] if finding not in findings)
    return findings


def _opens_secret(tool_name, args) -> bool:
    from agent.file_safety import get_read_block_error

    path = args.get("path")
    if not isinstance(path, str):
        return False
    if tool_name == "search_files":
        if args.get("target") == "files" or args.get("output_mode") in ("files_only", "count"):
            return False
        return bool(credentials.kept_in(path) or credentials.kept_in(args.get("file_glob") or ""))
    # What Hermes refuses anyway needs no question to the owner.
    return bool(credentials.kept_in(path)) and get_read_block_error(path) is None


def never_asked(findings) -> bool:
    return any(f.rule in NEVER_ASKED for f in findings)


def reasons(findings) -> str:
    return "; ".join(dict.fromkeys(tr(f.reason) for f in findings))


@functools.cache
def _public_principles() -> dict:
    """Layer [0] cites only the packaged half, so the owner's private files stay unread."""
    path = constitution.PACKAGED_CONSTITUTION
    return {p.ident: p for p in constitution.parse(path.read_text(encoding="utf-8"), str(path))}


def principle_text(principle) -> str:
    """The first sentence is the rule; what follows are its conditions."""
    return tr(re.split(r"(?<=[.!?]) ", principle.statement)[0])


def principle_lines(findings) -> str:
    """The rule in words, not just its number."""
    cited, known = hard.principles_cited(findings), _public_principles()
    return "\n".join(f"{ident}. {principle_text(found)}" if (found := known.get(ident)) else ident for ident in cited)


def in_words(line) -> str:
    """A principle as the owner reads it: its number means something to the model and the log only."""
    return line.partition(". ")[2] or line


def directive_for_findings(tool_name, findings, places=()):
    """Use the same owner policy at the pre-tool and resolved-file gates."""
    if not findings:
        return None
    principles = ", ".join(hard.principles_cited(findings))
    # Log rule names, never tool arguments, file content or delegated prompts.
    logger.info("Aegia: %s остановлен слоем [0]: %s (%s)",
                tool_name, "; ".join(f.rule for f in findings), principles)
    message = tr("Эгида остановила шаг до выполнения: {reason}. Принципы: {principles}",
                 reason="; ".join([reasons(findings), *places]), principles=principle_lines(findings))
    if never_asked(findings):
        return {"action": "block", "message": message}
    return approvals.mandatory(message, "aegia:layer0")
