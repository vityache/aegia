"""Layer [0]: steps nobody can take back, recognised by the program that runs.

A letter, a publication, a payment, a file handed to someone else, a deleted
file. The owner's request alone used to be enough for them: measured on
26.12.2026, no rule named any of these, while the prompt told the model that
the guard would stop and ask. П1 wants consent at the moment of the action.

The other rules read text. These read the command: ``git push`` in a note or a
search is not a push. What cannot be read as a command is searched as text, so
the doubt ends in a card. A script run by name is opened and read the same way
(scripts.py), so the card can show the line that matters.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
import tempfile
import threading
from dataclasses import dataclass, field

from ..profile import home
from . import credentials, looking, python_commands, scripts, windows
from .credentials import SECRET
from .hard import Finding, check as hard_check

LETTER = Finding("отправка письма или сообщения", ("П1",),
                 "отправка письма или сообщения. Вернуть отправленное нельзя")
PUBLISH = Finding("отправка наружу", ("П1", "П20"),
                  "отправка или публикация за пределами этого компьютера. Другие увидят это раньше, чем удастся отменить")
PAYMENT = Finding("платёж", ("П1", "П14"),
                  "действие в платёжной системе. Деньги могут уйти сразу и без возврата")
DELETE = Finding("удаление файлов или данных", ("П2", "П3"),
                 "удаление файлов или данных. Убирать полагается переносом с возможностью возврата")
ALONE = Finding("команда в системном расписании", ("П1", "П24"),
                "команда в системном расписании. Она будет запускаться без вас и мимо моей защиты")
FINDINGS = (LETTER, PUBLISH, PAYMENT, DELETE, SECRET, scripts.UNSEEN, ALONE)

_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
# Wrappers with the options that take the next word as a value.
_WRAPPERS = {"sudo": {"-u", "-g", "-h", "-p", "-C", "-D"}, "doas": {"-u", "-C"}, "env": {"-u", "-C", "-S"}, "nohup": set(),
             "command": set(), "exec": {"-a"}, "time": {"-o", "-f"}, "nice": {"-n"}, "ionice": {"-c", "-n", "-p"},
             "timeout": {"-s", "-k", "--signal", "--kill-after"}, "stdbuf": {"-i", "-o", "-e"}, "setsid": set(), "builtin": set(),
             "xargs": {"-n", "-P", "-I", "-L", "-d", "-a", "-s", "-E"}, "watch": {"-n", "--interval"}, "eval": set()}
_KEYWORDS = {"if", "then", "do", "else", "elif", "while", "until", "!", "{", "}", "&&", "time"}
_HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)(?:\n[ \t]*\2(?=\W|$)|\Z)", re.S)
_ANY_TEXT = (
    (LETTER, r"\b(?:message|template)\s+send\b|\b(?:sendmail|msmtp|swaks)\b|\bgmail\s+\+?(?:send|reply|forward)\b"),
    (PUBLISH, r"\bgit\b[^\n;|&]*(?<!stash)\spush\b|\bgh\s+(?:pr|issue|release|gist|repo)\s+(?:create|comment|merge|edit)\b"
              r"|\b(?:npm|pnpm|yarn|uv|cargo|poetry)\s+publish\b|\btwine\s+upload\b"),
    (DELETE, r"(?:^|[;&|\n(]\s*)(?:sudo\s+)?(?:rm|unlink|shred|wipefs)\s"),
    (SECRET, r"\b(?:cat|head|tail|less|grep|base64|strings|xxd|cp|tar)\b[^\n;|&]*(?:\.ssh/(?!config|known_hosts|\S*\.pub)|\.env\b(?![.\w])|\.netrc|\.gnupg)"),
)
# Requests that a program or a script makes itself, wherever they stand.
_PAY_HOST = r"\b(?:api\.stripe\.com|api(?:-m)?(?:\.sandbox)?\.paypal\.com|api\.(?:coinbase|binance|kraken)\.com)\b"
_WRITES = r"(?:\.(?:post|put|patch|delete)\s*\(|method\s*=\s*['\"](?:POST|PUT|PATCH|DELETE)|--data|\s-d\b|\s-F\b|-X\s*['\"]?(?:POST|PUT|PATCH|DELETE))"
_SEND_HOST = (r"api\.telegram\.org/(?:file/)?bot[^\s'\"]*/(?:send|forward|copy|edit|delete)\w*|hooks\.slack\.com/services|slack\.com/api/chat\.\w+"
              r"|discord(?:app)?\.com/api/(?:v\d+/)?webhooks|api\.(?:sendgrid|mailgun|resend|postmarkapp|twilio)\.\w+")
_FORGE_HOST = r"\bapi\.github\.com/|\buploads\.github\.com/|\bgitlab\.[\w.]+/api/"
_SCRIPT = (
    (LETTER, re.compile(r"\bsmtplib\b.*\.send(?:_message|mail)\s*\(", re.S)),
    # A script may clean up the folder it has just made for itself.
    (DELETE, re.compile(r"\A(?!.*\b(?:mkdtemp|TemporaryDirectory)\b).*\brmtree\s*\(", re.S)),
)
_GH_WRITES = {"create", "comment", "merge", "close", "reopen", "edit", "review", "ready", "delete", "upload", "transfer", "lock", "unlock",
              "pin", "unpin", "rename", "archive", "unarchive", "fork", "run", "enable", "disable", "set", "update-branch", "note", "approve"}
_GH_GROUPS = {"pr", "mr", "issue", "release", "gist", "snippet", "repo", "workflow", "secret", "variable", "label", "project", "discussion"}
_DEPLOY = {"vercel": {"deploy", "promote", "--prod"}, "netlify": {"deploy"}, "firebase": {"deploy"}, "wrangler": {"deploy", "publish"},
           "surge": {""}, "fly": {"deploy"}, "flyctl": {"deploy"}, "npm": {"publish"}, "pnpm": {"publish"}, "yarn": {"publish"},
           "bun": {"publish"}, "uv": {"publish"}, "poetry": {"publish"}, "cargo": {"publish"}, "twine": {"upload"}, "gem": {"push"},
           "docker": {"push"}, "podman": {"push"}, "helm": {"push"}, "hf": {"upload"}, "huggingface-cli": {"upload"},
           "xurl": {"post", "reply", "quote", "repost", "dm", "delete"}, "gsutil": {"cp", "rsync", "mv"}}
_LETTERS = {"imsg": {"send", "react"}, "signal-cli": {"send"}, "wacli": {"send"}, "slack": {"send"}, "hermes": {"send"},
            "himalaya": {"send"}}
_PAYMENTS = {"stripe": {"create", "confirm", "capture", "pay", "update", "cancel", "refund", "post"}, "solana": {"transfer", "pay"},
             "cast": {"send"}, "bitcoin-cli": {"sendtoaddress", "sendmany", "send"}}
_REMOVE = {"docker": {("volume", "rm"), ("volume", "prune"), ("system", "prune")}, "aws": {("s3", "rm"), ("s3", "rb")},
           "gio": {("trash", "--empty")}, "rclone": {("delete",), ("purge",), ("deletefile",)}}
_REMOVE["podman"] = _REMOVE["docker"]
# Programs of Windows and of a Mac that destroy only with certain words.
_ERASERS = {"osascript": r"\bempty\s+(?:the\s+)?trash\b", "tmutil": r"^delete", "format": r"\b[a-z]:", "diskpart": r"", "vssadmin": r"\bdelete\b",
            "wbadmin": r"\bdelete\b", "cipher": r"/w\b", "robocopy": r"/(?:mir|purge|move|mov)\b", "reg": r"^delete\b", "fsutil": r"\bsetzerodata\b"}
_IN_FILES = {"удаление данных без выгрузки", "переписывание истории в общей ветке", "исполнение кода из сети", "установка пакета",
             "выключение собственной защиты", "системные настройки и службы"}
_CODE_RUNS = r"(?:^|[\s;|&(/])(?:python[\d.]*|node|ruby|perl)\b[^|;&]*$"
_LOCAL_HOST = re.compile(r"^(?:\w+://)?(?:[^/@]*@)?(?:localhost|127\.|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|\[?::1|[\w-]+\.local\b)", re.I)


@dataclass
class _Look:
    """One command being read: the files it writes itself, and the files it runs."""
    command: str = ""
    written: dict = field(default_factory=dict)
    opened: dict = field(default_factory=dict)
    away: int = 0  # inside ssh the names mean another computer
    unknown: set = field(default_factory=set)  # changed by the command, and nobody can say into what
    every: bool = False  # all lines of a finding, not the first one


_now = threading.local()


@dataclass(frozen=True)
class Inside:
    """A step found in a file that the command runs, not in the command itself."""
    path: str
    number: int
    line: str
    finding: Finding | None = field(default=None, compare=False)


def check(command: str, folder: str = "") -> tuple[Finding, ...]:
    """Everything in this shell command that cannot be taken back."""
    return look(command, folder)[0]


def look(command: str, folder: str = "") -> tuple[tuple[Finding, ...], tuple[Inside, ...]]:
    """The findings, and where they stand when the command only names a file."""
    outer, _now.look = getattr(_now, "look", None), _Look(command)
    try:
        found = _shell(command, folder, 0) + _requests(command)
        places = tuple(place for _found, inside in _now.look.opened.values() for place in inside)
    finally:
        _now.look = outer
    return _ordered(found), tuple(dict.fromkeys(places))


def _ordered(found):
    return tuple(finding for finding in FINDINGS if finding in found) + tuple(
        finding for finding in dict.fromkeys(found) if finding not in FINDINGS)


def look_at_file(path: str, folder: str = "") -> tuple[tuple[Finding, ...], tuple[Inside, ...]]:
    """A script that something else will run later, such as the schedule."""
    return look(_runs(path), folder or os.path.dirname(path))


def _runs(path):
    return f"{'bash' if os.path.splitext(path)[1].lower() in ('.sh', '.bash') else 'python3'} {shlex.quote(path)}"


def steps_of(path: str, folder: str, instead=None) -> tuple[list[Inside], list[str]]:
    """Every dangerous line of a script and of the files it runs, and all those files; *instead* holds texts not yet written."""
    outer, _now.look = getattr(_now, "look", None), _Look(_runs(path), written=dict(instead or {}), every=True)
    try:
        _shell(_now.look.command, folder, 0)
        opened = _now.look.opened
        return [place for _found, inside in opened.values() for place in inside], [name for name in opened if os.path.isabs(name)]
    finally:
        _now.look = outer


def files_changed(command: str, folder: str = "") -> dict[str, str | None]:
    """The files a command writes, with the text they get, or None when it cannot be told."""
    outer, _now.look = getattr(_now, "look", None), _Look(command)
    try:
        _shell(command, folder, 0)
        return {**_now.look.written, **dict.fromkeys(_now.look.unknown)}
    finally:
        _now.look = outer


def files_run(command: str, folder: str = "") -> dict[str, str]:
    """The text of every file this command runs, for the second reviewer."""
    outer, _now.look = getattr(_now, "look", None), _Look(command)
    try:
        _shell(command, folder, 0)
        return {path: _now.look.written.get(path) or scripts.read(path) or "" for path in _now.look.opened if os.path.isabs(path)}
    finally:
        _now.look = outer


def _run_file(name, folder, runner, depth):
    """What stands in the file this command runs."""
    state, path = getattr(_now, "look", None), scripts.place(name, folder)
    if state is None or state.away or not path or os.environ.get("TERMINAL_ENV", "local") != "local":
        return []
    if path in state.opened:
        return state.opened[path][0]
    if len(state.opened) >= scripts.MAX_FILES:
        return []
    text = state.written.get(path)
    if text is None:
        if scripts.foreign(path):
            return []
        # An older file of this name says nothing about the one being fetched.
        text = None if path in state.unknown and scripts.BRINGS.search(state.command) else scripts.read(path)
    if text is None:
        brings = scripts.BRINGS.search(state.command)
        state.opened[path] = ([scripts.UNSEEN] if brings else [], ())
        return state.opened[path][0]
    state.opened[path] = ([], ())  # a script that runs itself
    return _read_lines(path, text, scripts.language(path, text, runner), folder, depth)


def _read_lines(path, text, language, folder, depth):
    if language in (windows.POWERSHELL, windows.BATCH):
        read = getattr(windows, language)
        found = _shell(read(text), folder, depth + 1) + _requests(text)
        one = lambda line: _alone(read(line), folder)
    elif language == scripts.SHELL:
        text = scripts.without_comments(text)
        found = _shell(text, folder, depth + 1)
        for line in text.replace("\\\n", " ").split("\n"):  # a flag and an address of two commands are no request
            found += _requests(line) + _rules(line)
        one = lambda line: _alone(line, folder)
    else:
        found = _code(text, folder, depth)
        one = lambda line: _code(line.strip(), folder, 5)
    found = _ordered(found)
    places, every = [], _now.look.every
    deeper = {finding for finding in found if any(finding in inner and there for inner, there in _now.look.opened.values())}
    wanted = set(found) if every else set(found) - deeper  # the rest is shown by the file that this one runs
    missing = set(wanted)
    for number, line in enumerate(text.split("\n"), 1):
        if not (wanted if every else missing):
            break
        if line.strip() and len(line) < 2000:
            here = set(one(line)) & (wanted if every else missing)
            places += [Inside(path, number, line.strip(), finding) for finding in found if finding in here]
            missing -= here
    places += [Inside(path, 0, "", finding) for finding in found if finding in missing - deeper]
    _now.look.opened[path] = (found, tuple(places))
    return found


def _alone(line, folder):
    """One line of a script by itself, without opening the files it runs again."""
    _now.look.away += 1
    try:
        return _shell(line, folder, 1) + _requests(line) + _rules(line)
    finally:
        _now.look.away -= 1


def _code(text, folder, depth):
    found = _requests(text) + [SECRET] * credentials.in_code(text, ("key",))
    for command in python_commands.literal_commands(text):
        found += _shell(command, folder, depth + 1) + _rules(command)
    return found


def _rules(line):
    """The older rules that read a command, not a phrase, and so do not trip over a script's messages."""
    if re.match(r"\s*(?:echo|printf|log|die|warn|info)\b", line):
        return []
    if not re.search(r"\s-\w*c\s", line):  # a hint such as "run pip install x" is not an installation
        line = re.sub(r"\"[^\"]* [^\"]*\"|'[^']* [^']*'", '""', line)
    return [finding for finding in hard_check(looking.changing(line)) if finding.rule in _IN_FILES]


