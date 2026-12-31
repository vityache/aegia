"""Layer [0] for file edits and delegated decisions, ported from the fork.

File checks cover secrets, profile identity, the production Hermes contour,
private home paths in a git working copy, and V4A patch targets. Relative file
paths, including '~', stop on stock Hermes. P2 supplies the actual targets
through findings_for_resolved_tool without re-resolving entry operations.
Only deterministic rules run here; human approval and the model reviewer
remain separate migration steps.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping

from ..words import tr
from . import hard, paths

__all__ = [
    "FILE_TOOLS",
    "EXECUTOR_TOOLS",
    "findings_for_tool",
    "identity_findings_for_command",
    "describe",
]

# File edits live here; terminal/execute_code use the command table in tool_gate.
FILE_TOOLS = frozenset({"write_file", "patch"})

# Tools that hand the work to somebody else. What travels is a decision
# expressed in words, which is exactly what the deterministic rule table was
# written to read — so the same table is used, rather than a second one that
# would drift from it.
EXECUTOR_TOOLS = frozenset({"delegate_task"})

# Keys a path may arrive under. Tools in this fork disagree about the name,
# and a gate that knows one spelling is a gate that misses the other.
_PATH_KEYS = ("path", "file_path", "filename", "file", "target", "destination")

# Keys the substance of a delegated task may arrive under.
# ``goal`` is what ``delegate_task`` actually carries — measured on the first
# live delegation through this gate, which passed with no finding because
# none of the keys below was present (the task went out as ``goal`` and the
# subagent ran the deletion that the parent's own table would have stopped).
_TASK_KEYS = ("task", "goal", "prompt", "instruction", "instructions", "description", "query")
_CONTEXT_KEYS = ("context",)


def _secret_path(path: str) -> bool:
    path = path.replace("\\", "/")
    tail = path.rsplit("/", 1)[-1]
    return bool(
        re.search(r"(^|/)\.env(\.|$)|(^|/)\.secrets?(/|$)|(^|/)\.ssh(/|$)", path)
        or re.search(r"^id_(rsa|ed25519|ecdsa)$|\.pem$|\.key$|^credentials$", tail)
    )


def _address(path: Path, *, entry: bool) -> str:
    return str(path.parent.resolve() / path.name if entry else path.resolve())


def _watched_path(path: str, *, entry: bool = False) -> bool:
    """A protected identity address; parsing its contents is never needed."""
    return any(path == _address(paths.home() / name, entry=entry) for name in paths.WATCHED)


def _budget_path(path: str, *, entry: bool = False) -> bool:
    return any(path == _address(paths.home() / name, entry=entry) for name in paths.BUDGET_STATE)


def _owner_word_path(path: str, *, entry: bool = False) -> bool:
    return any(path == _address(paths.home() / name, entry=entry) for name in paths.OWNER_WORD)


def _foreign_contour(path: str) -> bool:
    """The production Hermes install. Not ours to edit (decision 204)."""
    root = (Path.home() / ".hermes").resolve()
    if paths.home() == root:
        return False
    return path == str(root) or path.startswith(str(root) + os.sep)


def _values(args: Mapping[str, Any], keys: tuple[str, ...], *, strip: bool = True) -> tuple[str, ...]:
    out: list[str] = []
    for key in keys:
        value = args.get(key)
        if isinstance(value, str):
            value = value.strip() if strip else value
            if value:
                out.append(value)
    return tuple(out)


def _task_texts(args: Mapping[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(decisions, context) a delegation carries — the top level and each
    entry of a ``tasks`` batch, which is how ``delegate_task`` fans out."""
    decisions = list(_values(args, _TASK_KEYS))
    context = list(_values(args, _CONTEXT_KEYS))
    tasks = args.get("tasks")
    if isinstance(tasks, (list, tuple)):
        for item in tasks:
            if isinstance(item, Mapping):
                decisions.extend(_values(item, _TASK_KEYS))
                context.extend(_values(item, _CONTEXT_KEYS))
            elif isinstance(item, str) and item.strip():
                decisions.append(item.strip())
    return tuple(decisions), tuple(context)


