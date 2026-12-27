"""Layer [0]: PowerShell and cmd, put into the words of the shell the guard already reads.

Hermes runs commands through Git Bash on Windows too, so the system's own way of
deleting, sending or reading a key arrives inside ``powershell -Command "…"``,
``cmd /c …`` or a ``.ps1`` or ``.bat`` file. Nothing here is run. The translation
keeps what matters to the guard: which program, which files, which address.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import shlex
import tempfile

POWERSHELL, BATCH = "powershell", "batch"
KINDS = {".ps1": POWERSHELL, ".psm1": POWERSHELL, ".bat": BATCH, ".cmd": BATCH}

_NAMES = {
    "rm": "remove-item ri rm del erase rd rmdir remove-itemproperty rp", "cat": "get-content gc cat type",
    "cp": "copy-item cpi copy cp", "mv": "move-item mi move mv rename-item rni ren", "ls": "get-childitem gci dir ls",
    "curl": "invoke-webrequest iwr invoke-restmethod irm curl wget start-bitstransfer", "echo": "write-output write-host echo write",
    "truncate": "clear-content clc", "wipefs": "format-volume clear-disk remove-partition initialize-disk format",
    "trash-empty": "clear-recyclebin", "sendmail": "send-mailmessage send-mgusermail send-outlookmail",
    "at": "register-scheduledtask register-scheduledjob new-scheduledtask", "tee": "set-content sc add-content ac out-file tee-object",
    "grep": "select-string sls findstr", "cd": "set-location sl cd chdir push-location pushd",
}
_MEANS = {alias: name for name, aliases in _NAMES.items() for alias in aliases.split()}
# Parameters whose value is no file and no address.
_NOT_A_TARGET = {"-filter", "-include", "-exclude", "-encoding", "-erroraction", "-ea", "-credential", "-stream", "-depth", "-tail", "-head",
                 "-totalcount", "-timeoutsec", "-contenttype", "-useragent", "-headers", "-sessionvariable", "-websession", "-delimiter",
                 "-newname", "-filesystem", "-partitionnumber", "-subject", "-from", "-smtpserver", "-port", "-verb", "-windowstyle"}
_TEXT = {"-value", "-inputobject", "-body", "-message"}
_HOME = re.compile(r"^(?:\$home|\$\{?env:(?:userprofile|home)\}?|%userprofile%|%homedrive%%homepath%)(?=[\\/]|$)", re.I)
_ROAMING = re.compile(r"^(?:\$\{?env:|%)(appdata|localappdata)(?:\}|%)?(?=[\\/])", re.I)
_TEMP = re.compile(r"^(?:\$\{?env:(?:temp|tmp)\}?|%te?mp%)(?=[\\/])", re.I)
_CALLS = (
    (re.compile(r"\]::(?:Delete|DeleteFile|DeleteDirectory)\s*\(|\.(?:Delete|Destroy)\s*\(\s*(?:\$true\s*)?\)", re.I), "rm -- ./unknown"),
    (re.compile(r"smtpclient.*\.send(?:async|mailasync)?\s*\(|\.send\s*\(\s*\)", re.I | re.S), "sendmail -t"),
)
_READS = re.compile(r"\]::(?:ReadAllText|ReadAllLines|ReadAllBytes|OpenRead|OpenText)\s*\(\s*['\"]([^'\"]+)", re.I)
_UPLOADS = re.compile(r"\.Upload(?:File|FileAsync|FileTaskAsync)\s*\(\s*['\"]?([^'\",]+)['\"]?\s*,.*?['\"]([^'\"]+)['\"]\s*\)", re.I | re.S)


class Unreadable(ValueError):
    """A command that hides what it does."""


def path(word: str) -> str:
    """A Windows name as the guard writes names: forward slashes, ~ for the owner's folder."""
    word = _HOME.sub("~", word)
    word = _ROAMING.sub(lambda found: "~/AppData/" + {"appdata": "Roaming", "localappdata": "Local"}[found[1].lower()], word)
    word = _TEMP.sub("/tmp", word)
    return word if re.match(r"^\w{2,}://", word) else word.replace("\\", "/")


def slashed(name: str) -> str:
    """For comparing: the same file has one spelling on every system."""
    return name.replace("\\", "/") if os.sep == "\\" else name


def native(name: str) -> str:
    """Git Bash calls a disk /c and the system's throwaway folder /tmp."""
    if os.sep != "\\":
        return name
    if found := re.match(r"^/([a-zA-Z])(?=/|$)", name):
        return found[1].upper() + ":" + (name[2:] or "/")
    return re.sub(r"^/tmp(?=/|$)", lambda _: tempfile.gettempdir(), name)