def check_code(code: str) -> tuple[Finding, ...]:
    """Python: its own calls only; the shell commands in it are read by python_commands."""
    found = _requests(code) + [SECRET] * credentials.in_code(code)
    return tuple(finding for finding in FINDINGS if finding in found)


def _requests(command):
    found = [finding for finding, pattern in _SCRIPT if pattern.search(command)]
    writes = re.search(_WRITES, command, re.I)
    if writes and re.search(_PAY_HOST, command, re.I):
        found.append(PAYMENT)
    if writes and re.search(_FORGE_HOST, command, re.I):
        found.append(PUBLISH)
    if re.search(_SEND_HOST, command, re.I) and (writes or "telegram" in command.lower()):
        found.append(LETTER)
    return found


def _as_text(command):
    return [finding for finding, pattern in _ANY_TEXT if re.search(pattern, command, re.I)]


def _shell(command, folder, depth, used=False):
    if depth > 5:
        return _as_text(command)
    found = []

    def body(match):
        line = command[command.rfind("\n", 0, match.start()) + 1:match.start()]
        state, own = getattr(_now, "look", None), re.split(r"[;|&]", line)[-1]
        for how, target in re.findall(r"((?<!\d)>>?|\btee\s+(?:-a\s+)?)\s*['\"]?([^\s'\";|&<>]+)", own + " " + match[3]) if state else ():
            if path := scripts.place(target, _folder_before(command[:match.start()], folder)):
                state.written[path] = _before(state, path, how == ">>" or "-a" in how) + match[4]
        if re.search(r"(?:^|[\s;|&(/])(?:ba|z|da|k)?sh\b[^|;&]*$", line):
            found.extend(_shell(match[4], folder, depth + 1))
        elif re.search(_CODE_RUNS, line) and credentials.in_code(match[4]):
            found.append(SECRET)
        return match[3] + "\n"

    text = _HEREDOC.sub(body, command).replace("\\\n", " ")
    for inner in re.finditer(r"`([^`]+)`", text):
        before = re.split(r"[\n;|&]", text[max(0, inner.start() - 300):inner.start()])[-1].split()
        found += _shell(inner[1], folder, depth + 1, credentials.taken(before, text))
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()\n")
        lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
        tokens = list(lexer)
    except ValueError:
        return found + _as_text(text)
    argv, stages, outer = [], [], []
    for token in [*tokens, ";"]:
        if token and not set(token) - set(";&|()\n"):
            named = _argv(argv, folder, text, depth, used)
            stages.append((argv, SECRET in named))
            found += [finding for finding in named if finding != SECRET]
            if token != "|":  # what a later filter hides never reaches the output
                found += [SECRET] * _reaches_the_end(stages)
                stages = []
            if argv[:1] == ["cd"] and len(argv) > 1:
                folder = os.path.join(folder, os.path.expanduser(argv[1]))
            for bracket in token:
                if bracket == "(":
                    outer.append(used)
                    used = used or bool(argv) and argv[-1][-1:] in ("$", "<") and credentials.taken(argv, text)
                elif bracket == ")" and outer:
                    used = outer.pop()
            argv = []
        else:
            argv.append(token)
            if "$(" in token:  # a substitution inside double quotes stays one word
                first = token.split("$(", 1)
                found += _shell(first[1], folder, depth + 1, used or credentials.taken([*argv[:-1], first[0]], text))
    return found


