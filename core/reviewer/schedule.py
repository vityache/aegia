"""Layer [0]: a change to a script that the schedule already runs.

The script was read when the task was made. Later it runs alone, with nobody
to ask, so whoever edits it afterwards could add a push that no card has
shown. The edit is therefore read as the file it would leave behind, and only
what is new in it is named. An edit whose result cannot be known beforehand
is named as such.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..profile import home
from . import leaving, python_commands, scripts
from .hard import Finding

BLIND = Finding("правка скрипта из расписания", ("П1", "П24"),
                "правка скрипта, который запускается по расписанию без вас. Что в нём получится, заранее не увидеть")
LIST = Finding("правка списка задач расписания", ("П1", "П24"),
               "прямая правка списка задач расписания. Новая задача запустится без вас, и её скрипт никто не прочитает")
_CODE_WRITES = re.compile(r"\bopen\s*\([^\n]*,\s*(?:mode\s*=\s*)?['\"][wax]|\bwrite_(?:text|bytes)\s*\(|\b(?:writeFile|appendFile)(?:Sync)?\s*\("
                          r"|\bos\.(?:replace|rename)\s*\(|\bshutil\.(?:copy\w*|move)\s*\(|\.(?:rename|replace)\s*\(\s*Path\b")
_SECTION = re.compile(r"^\*\*\*\s*(Add|Update|Move)\s+File:\s*(.+?)\s*$", re.M)


def jobs() -> list[tuple[str, str, str]]:
    """The scripts that run by themselves: the task's name, the file, the folder it starts in."""
    root, store = home() / "scripts", home() / "cron/jobs.json"
    if not store.exists():
        return []
    try:
        data = json.loads(store.read_text(encoding="utf-8-sig"), strict=False)
        rows = data.get("jobs", []) if isinstance(data, dict) else data
        rows = [row for row in (rows.values() if isinstance(rows, dict) else rows) if isinstance(row, dict)]
    except (OSError, ValueError, AttributeError, TypeError):
        # Which of them run is unknown, so each of them may.
        return [(path.name, str(path), str(path.parent)) for path in sorted(root.glob("*")) if path.is_file()]
    found = []
    for row in rows:
        for key in ("script", "monitor_script"):
            if isinstance(row.get(key), str) and row[key].strip() and row.get("state") != "completed":
                path = os.path.normpath(root / os.path.expanduser(row[key].strip()))
                folder = row.get("workdir")
                found.append((str(row.get("name") or os.path.basename(path)), path,
                              folder if isinstance(folder, str) and os.path.isabs(folder) else os.path.dirname(path)))
    return found


def check(tool_name, args, folder=""):
    """What the edit adds to scheduled scripts: the findings, their lines, the names of the tasks."""
    if os.environ.get("TERMINAL_ENV", "local") != "local":
        return (), (), ()
    changed, code = changes(tool_name, args, folder)
    if not (changed or code):
        return (), (), ()
    findings, places, names = [], [], []
    if _named(str(home() / "cron/jobs.json"), changed) or "cron/jobs.json" in code:
        findings.append(LIST)
    planned = jobs()
    for name, path, start in planned:
        before, files = leaving.steps_of(path, start)
        after = {file: changed[near] for file in files if (near := _named(file, changed)) is not None}
        if code:
            after.update({file: None for file in files if os.path.basename(file) in code})
        if not after:
            continue
        names.append(name)
        if None in after.values():
            findings.append(BLIND)
        known = {(step.path, step.line, step.finding) for step in before}
        for step in leaving.steps_of(path, start, {file: text for file, text in after.items() if text is not None})[0]:
            if (step.path, step.line, step.finding) not in known:
                findings.append(step.finding)
                places.append(step)
    return tuple(dict.fromkeys(findings)), tuple(dict.fromkeys(places)), tuple(dict.fromkeys(names))


def _named(file, changed):
    """The edited name that means this file: itself, a link to it, or the folder it lies in."""
    if file in changed:
        return file
    real = os.path.realpath(file)
    for path, text in changed.items():
        whole = os.path.realpath(path)
        if whole == real or text is None and real.startswith(whole.rstrip(os.sep) + os.sep):
            return path
    return None


def changes(tool_name, args, folder):
    """Every file this call would leave behind, None where the text is not known; and code that writes files itself."""
    if tool_name in ("terminal", "execute_code"):
        text = args.get("command" if tool_name == "terminal" else "code")
        if not isinstance(text, str):
            return {}, ""
        found = {}
        for view in (text,) if tool_name == "terminal" else python_commands.literal_commands(text):
            found |= leaving.files_changed(view, folder)
        return found, text if _CODE_WRITES.search(text) else ""
    if tool_name == "write_file":
        return _one(args, folder, lambda _text: args.get("content"))
    if tool_name == "patch" and args.get("mode", "replace") == "patch":
        return _sections(args.get("patch"), folder), ""
    if tool_name == "patch":
        return _one(args, folder, lambda text: _swap(text, args.get("old_string"), args.get("new_string"), args.get("replace_all")))
    return {}, ""


def _one(args, folder, become):
    path = scripts.place(args["path"], folder) if isinstance(args.get("path"), str) else ""
    text = become(scripts.read(path) or "") if path else None
    return ({path: text if isinstance(text, str) else None} if path else {}), ""


def _swap(text, old, new, everywhere=False):
    """The text after the edit. Hermes also accepts a near match, whose result is not known here."""
    if not isinstance(old, str) or not isinstance(new, str) or not old or old not in text:
        return None
    return text.replace(old, new) if everywhere else text.replace(old, new, 1)


def _sections(body, folder):
    found = {}
    if not isinstance(body, str):
        return found
    parts = _SECTION.split(body.replace("\r\n", "\n"))
    for kind, name, lines in zip(parts[1::3], parts[2::3], parts[3::3]):
        source, _, target = name.partition(" -> ") if kind == "Move" else (name, "", name)
        source, target = scripts.place(source.strip(), folder), scripts.place(target.strip(), folder)
        if not target:
            continue
        text = "" if kind == "Add" else scripts.read(source) if source else None
        lines = re.split(r"^\*\*\*.*$", lines.lstrip("\n"), maxsplit=1, flags=re.M)[0]
        for hunk in [lines] if kind == "Add" else re.split(r"^@@.*\n?", lines, flags=re.M):
            rows = hunk.removesuffix("\n").split("\n")
            old = "\n".join(row[1:] for row in rows if row[:1] in (" ", "-"))
            new = "\n".join(row[1:] for row in rows if row[:1] in (" ", "+"))
            if text is not None and (old or new):
                text = _swap(text, old, new) if old else f"{text}\n{new}" if text else new
        found[target] = text
    return found


def note(names) -> str:
    """For the second reviewer: this file will run again without the owner."""
    return f"этот файл запускается по расписанию без владельца, задача: {', '.join(names)}" if names else ""