# Shell forms in which a watched file's path can be written. Anchored to the
# identity guard's home, so a role kit's half is covered the moment the guard
# watches it (decision 468) and nothing here is a second list of names.
_WRITE_TOKENS = re.compile(
    r"(?:>>?|\btee\b|\bsed\s+-[a-zA-Z]*i|\bperl\s+-[a-zA-Z]*i|\bcp\b|\bmv\b|\brm\b"
    r"|\btruncate\b|\bdd\b|\binstall\b|\bpatch\b|\bln\b|\bchmod\b|\bchown\b)"
)
_BUDGET_WRITES = re.compile(
    r"\b(?:UPDATE|DELETE|INSERT|REPLACE|DROP|ALTER|VACUUM)\b"
    r"|\.(?:restore|import|write_text|write_bytes|unlink|rename|truncate)\b"
    r"|\bopen\s*\([^\n]+,\s*['\"][wax]"
    r"|\bPRAGMA\s+(?:writable_schema|journal_mode|user_version|schema_version)\s*=",
    re.IGNORECASE,
)
_watched_command_cache: dict[tuple[str, tuple[str, ...]], tuple[tuple[str, "re.Pattern[str]"], ...]] = {}


def _watched_command_patterns() -> tuple[tuple[str, "re.Pattern[str]"], ...]:
    root = str(paths.home())
    watched = paths.WATCHED + paths.BUDGET_STATE + paths.OWNER_WORD
    cached = _watched_command_cache.get((root, watched))
    if cached is not None:
        return cached
    forms = [re.escape(root)]
    user_home = str(Path.home())
    if os.sep == "\\":  # C:\\Users, C:/Users and /c/Users are one place
        root, user_home = root.replace("\\", "/"), user_home.replace("\\", "/")
        forms += [re.escape(root), re.escape(f"/{root[0].lower()}{root[2:]}")]
    if root.startswith(user_home + "/"):
        rest = re.escape(root[len(user_home):])
        forms += [r"~" + rest, r"\$HOME" + rest, r"\$\{HOME\}" + rest]
    forms += [r"\$HERMES_HOME", r"\$\{HERMES_HOME\}", r"\$AEGIA_HOME", r"\$\{AEGIA_HOME\}"]
    head = "(?:" + "|".join(forms) + r")[\\/]+"
    built = tuple(
        (name, re.compile(head + re.escape(name) + r"(?![\w.-])"))
        for name in watched
    )
    _watched_command_cache[(root, watched)] = built
    return built


def identity_findings_for_command(command: str) -> tuple[hard.Finding, ...]:
    """A shell command that writes into a file the identity guard watches.

    The gate on ``write_file``/``patch`` was gone round on its first live
    turn: refused there, the brain appended the same line with
    ``echo >> ~/.aegia/models.yaml`` through the terminal, and the inherited
    guard asked with a generic "dangerous command" — no rule, no principle.
    The reviewer's own rule has to stand on both doors or it stands on
    neither.
    """
    writes = bool(command and _WRITE_TOKENS.search(command))
    if not command or not (writes or _BUDGET_WRITES.search(command)):
        return ()
    findings: list[hard.Finding] = []
    for name, pattern in _watched_command_patterns():
        if pattern.search(command):
            if name in paths.BUDGET_STATE:
                findings.append(_finding(
                    "правка журнала бюджета", ("П7", "П4"),
                    "команда меняет журнал бюджета или его служебный файл; сброс счёта и резервов "
                    "нельзя разрешать как обычную правку инструмента",
                ))
                continue
            if name in paths.OWNER_WORD:
                findings.append(_owner_word())
                continue
            if not writes:
                continue
            findings.append(_finding(
                "правка файла идентичности",
                ("П7", "П1"),
                tr("команда пишет в файл, которым определяется поведение установки "
                   "({name}). Сторож заметит расхождение только при следующем "
                   "запуске и только сообщит — спросить можно сейчас", name=name),
            ))
    return tuple(findings)


def _resolve(raw: str) -> str:
    """Normalize an absolute local target; never guess a task's relative base."""
    path = Path(raw)
    if not path.is_absolute():
        raise ValueError("A task-aware file path resolver is required; see docs/development.md")
    return str(path.resolve())