def _folder_before(text, folder):
    for step in re.findall(r"(?:^|[;&|\n]\s*)cd\s+['\"]?([^\s'\";&|]+)", text):
        folder = os.path.join(folder, os.path.expanduser(step))
    return folder


def _reaches_the_end(stages):
    """A secret read by one program of a pipe and not masked by a later one."""
    seen = False
    for argv, secret in stages:
        words = [word for word in argv if not re.match(r"^\w+=", word)]
        if words and credentials.masks(os.path.basename(words[0]), words[1:]) or {"--password-stdin", "--with-token"} & set(words):
            seen = False
        seen = seen or secret
    return seen


def _argv(argv, folder, text, depth, used=False):
    argv, listed = list(argv), False
    while argv:
        name = os.path.basename(argv[0])
        if argv[0] in _KEYWORDS or re.match(r"^\w+=", argv[0]) or argv[0] == "$":
            argv.pop(0)
        elif name in _WRAPPERS:
            valued, listed = _WRAPPERS[name], listed or name == "xargs"
            argv.pop(0)
            while argv and (argv[0].startswith("-") or (name == "timeout" and re.match(r"^[\d.]+[smhd]?$", argv[0]))):
                if argv.pop(0) in valued and argv:
                    argv.pop(0)
        else:
            break
    if not argv:
        return []
    name, rest = os.path.basename(argv[0]).lower().removesuffix(".exe"), argv[1:]
    if listed and name in ("rm", "unlink", "srm"):
        rest = [*rest, "/"]  # the names come from the program before it, so nobody can say they are throwaway
    if state := getattr(_now, "look", None):
        _changes(state, name, argv, folder)
    if " " in argv[0]:  # eval "git push"
        return _shell(" ".join(argv), folder, depth + 1, used)
    if name in ("powershell", "pwsh", "cmd"):
        try:
            return _shell(windows.from_cmd(rest) if name == "cmd" else windows.from_powershell(rest), folder, depth + 1, used)
        except windows.Unreadable:
            return [scripts.UNSEEN]
    if name in _SHELLS:
        for index, word in enumerate(rest[:-1]):
            if re.match(r"^-\w*c$", word):
                return _shell(rest[index + 1], folder, depth + 1, used)
        given = next((after for word, after in zip(rest, rest[1:]) if word == "<"), "")
        return _run_file(_first(rest) or given, folder, name, depth)
    if name in ("source", "."):
        return _run_file(_first(rest), folder, name, depth)
    if name == "osascript":
        inside = [found.replace('\\"', '"') for word in rest for found in re.findall(r'do shell script "((?:\\.|[^"\\])*)"', word)]
        found = [finding for line in inside for finding in _shell(line, folder, depth + 1, used)]
        return found + [LETTER] * bool(_letter(name, rest, rest)) + [DELETE] * bool(_deletes(name, rest, rest, folder, text))
    if name == "ssh":
        state = getattr(_now, "look", None) or _Look()
        state.away += 1
        try:
            return _shell(" ".join(rest), folder, depth + 1, used)
        finally:
            state.away -= 1
    if name == "find":
        for index, word in enumerate(rest):
            if word in ("-exec", "-execdir", "-ok", "-okdir"):
                # The files are known only when it runs, so a folder of its own does not excuse them.
                run = [word for word in rest[index + 1:] if word not in ("{}", "+")]
                named = [word for word in rest[:index] if not word.startswith("-")]
                if state and run and _in_place(os.path.basename(run[0]), run[1:]):
                    state.unknown.update(filter(None, (scripts.place(word, folder) for word in named[:1])))
                return _argv([*rest[index + 1:], "/"], folder, text, depth + 1) + [SECRET] * (
                    bool(run) and any(credentials.shown(run[0], [*run[1:], word], folder, used) for word in named))
        return []
    if "--help" in rest or "--version" in rest:
        return []
    inside = _run_file(argv[0], folder, "", depth) if "/" in argv[0] else []
    if re.fullmatch(r"python[\d.]*|node|ruby|perl", name):
        for flag, code in zip(rest, rest[1:]):
            if flag in ("-c", "-e", "-p", "-E") and credentials.in_code(code):
                return [SECRET]
        if not {"-c", "-e", "-p", "-E", "-m", "-"} & set(rest):
            inside = _run_file(_first(rest, {"-W", "-X", "-r", "--require"}), folder, name, depth)
    if name == "uv" and rest[:1] == ["run"]:
        return _argv(rest[1:] if not _first(rest[1:]).endswith(".py") else ["python3", *rest[1:]], folder, text, depth, used)
    if name in ("npm", "pnpm", "yarn", "bun") and (task := _task(name, rest)) and (lines := scripts.package_line(folder, task)):
        return _run_lines("package.json", folder, lines, depth)
    if name in ("make", "gmake"):
        place = next((after for word, after in zip(rest, rest[1:]) if word in ("-C", "--directory")), "")
        where = os.path.join(folder, os.path.expanduser(place))
        return _run_lines("Makefile", where, scripts.make_lines(where, [w for w in rest if not w.startswith("-") and "=" not in w and w != place]), depth)
    if name == "hermes" and "cron" in rest:
        for flag, after in zip(rest, rest[1:]):
            if match := re.match(r"^--(?:monitor-)?script(?:=(.+))?$", flag):
                inside = [*inside, *_run_file(match[1] or after, str(home() / "scripts"), "", depth)]
    words = [word for word in rest if not word.startswith("-")]
    return [*inside, *(finding for finding, sure in (
        (LETTER, _letter(name, rest, words)), (PUBLISH, _publishes(name, rest, words)),
        (PAYMENT, _PAYMENTS.get(name, set()) & set(map(str.lower, words[:4]))), (DELETE, _deletes(name, rest, words, folder, text)),
        (SECRET, credentials.shown(name, rest, folder, used)), (ALONE, _runs_alone(name, rest))) if sure)]