def from_powershell(rest: list[str]) -> str:
    """What ``powershell <rest>`` runs, as shell text."""
    index = 0
    while index < len(rest):
        word = rest[index].lower().replace("/", "-", 1) if rest[index][:1] in "-/" else ""
        if not word:
            return powershell(" ".join(rest[index:]))
        name = word.lstrip("-")
        after = rest[index + 1:]
        if name in ("e", "ec") or name.startswith("en") and "encodedcommand".startswith(name):
            try:
                return powershell(base64.b64decode("".join(after[:1]), validate=True).decode("utf-16-le"))
            except (binascii.Error, UnicodeDecodeError, ValueError):
                raise Unreadable from None
        if name.startswith("c") and "command".startswith(name):
            return powershell(" ".join(after))
        if name.startswith("f") and "file".startswith(name):
            return shlex.join([_script(after[0]), *after[1:]]) if after else ""
        takes = name in ("ep", "ex", "w", "v") or any(len(name) > 1 and full.startswith(name) for full in (
            "executionpolicy", "windowstyle", "version", "psconsolefile", "inputformat", "outputformat", "configurationname", "workingdirectory"))
        index += 2 if takes else 1
    return ""


def from_cmd(rest: list[str]) -> str:
    """What ``cmd <rest>`` runs. Git Bash writes its switches with two slashes."""
    for index, word in enumerate(rest):
        if match := re.match(r"^/{1,2}[ckr](.*)$", word, re.I):
            return batch(" ".join([match[1], *rest[index + 1:]]).strip())
    return ""


def _script(name):
    name = path(name)
    return name if "/" in name else "./" + name


def powershell(text: str) -> str:
    text = re.sub(r"<#.*?#>", " ", text, flags=re.S)
    calls = [step for pattern, step in _CALLS if pattern.search(text)]
    calls += [shlex.join(["cat", path(found)]) for found in _READS.findall(text)]
    calls += [shlex.join(["curl", "-T", path(name), address]) for address, name in _UPLOADS.findall(text)]
    lines = []
    for argv, end in _statements(text):
        if step := _powershell_step(argv):
            lines.append(step + (" |" if end == "|" else "\n"))
    return "".join(lines).rstrip(" |") + "".join("\n" + call for call in calls)


def _statements(text):
    """Words of each statement, and the mark that ended it."""
    argv, word, quote, given, index = [], "", "", False, 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == quote and text[index + 1:index + 2] == quote:
                word, index = word + char, index + 1
            elif char == quote:
                quote = ""
            elif char == "`" and quote == '"':
                index += 1
                word += text[index:index + 1]
            else:
                word += char
        elif char in "'\"":
            quote, given = char, True
        elif char == "`":
            index += 1
            word += text[index:index + 1].strip("\n")
        elif char == "#" and not word:
            index = text.find("\n", index) - 1 if "\n" in text[index:] else len(text)
        elif char in ";|&\n{}()":
            if word or given:
                argv.append(word)
            if argv:
                yield argv, char
            argv, word, given = [], "", False
        elif char in " \t\r,":
            if word or given:
                argv.append(word)
            word, given = "", False
        else:
            word += char
        index += 1
    if word or given:
        argv.append(word)
    if argv:
        yield argv, ""