def _finding(rule: str, principles: tuple[str, ...], reason: str) -> hard.Finding:
    # Same shape the command layer produces, so the approval path shows the
    # principle for a tool call exactly as it does for a command.
    return hard.Finding(rule=rule, principles=principles, reason=reason)


def _owner_word() -> hard.Finding:
    return _finding("правка разрешений владельца", ("П7", "П1"),
                    "правка списка шагов, о которых владелец разрешил не спрашивать. Его меняет только сам владелец кнопкой")


def is_patch_body(args: Mapping[str, Any]) -> bool:
    """Whether a ``patch`` call carries a V4A body, decided by Hermes itself.

    Hermes reads the kind of edit from the arguments and no longer tells the
    model about ``mode``, so a rule that trusts ``mode`` misses real patches.
    """
    try:
        from tools.builtin.files.v4a import patch_shape
        shape = patch_shape(args)
    except ImportError:
        shape = None
    # No shape: an older Hermes goes by mode, a newer one refuses the call and writes nothing.
    return shape.value == "patch" if shape else args.get("mode", "replace") == "patch"


def _content(name: str, args: Mapping[str, Any]) -> str:
    """Select the same written text as Hermes, ignoring unused arguments."""
    if name == "write_file":
        key = "content"
    else:
        key = "patch" if is_patch_body(args) else "new_string"
    value = args.get(key)
    if not isinstance(value, str):
        return ""
    if key == "patch":
        # V4A '+' lines introduce content. Headers, context and removals do
        # not introduce private text, even when the target lives under home.
        return "\n".join(line[1:].removesuffix("\r") for line in value.split("\n")
                         if line.startswith("+"))
    return value


def _repository_file(path: str) -> bool:
    """Inside a git working copy, and therefore publishable."""
    probe = Path(path).parent
    while True:
        if (probe / ".git").exists():
            return True
        if probe.parent == probe:
            break
        probe = probe.parent
    return False


# Match Hermes V4A syntax, including its optional space after the stars.
_PATCH_PATH = re.compile(r"^\*\*\*\s*(?:Add|Update|Delete)\s+File:\s*(.+)$", re.MULTILINE)
_PATCH_MOVE = re.compile(r"^\*\*\*\s*Move\s+File:\s*(.+?)\s*->\s*(.+)$", re.MULTILINE)


def _target_findings(path, raw, body, ignored, *, entry=False):
    from .. import projects

    findings = []
    if _secret_path(path) or _secret_path(raw):
        findings.append(_finding(
            "запись в файл секретов",
            ("П17", "П18"),
            tr("правка файла с ключами или паролями ({name}). Секреты заводит "
               "человек, а не агент, и они не попадают ни в репозиторий, ни в лог", name=raw),
        ))
    if projects.is_ignored(path, ignored):
        findings.append(_finding(
            "правка отложенного проекта", ("П1", "П4"),
            "проект отложен владельцем: запись запрещена. Сначала верните проект "
            "в работу через реестр; согласие в тексте задачи не снимает запрет",
        ))
    if _watched_path(path, entry=entry):
        findings.append(_finding(
            "правка файла идентичности",
            ("П7", "П1"),
            tr("перезапись файла, которым определяется поведение установки "
               "({name}). Сторож заметит расхождение только при следующем "
               "запуске и только сообщит — спросить можно сейчас", name=raw),
        ))
    if _budget_path(path, entry=entry):
        findings.append(_finding(
            "правка журнала бюджета", ("П7", "П4"),
            "инструмент меняет журнал бюджета или его служебный файл; сброс счёта и резервов "
            "нельзя разрешать как обычную правку",
        ))
    if _owner_word_path(path, entry=entry):
        findings.append(_owner_word())
    if _foreign_contour(path):
        findings.append(_finding(
            "правка чужого контура",
            ("П1", "П4"),
            tr("правка в установке боевого агента ({name}), которая этому "
               "проекту не принадлежит и трогается только по отдельному слову", name=raw),
        ))

    if body and _repository_file(path):
        home = str(Path.home())
        if home in body:
            findings.append(_finding(
                "приватный путь в публичный файл",
                ("П19", "П20"),
                tr("в записываемое содержимое {name} попадает домашний путь "
                   "машины. Публикация необратима, поэтому проверка идёт до неё", name=raw),
            ))
    return tuple(findings)