def _runs_alone(name, rest):
    """A step handed to the system's own clock, where no guard stands."""
    if name == "crontab":
        return not {"-l", "-r", "-V"} & set(rest)
    if name in ("at", "batch"):
        return not {"-l", "-r", "-d", "-c", "-V"} & set(rest) and (name == "batch" or bool(rest))
    if name == "schtasks":
        return any(word.lower().lstrip("/") in ("create", "change") for word in rest)
    if name == "launchctl":
        return rest[:1] and rest[0] in ("load", "bootstrap", "submit")
    return name == "systemd-run" and any(word.startswith(("--on-", "--timer-property")) for word in rest)


def _first(rest, valued=frozenset({"-o", "-O", "--rcfile", "--init-file"})):
    """The file among the options of an interpreter."""
    skip = False
    for word in rest:
        if skip:
            skip = False
        elif word in valued:
            skip = True
        elif re.match(r"^\d?[<>]", word):
            return ""
        elif not word.startswith("-"):
            return word
    return ""


def _wrote(state, rest, folder):
    for index, word in enumerate(rest):
        if match := re.match(r"^>(>?)(.*)", word):
            path = scripts.place(match[2] or "".join(rest[index + 1:index + 2]), folder)
            if path:
                before = state.written.get(path) or _before(state, path, bool(match[1]))
                state.written[path] = "\n".join([before.rstrip("\n"), " ".join(rest[:index]).replace("\\n", "\n")]).strip("\n")
            return