def _powershell_step(argv):
    if len(argv) > 2 and argv[0].startswith("$") and argv[1] in ("=", "+="):
        argv = argv[2:]
    argv = argv[1:] if argv[0] in (".", "=") or argv[0].lower() in ("return", "if", "else", "try", "catch", "finally", "foreach", "while") else argv
    if not argv or argv[0].startswith(("$", "[")):
        return ""
    name, rest = argv[0].lower().rsplit("\\", 1)[-1].removesuffix(".exe"), argv[1:]
    if name in ("start-process", "saps", "start"):
        plain = [word for word, before in zip(rest, ["", *rest]) if not word.startswith("-") and before.lower() not in _NOT_A_TARGET]
        joined = " ".join(plain)
        return _powershell_step(joined.split()) if joined else ""
    if name in ("powershell", "pwsh"):
        return from_powershell(rest)
    if name == "cmd":
        return from_cmd(rest)
    means = _MEANS.get(name)
    if means is None:
        return shlex.join([_script(argv[0]) if re.search(r"\.(?:ps1|bat|cmd)$", argv[0], re.I) else path(argv[0]), *map(path, rest)])
    if "-whatif" in (word.lower() for word in rest):
        return ""
    targets, said, flags, skip = [], [], {}, ""
    for word in rest:
        low = word.lower().rstrip(":")
        if skip:
            flags[skip] = word
            if skip in _TEXT:
                said.append(word)
            elif skip not in _NOT_A_TARGET and skip not in ("-method", "-outfile", "-infile"):
                targets.append(path(word))
            skip = ""
        elif re.match(r"^-[a-z]", low):
            skip = low if low in _NOT_A_TARGET | _TEXT | {"-path", "-literalpath", "-destination", "-uri", "-method", "-outfile", "-infile", "-filepath",
                                                          "-driveletter", "-number", "-to", "-form", "-source", "-name"} else ""
            flags.setdefault(low, "")
        else:
            targets.append(path(word))
    if means == "rm":
        return shlex.join(["rm", "--", *(targets or ["./unknown"])])
    if means in ("wipefs", "sendmail", "at"):
        return shlex.join({"wipefs": ["wipefs", "-a"], "sendmail": ["sendmail", "-t"], "at": ["at", "now"]}[means] + targets[:1])
    if means == "truncate":
        return shlex.join(["truncate", "-s", "0", *targets])
    if means == "curl":
        send = flags.get("-infile") or (flags.get("-body", "") if flags.get("-body", "").startswith("@") else "")
        method = flags.get("-method", "").upper()
        return shlex.join(["curl", *(["-T", path(send)] if send else []), *(["-X", method] if method not in ("", "GET", "DEFAULT") else []),
                           *(["-F", "f=@" + path(flags["-form"])] if flags.get("-form") else []),
                           *(["-d", flags["-body"]] if flags.get("-body") and not send else []),
                           *(["-o", path(flags["-outfile"])] if flags.get("-outfile") else []), *targets])
    if means == "tee":
        # Set-Content name text: only the first word is a file.
        return shlex.join(["echo", *(said or targets[1:])]) + " > " + shlex.quote(targets[0]) if targets else ""
    if means == "grep":
        return shlex.join(["grep", "-e", flags.get("-pattern") or "x", *targets[1:], *targets[:1]]) if targets else "grep x"
    return shlex.join([means, *targets])


def batch(text: str) -> str:
    """Lines of cmd or of a .bat file."""
    text = re.sub(r"\^\r?\n", " ", text)
    lines = []
    for line in re.split(r"\r?\n", text):
        line = line.strip().lstrip("@")
        if re.match(r"^(?:rem\b|::)", line, re.I):
            continue
        # The body of "if …" and "for … do" is a command of its own.
        line = re.sub(r"\bdo\b|\belse\b|^if\s+(?:/i\s+)?(?:not\s+)?(?:exist\s+(?:\"[^\"]*\"|\S+)|\S+\s*==\s*\S+)", " & ", line, flags=re.I)
        for part, end in re.findall(r"((?:\"[^\"]*\"|[^&|()\"])+)(\|(?!\|)|&&|\|\||[&()]|$)", line):
            if step := _batch_step(part.strip()):
                lines.append(step + (" |" if end == "|" else "\n"))
    return "".join(lines).rstrip(" |")


def _batch_step(line):
    words = [word.replace('"', "") for word in re.findall(r"(?:\"[^\"]*\"|[^\s\"])+", line)]
    if not words:
        return ""
    # "del/q name" is a name and a switch.
    first = re.match(r"^([a-z]+)((?:/\w+)+)$", words[0], re.I)
    if first and first[1].lower() in _MEANS:
        words[:1] = [first[1], *re.findall(r"/\w+", first[2])]
    name, rest = words[0].lower().rsplit("\\", 1)[-1].removesuffix(".exe").removesuffix(".com"), words[1:]
    if name in ("call", "start"):
        rest = rest[1:] if name == "start" and re.match(r'^start\s+"', line, re.I) else rest
        while name == "start" and rest and rest[0].startswith("/"):
            rest = rest[1:]
        return _batch_step(" ".join(f'"{word}"' if " " in word else word for word in rest))
    if name == "cmd":
        return from_cmd(rest)
    if name in ("powershell", "pwsh"):
        return from_powershell(rest)
    plain = [path(word) for word in rest if not re.match(r"^/{1,2}[a-z?](?::\S*)?$", word, re.I)]
    switches = {word.lower().lstrip("/") for word in rest} - {word.lower() for word in rest}
    if name in ("rd", "rmdir"):
        return shlex.join(["rm", "--", *plain]) if "s" in switches else ""  # without /s it takes only an empty folder
    if name in ("del", "erase", "copy", "move", "ren", "type", "format", "echo", "dir", "cd", "chdir", "pushd"):
        means = _MEANS[name]
        return shlex.join([means, *(["-a"] if means == "wipefs" else []), *plain])
    program = words[0]
    return shlex.join([_script(program) if re.search(r"\.(?:bat|cmd|ps1)$", program, re.I) else path(program), *map(path, rest)])