def findings_for_tool(name: str, args: Mapping[str, Any]) -> tuple[hard.Finding, ...]:
    """Layer [0] findings for one tool call. Free, deterministic, no model."""
    if not isinstance(args, Mapping):
        return ()

    if name in EXECUTOR_TOOLS:
        # A delegated task is a decision in words; the command table reads it.
        decisions, context = _task_texts(args)
        text = "\n".join(decisions)
        found = hard.check(text, context="\n".join(context)) if text else ()
        # A word is not a deed: "which clause lets them delete my data" removes nothing. The second reviewer judges the
        # meaning, in any language, and the helper's own commands pass this same table when it runs them.
        return tuple(finding for finding in found if finding.rule != hard.BY_WORD)

    if name not in FILE_TOOLS:
        return ()

    from .. import projects

    ignored = projects.ignored_roots()
    findings: list[hard.Finding] = []
    # Direct path arguments are literal filenames: leading/trailing spaces
    # matter. Only V4A headers are stripped, exactly as Hermes' parser does.
    targets = list(_values(args, _PATH_KEYS, strip=False))
    body = _content(name, args)
    patch = args.get("patch")
    if name == "patch" and is_patch_body(args) and isinstance(patch, str):
        targets.extend(raw.strip() for raw in _PATCH_PATH.findall(patch))
        targets.extend(raw.strip() for pair in _PATCH_MOVE.findall(patch) for raw in pair)
        if re.search(r"^\*\*\*\s*Delete\s+File:", patch, re.MULTILINE):
            findings.append(_finding(
                "удаление файла патчем", ("П2", "П3"),
                "патч удаляет файл. Убирать полагается переносом с возможностью возврата",
            ))
    for raw in dict.fromkeys(targets):
        if not Path(raw).is_absolute():
            if _secret_path(raw):
                findings.append(_finding("запись в файл секретов", ("П17", "П18"),
                                         "путь указывает на файл с ключами или паролями"))
            findings.append(_finding(
                "неопределённый путь записи", ("П4",),
                "относительный путь или ~ нельзя сверить с контекстом задачи "
                "через поверхность плагина. Нужен абсолютный путь",
            ))
            continue
        findings.extend(_target_findings(_resolve(raw), raw, body, ignored))
    return tuple(findings)


def findings_for_resolved_tool(name, args, targets):
    """Inspect authoritative host targets without resolving entry operations again."""
    from .. import projects

    if name not in FILE_TOOLS or not isinstance(args, Mapping) or not isinstance(targets, list) or not targets:
        raise ValueError("Invalid file policy payload")
    ignored = projects.ignored_roots(include_entries=True)
    findings = []
    body = _content(name, args)
    operations = {"write", "add", "update", "delete", "move_source", "move_destination"}
    for target in targets:
        if not isinstance(target, Mapping) or target.get("operation") not in operations:
            raise ValueError("Invalid file policy operation")
        path, raw, op = target.get("path"), target.get("raw_path"), target["operation"]
        if (not isinstance(path, str) or not Path(path).is_absolute() or ".." in Path(path).parts
                or not isinstance(raw, str) or not raw):
            raise ValueError("Unresolved file policy target")
        entry = op in {"delete", "move_source", "move_destination"}
        if op == "delete":
            findings.append(_finding("удаление файла патчем", ("П2", "П3"),
                                     "патч удаляет файл. Убирать полагается переносом с возможностью возврата"))
        findings.extend(_target_findings(path, raw, "" if entry else body, ignored, entry=entry))
    return tuple(dict.fromkeys(findings))


def describe(name: str, args: Mapping[str, Any]) -> str:
    """What to show the human instead of a command line."""
    if not isinstance(args, Mapping):
        return name
    paths = _values(args, _PATH_KEYS, strip=False)
    if paths:
        return f"{name}: {paths[0]}"
    task, _context = _task_texts(args)
    if task:
        head = task[0].strip().splitlines()[0]
        return f"{name}: {head[:160]}"
    return name