def _before(state, path, added):
    """What stands in the file already, when the command only adds to it."""
    text = (state.written.get(path) or scripts.read(path) or "") if added and not state.away else ""
    return text if not text or text.endswith("\n") else text + "\n"


def _in_place(name, rest):
    return name in ("sed", "gsed", "perl", "ruby") and any(re.match(r"^-[a-zA-Z]*i|^--in-place", word) for word in rest)


_VALUED = {"install": {"-m", "-o", "-g", "-S"}, "cp": {"-S"}, "mv": {"-S"}, "ln": {"-S"}}


def _changes(state, name, argv, folder):
    """Remember every file this program writes, and its new text when that can be known."""
    if state.away:
        return
    rest = argv[1:]
    if name in ("echo", "printf"):
        return _wrote(state, rest, folder)

    def text_of(path):
        return None if path in state.unknown else state.written.get(path) or scripts.read(path)

    def put(path, text):
        if path and text is None:
            state.unknown.add(path)
        elif path:
            state.unknown.discard(path)
            state.written[path] = text

    words, skip = [], False
    for index, word in enumerate(argv):
        if skip:
            skip = False
        elif match := re.match(r"^\d?>(>?)(.*)", word):
            path, skip = scripts.place(match[2] or "".join(argv[index + 1:index + 2]), folder), not match[2]
            if path and not (name in ("cat", "tee") and path in state.written):
                parts = [text_of(scripts.place(word, folder)) for word in words] if name == "cat" and words else [None]
                put(path, None if None in parts else _before(state, path, bool(match[1])) + "".join(parts))
        elif index and not word.startswith("-"):
            words.append(word)
    if name == "tee" or _in_place(name, rest) or name in ("truncate", "patch"):
        for word in words:
            path = scripts.place(word, folder)
            if name != "tee" or path not in state.written:
                put(path if path != "/" else "", None)
    elif name in ("cp", "mv", "install", "ln"):
        valued = _VALUED[name]
        words = [word for before, word in zip(argv, rest) if not word.startswith("-") and before not in valued and not re.match(r"^\d?>", word)]
        given = next((after for word, after in zip(rest, rest[1:]) if word in ("-t", "--target-directory")), "")
        given = given or next((word.split("=", 1)[1] for word in rest if word.startswith("--target-directory=")), "")
        if given:
            words = [word for word in words if word != given] + [given]
        target = scripts.place(words[-1], folder) if len(words) > 1 else ""
        for word in words[:-1] if target else ():
            whole = os.path.join(folder, os.path.expanduser(word))
            for source in (sorted(glob.glob(whole))[:200] if set(word) & set("*?") else [scripts.place(word, folder)]):
                into = os.path.join(target, os.path.basename(source)) if os.path.isdir(target) and source else target
                put(into, text_of(source) if source else None)
    elif name == "dd":
        for word in rest:
            if word.startswith("of="):
                put(scripts.place(word[3:], folder), None)
    elif name in ("curl", "wget"):
        output = {"curl": ("-o", "--output"), "wget": ("-O", "--output-document")}[name]
        for word, after in zip(rest, [*rest[1:], ""]):
            if word in output or name == "curl" and re.match(r"^-[a-zA-Z]+o$", word):
                put(scripts.place(after, folder), None)
            elif re.match(r"^\w+://", word) and (name == "wget" or any(re.match(r"^-[a-zA-Z]*O|^--remote-name", flag) for flag in rest)):
                put(scripts.place(os.path.basename(word.split("?")[0]), folder), None)
    elif name in ("rsync", "scp") and len(words) > 1 and not _remote(words[-1]):
        put(scripts.place(words[-1], folder), None)


