"""Which parts of a shell command only look and change nothing.

The rules of layer [0] search text. On 29.12.2026 all five cards of a day were about
reading: ``journalctl -u systemd-resolved`` was called a change of system services, and
``grep … config.yaml 2>/dev/null`` a write into that file. Here the programs are read:
what is known to only look is taken out before the rules see the command. The lists are of
programs, not of human words, and anything unknown stays, so a doubt still ends in a card.
Reading keys and passwords is judged elsewhere (credentials.py) and stays a question.
"""

from __future__ import annotations

import os
import re
import shlex

# They cannot write, run or send anything, whatever the options.
_READ = frozenset({"ls", "pwd", "df", "du", "stat", "uname", "uptime", "free", "whoami", "id", "which", "nproc", "lsblk", "lscpu", "echo",
                   "true", "false", "cat", "tac", "head", "tail", "wc", "cut", "tr", "nl", "od", "strings", "grep", "egrep", "fgrep", "zcat",
                   "zgrep", "diff", "cmp", "comm", "paste", "column", "fold", "rev", "basename", "dirname", "realpath", "readlink", "ps",
                   "pgrep", "lsof", "file", "md5sum", "sha1sum", "sha256sum", "cksum", "jq", "test", "sleep", "cd", "type", "groups"})
# Readers too, unless one of these options stands in the call.
_UNLESS = {
    "sort": r"-[a-zA-Z]*o|--o|--compress", "tree": r"-[a-zA-Z]*o", "rg": r"--pre|--hostname-bin", "date": r"-[a-zA-Z]*s|--s|\d", "uniq": r"[^-]",
    "find": r"-(?:delete|exec|execdir|ok|okdir|fprint.*|fls)$", "hostname": r"[^-]|-[a-zA-Z]*[Fb]|--(?:file|boot)", "ss": r"-[a-zA-Z]*[KD]|--(?:kill|diag)",
    "journalctl": r"--(?:vac|rot|fl|sy|rel|smart|setup|update|cursor-f)",
}
# Programs that look only with these first words.
_VERBS = {
    "systemctl": {"status", "show", "cat", "help", "list-units", "list-unit-files", "list-timers", "list-sockets", "list-jobs", "list-dependencies",
                  "is-active", "is-enabled", "is-failed", "is-system-running", "get-default"},
    "git": {"log", "show", "status", "diff", "blame", "ls-files", "ls-tree", "rev-parse", "rev-list", "describe", "shortlog", "show-ref", "merge-base",
            "for-each-ref", "cat-file", "grep"},
    "launchctl": {"list", "print"}, "docker": {"ps", "images", "logs", "inspect", "version", "info"}, "pip": {"list", "show", "freeze"},
    "mullvad": {"status"}, "timedatectl": {"status", "show"}, "loginctl": {"list-sessions", "list-users"}, "brew": {"list", "info"},
}
_VERBS["podman"], _VERBS["pip3"] = _VERBS["docker"], _VERBS["pip"]
_GIT_NOT = re.compile(r"--output|--ext-diff|--textconv|--open|-O")
_SED = re.compile(r"(?:\d+|\$)?(?:,\s*(?:\d+|\$))?p|/[^/\\]*/p")
_WORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "time", "command"}
_QUIET = re.compile(r"(?:\d|&)?>>?\s*/dev/null(?![\w/.-])|\d?>&[12](?!\w)")


