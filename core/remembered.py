"""Steps the owner no longer wants to be asked about.

Hermes has "Always" on its own cards, for a whole kind of command. Here a rule is
one exact step: the same command, in the same folder, running files with the same
text. It appears only when the owner presses the third button, which is offered from
the second "yes" on, and it goes away at one word.

A known dangerous step is asked about every time (principle 1: consent given last
time does not carry over). What can be remembered is an objection of the second
reviewer that rests on none of the irreversible principles, and a kind of tool the
current role does not include. The guard itself still reads every step.
"""

from __future__ import annotations

from datetime import date
import hashlib
import json
import logging
import os
import threading

from .profile import home
from .words import tr

logger = logging.getLogger("aegia")
FILE = "allowed.json"
OFFER_FROM = 1  # earlier "yes" to the same thing
MAX_RULES, MAX_COUNTS, MAX_COMMAND = 50, 200, 300
# About honesty, method and scope. Consent, deletion, ways back, secrets, publishing, foreign code, the
# owner's own rules and those of a role are never here.
SAFE = {"П5", "П6", "П8", "П9", "П10", "П11", "П12", "П13", "П14", "П15", "П16", "П21", "П22", "П23"}
SECTION_ID, MAX_CHARS = "aegia.allowed", 1600
_lock = threading.RLock()


def on() -> bool:
    from .pilot import config

    return config().get("remember_decisions") is True


def _path():
    return home() / "plugin-data" / "aegia" / FILE


def _read():
    """An unreadable list remembers nothing: every step is asked about again."""
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        if isinstance(data["counts"], dict) and all(isinstance(row["key"], str) and isinstance(row["what"], str) for row in data["rules"]):
            return data
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Aegia: the list of remembered steps is unreadable type=%s", type(exc).__name__)
    return {"counts": {}, "rules": []}


def _write(data):
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = path.with_suffix(".fresh")
    fresh.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    fresh.chmod(0o600)
    os.replace(fresh, path)


def _hash(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def step_key(tool_name, args, folder, findings, objection):
    """The name of this exact step, or None when its consent must not outlive it."""
    from agent.redact import redact_sensitive_text

    from .reviewer import leaving

    if tool_name != "terminal" or findings or objection is None:
        return None
    cited = {line.partition(".")[0] for line in objection[1]}
    command = args.get("command")
    if not cited or not cited <= SAFE or not isinstance(command, str) or len(command) > MAX_COMMAND:
        return None
    if redact_sensitive_text(command, force=True) != command:
        return None  # a password would be kept in the list
    rest = {name: value for name, value in args.items() if name not in ("command", "timeout", "workdir")}
    return "step:" + _hash(command.strip(), folder, rest, leaving.files_run(command, folder))


def group_key(title, group):
    return "group:" + _hash(title, group)


def allowed(key) -> bool:
    return key is not None and any(row["key"] == key for row in _read()["rules"])


def offered(key) -> bool:
    """Whether the card may carry the third button."""
    data = _read()
    return key is not None and data["counts"].get(key, 0) >= OFFER_FROM and len(data["rules"]) < MAX_RULES


def answered(key, yes, forever=False, what="", where=""):
    """Counts plain consents. A "no" starts the count anew."""
    if key is None:
        return
    with _lock:
        data = _read()
        before = data["counts"].pop(key, 0)
        if forever:
            data["rules"].append({"key": key, "what": what, "where": where, "since": date.today().isoformat()})
            logger.info("Aegia: владелец разрешил больше не спрашивать, правил %d", len(data["rules"]))
        elif yes:
            data["counts"][key] = before + 1
            for old in list(data["counts"])[:-MAX_COUNTS]:
                del data["counts"][old]
        _write(data)


def rules() -> list:
    """[(number, what, since)] as the owner sees them."""
    return [(number, " · ".join(filter(None, (row["what"], row.get("where")))), row.get("since", "")) for number, row in enumerate(_read()["rules"], 1)]


def ask_again(number) -> str | None:
    """Takes one rule back, or all of them when the number is 0. Returns what it was about."""
    with _lock:
        data = _read()
        if number == 0 and data["rules"]:
            gone, data["rules"] = data["rules"], []
        elif 1 <= number <= len(data["rules"]):
            gone = [data["rules"].pop(number - 1)]
        else:
            return None
        _write(data)
    return "; ".join(row["what"] for row in gone)


def report() -> str:
    if not (rows := rules()):
        return ""
    return tr("Больше не спрашиваю о {count}:", count=len(rows)) + "\n" + "\n".join(
        f"{number}. {what} ({since})" for number, what, since in rows) + "\n" + tr("Спрашивать снова: /aegia ask и номер.")


def session_note(session) -> str:
    """The rule fits only the very same words, so the model is given them."""
    from . import channels

    if not channels.own(session) or not on():
        return ""
    lines, size = [], 0
    for row in _read()["rules"]:
        if row["key"].startswith("step:") and (size := size + len(row["what"]) + 3) <= MAX_CHARS - 300:
            lines.append("- " + row["what"])
    return "\n".join(["Эти команды владелец разрешил выполнять без вопроса второго проверяющего. Нужна такая же — пиши её дословно, "
                      "в другом виде он снова получит карточку:", *lines]) if lines else ""