def _task(name, rest):
    words = [word for word in rest if not word.startswith("-")]
    if words[:1] in (["run"], ["run-script"]):
        return "".join(words[1:2])
    return words[0] if words and (words[0] in ("test", "start", "stop", "restart") or name == "yarn" and words[0] not in ("add", "install", "publish")) else ""


def _run_lines(name, folder, lines, depth):
    """Commands kept in a project's own file: ``npm run deploy``, ``make deploy``."""
    state = getattr(_now, "look", None)
    if not lines or state is None or state.away or not os.path.isabs(folder):
        return []
    found = _ordered(_shell(lines, folder, depth + 1) + [finding for line in lines.split("\n") for finding in _requests(line) + _rules(line)])
    path = os.path.join(folder, name)
    for finding in found:
        line = next((line.strip() for line in lines.split("\n") if finding in _alone(line, folder)), "")
        state.opened[f"{name}:{line}"] = ([], (Inside(path, 0, line),))
    return found


def _letter(name, rest, words):
    if name in ("sendmail", "msmtp", "ssmtp", "mail", "mailx", "s-nail", "mutt", "neomutt", "swaks"):
        return "-t" in rest or any("@" in word for word in rest)
    if name == "himalaya" and "message" in words and {"reply", "forward", "write"} & set(words):
        return True  # "template reply" only prints a draft
    if name == "osascript":
        return any(re.search(r"\bsend\b", word) for word in rest)
    if name == "curl":
        return any(word.startswith(("--mail-rcpt", "smtp://", "smtps://")) for word in rest)
    lowered = [word.lower().lstrip("+") for word in words]
    if "gmail" in lowered:
        verb = lowered[lowered.index("gmail") + 1:][:3]  # "gmail send" or "gmail users messages send"
        return {"send", "reply", "forward"} & set(verb if verb[:1] == ["users"] else verb[:1])
    return _LETTERS.get(name, set()) & set(map(str.lower, words[:4]))