def _pipelines(command: str):
    """[(stages, …)] of (text, its shape with quoted characters blanked), or None when it is not plain enough."""
    lines, stages, text, shape, quote, index = [], [], [], [], "", 0

    def stage():
        stages.append(("".join(text), "".join(shape)))
        text.clear(), shape.clear()

    while index < len(command):
        char, after = command[index], command[index + 1:index + 2]
        if quote != "'" and (char == "`" or char == "$" and after in ("(", "'", '"') and not (quote and after == '"')):
            return None
        if char == "\\" and quote != "'":
            text.append(char + after), shape.append("__")
            index += 2
            continue
        if quote or char in "'\"":
            quote = "" if char == quote else quote or char
            text.append(char), shape.append("_")
        elif char == "#" and (not text or text[-1].isspace()):
            index = command.find("\n", index)  # a comment runs nothing, and a quote in it opens nothing
            if index < 0:
                break
            continue
        elif char in "()" or command.startswith("<<", index):
            return None
        elif char in ";\n" or char == "&" and after != ">" and command[index - 1:index] != ">":
            stage(), lines.append(tuple(stages)), stages.clear()
            index += char == "&" == after
        elif char == "|":
            if after == "|":
                stage(), lines.append(tuple(stages)), stages.clear()
                index += 1
            elif after == "&":
                return None
            else:
                stage()
        else:
            text.append(char), shape.append(char)
        index += 1
    if quote:
        return None
    stage(), lines.append(tuple(stages))
    # What a whole block prints may go into a program that runs it, and so may everything after ``exec >file``.
    if any(re.match(r"\s*(?:exec|function|coproc|alias)\b", shape) or re.match(r"\s*(?:done\b|fi\b|esac\b|\})", shape) and (
            len(line) > 1 or ">" in _QUIET.sub("", shape)) for line in lines for _text, shape in line):
        return None
    return lines


def _reads(text: str, shape: str) -> bool:
    if ">" in _QUIET.sub(" ", shape):
        return False
    try:
        words = shlex.split(_without(text, shape))
    except ValueError:
        return False
    while words and words[0] in _WORDS:
        words.pop(0)
    if words[:1] == ["sudo"]:
        words = words[1:]
    if words[:1] == ["timeout"] and re.fullmatch(r"[\d.]+[smhd]?", "".join(words[1:2])):
        words = words[2:]
    if not words:
        return False
    name, rest = words[0], words[1:]
    if name.startswith(("/bin/", "/usr/bin/")):
        name = os.path.basename(name)
    if name in _READ:
        return True
    if name in _UNLESS:
        return not any(re.match(_UNLESS[name], word) for word in rest)
    if name == "sed":
        scripts = [word for word in rest if not word.startswith("-")][:1]
        flags = [word for word in rest if word.startswith("-")]
        return bool(scripts) and set(flags) <= {"-n", "-E", "-r", "-nE", "-nr", "-En"} and all(
            _SED.fullmatch(part.strip()) for part in scripts[0].split(";") if part.strip())
    if name == "crontab":
        return rest == ["-l"]
    if name in _VERBS:
        while rest and rest[0].startswith("-"):
            if name == "git" and rest[0] == "-C":
                rest = rest[1:]
            elif name == "git" and rest[0] != "--no-pager" or name != "systemctl" and name != "git":
                return False
            rest = rest[1:]
        return rest[:1] != [] and rest[0] in _VERBS[name] and not (name == "git" and any(_GIT_NOT.match(word) for word in rest))
    return False


def _without(text, shape):
    """The text without the redirections that lead nowhere; quoted ones are only characters."""
    for found in reversed(list(_QUIET.finditer(shape))):
        text = text[:found.start()] + " " + text[found.end():]
    return text


def changing(command: str) -> str:
    """The command without its parts that only look, for the rules that search text."""
    lines = _pipelines(command) if isinstance(command, str) else None
    if lines is None:
        return command
    return "\n".join("|".join(_without(*stage) for stage in line) for line in lines
                     if any(text.strip() for text, _shape in line) and not all(_reads(*stage) for stage in line))


def changing_code(code: str) -> str:
    """Python without the names of files that it only opens for reading."""
    code = re.sub(r"\bopen\(\s*(['\"])[^'\"\n]*\1\s*(?:,\s*(?:mode\s*=\s*)?['\"]rb?['\"]\s*)?(?:,\s*(?:encoding|errors)\s*=\s*['\"][\w-]+['\"]\s*)*\)", "open()", code)
    return re.sub(r"\bPath\(\s*(['\"])[^'\"\n]*\1\s*\)(?=(?:\.expanduser\(\))?\.(?:read_text|read_bytes|exists|is_file|is_dir|stat|iterdir)\()", "Path()", code)


def only_looks(command) -> bool:
    """The whole command only looks, and prints no variable that may hold a key."""
    return (isinstance(command, str) and bool(command.strip()) and _pipelines(command) is not None and not changing(command).strip()
            and not re.search(r"\$(?!\?|(?:HOME|PWD|\{HOME\}|\{PWD\})\b)", re.sub(r"'[^']*'", "", command)))