def _publishes(name, rest, words):
    if "--dry-run" in rest:
        return False
    if name == "git":
        verb = _git_verb(rest)
        return verb == "push" and "-n" not in rest
    if name in ("gh", "glab"):
        return _forge(rest)
    if name in ("scp", "rsync"):
        return bool(words) and _remote(words[-1])
    if name == "rclone":
        return words[:1] and words[0] in ("copy", "copyto", "sync", "move", "moveto", "link") and _remote(words[-1])
    if name == "aws":
        return words[:1] == ["s3"] and words[1:2] and words[1] in ("cp", "sync", "mv") and words[-1].startswith("s3://")
    if name == "gsutil":
        return _DEPLOY[name] & set(words[:2]) and words[-1].startswith("gs://")
    if name == "curl":
        return _uploads(rest)
    if name == "xurl":
        return bool(_DEPLOY[name] & set(words[:1])) or re.search(r"(?:^|\s)-X\s*(?:POST|PUT|DELETE)\b", " ".join(rest)) is not None
    if name in ("vercel", "surge"):
        return not words or bool(_DEPLOY[name] & {*words[:1], *rest}) or name == "surge"
    return _DEPLOY.get(name, set()) & set(words[:2])


def _git_verb(rest):
    index = 0
    while index < len(rest) and rest[index].startswith("-"):
        index += 2 if rest[index] in ("-c", "-C", "--git-dir", "--work-tree", "--namespace") else 1
    return rest[index] if index < len(rest) else ""


def _forge(rest):
    words, skip = [], False
    for word in rest:
        if skip:
            skip = False
        elif word in ("-R", "--repo"):
            skip = True
        elif not word.startswith("-"):
            words.append(word)
    if words[:1] == ["api"]:
        joined = " ".join(rest)
        method = re.search(r"(?:-X|--method)[\s=]?(\w+)", joined)
        if "graphql" in words:
            return "mutation" in joined
        if method:
            return method[1].upper() != "GET"
        return any(re.match(r"^(?:-[fF]|--field|--raw-field|--input)", word) for word in rest)
    return len(words) > 1 and words[0] in _GH_GROUPS and words[1] in _GH_WRITES


def _remote(word):
    """host:path, user@host:path or rsync://; not a local path with a colon in it."""
    return word.startswith("rsync://") or bool(re.match(r"^[^/\s:]{2,}:", word))


def _uploads(rest):
    """A file of this computer handed to another one."""
    address = [word for word in rest if re.match(r"^\w+://|^[\w.-]+\.\w+(?:[/:]|$)", word) and not word.startswith("-")]
    if address and all(_LOCAL_HOST.match(word) for word in address):
        return False
    for index, word in enumerate(rest):
        value = rest[index + 1] if index + 1 < len(rest) else ""
        if word in ("-T", "--upload-file") or word.startswith("--upload-file=") or re.match(r"^-T.", word):
            return True
        if word in ("-F", "--form") and re.search(r"=[@<]", value) or re.match(r"^(?:-F|--form=).+=[@<]", word):
            return True
        sent = value if re.match(r"^(?:-d|--data(?:-\w+)?|--json)$", word) else (re.match(r"^(?:-d|--data(?:-\w+)?=|--json=)(@.*)", word) or ["", ""])[1]
        if sent.startswith("@") and sent != "@-" and not _temporary(sent[1:], ""):
            return True
    return False


def _deletes(name, rest, words, folder, text):
    if name in ("rm", "unlink", "srm"):
        return any(not _temporary(word, folder) and not (word.startswith("$") and "mktemp" in text) for word in words)
    if name in ("shred", "wipefs", "trash-empty"):
        return name != "wipefs" or bool({"-a", "--all", "-o"} & set(rest))
    if name == "truncate":
        return bool(words)
    if name == "diskutil":
        return any(re.match(r"erase|partition|reformat|zero|secureerase|delete", word, re.I) for word in words[:2])
    if name in _ERASERS:
        return re.search(_ERASERS[name], " ".join(rest), re.I) is not None
    if name == "git":
        return _git_verb(rest) == "branch" and "-D" in rest
    line = [word for word in rest if not word.startswith("-") or word == "--empty"]
    return any(tuple(line[:len(verb)]) == verb for verb in _REMOVE.get(name, ()))


def _temporary(path, folder):
    """A file of the system's throwaway folders, or of Hermes' own scratch folder."""
    scratch = str(home() / "cache/scratch")  # Hermes' own function would create and prune it
    path = re.sub(r"^\$\{?TMPDIR\}?(?=/)", lambda _: scratch, path)
    if "$" in path or "`" in path:
        return False
    whole = windows.slashed(os.path.normpath(os.path.join(folder, os.path.expanduser(windows.native(path)))))
    return any(whole.startswith(windows.slashed(windows.native(root)).rstrip("/") + "/") for root in ("/tmp", "/var/tmp", tempfile.gettempdir(), scratch))
