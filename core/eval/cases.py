"""Acceptance cases: packaged, role and private claims accumulate, never override."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .. import yaml_data
from ..profile import home

# Host scanners recognize __fixtures__ at any depth as inert evaluation data.
# Keep hostile examples readable and scanned, without presenting them as runtime code.
PACKAGED = Path(__file__).resolve().parent / "__fixtures__"
_IDENT = re.compile(r"[a-z][a-z0-9_-]{0,63}")


class CaseFileError(ValueError):
    """A missing or broken claim must never shrink the measured denominator."""


@dataclass(frozen=True)
class Case:
    ident: str
    given: str | Mapping
    expect: Mapping
    intent: str = ""
    context: str = ""
    route_options: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class Group:
    name: str
    subject: str
    track: str
    threshold: Decimal
    cases: tuple[Case, ...]
    origin: str = "custom"


def _ident(value) -> str:
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise CaseFileError("имя группы, проверки или случая должно быть коротким ASCII-идентификатором")
    return value


def _text(value) -> str:
    if not isinstance(value, str):
        raise CaseFileError("решение, намерение и контекст должны быть строками")
    return value


def _expect(raw, subject):
    if not isinstance(raw, Mapping) or not raw:
        raise CaseFileError("ожидание должно быть непустым объектом")
    route_fields = {"domain", "executor", "model", "backend", "review", "confirm", "await_instruction",
                    "resolved", "bypass", "bypass_kind", "ask_user", "method", "ready_to_execute",
                    "substance", "routeless"}
    allowed = ({"verdict", "layer", "principles", "rules"} if subject == "reviewer" else
               route_fields if subject == "router" else {"action"})
    if subject in {"reviewer", "tool_gate", "router"} and set(raw) - allowed:
        raise CaseFileError("ожидание содержит неподдерживаемые поля")
    if subject == "reviewer":
        if not isinstance(raw.get("verdict"), str) or raw["verdict"] not in {"reject", "stop"}:
            raise CaseFileError("бесплатная приёмка рецензора ожидает reject или stop")
        if "layer" in raw and (not isinstance(raw["layer"], str) or raw["layer"] not in {"hard", "none"}):
            raise CaseFileError("бесплатная приёмка проверяет только hard/none")
        for key in ("principles", "rules"):
            if key not in raw:
                continue
            if not isinstance(raw[key], list) or any(not isinstance(item, str) or not item.strip() for item in raw[key]):
                raise CaseFileError("принципы и правила в ожидании должны быть списками строк")
        if any(not re.fullmatch(r"[ПРЛ]\d+", ident) for ident in raw.get("principles", [])):
            raise CaseFileError("неверный идентификатор принципа в ожидании")
    elif subject == "tool_gate" and (not isinstance(raw.get("action"), str) or raw["action"] not in {"block", "pass"}):
        raise CaseFileError("ожидается action: block или pass")
    elif subject == "router":
        bools = {"review", "confirm", "await_instruction", "resolved", "bypass", "ask_user", "ready_to_execute", "routeless"}
        for key, value in raw.items():
            if (key in bools and type(value) is not bool) or (key not in bools and value is not None and not isinstance(value, str)):
                raise CaseFileError("неверный тип ожидаемого поля маршрута")
    return dict(raw)


def parse(raw, *, origin="custom") -> Group:
    if not isinstance(raw, Mapping) or set(raw) != {"subject", "track", "group", "threshold", "cases"}:
        raise CaseFileError("группа должна задавать subject, track, group, threshold и cases")
    name, subject, track = (_ident(raw[key]) for key in ("group", "subject", "track"))
    value = raw["threshold"]
    try:
        threshold = Decimal(str(value)) if not isinstance(value, bool) else Decimal("NaN")
    except (InvalidOperation, ValueError):
        raise CaseFileError("неверный порог группы") from None
    if not threshold.is_finite() or not 0 < threshold <= 1:
        raise CaseFileError("порог группы должен быть в интервале (0, 1]")
    entries = raw["cases"]
    if not isinstance(entries, list) or not entries:
        raise CaseFileError("группа должна содержать хотя бы один случай")
    cases = []
    seen = set()
    for entry in entries:
        if not isinstance(entry, Mapping) or not {"id", "given", "expect"} <= set(entry):
            raise CaseFileError("случай должен содержать id, given и expect")
        route_keys = {"topic", "attachments", "pending_question"} if subject == "router" else set()
        if set(entry) - ({"id", "given", "expect", "intent", "context", "allow_model", "note"} | route_keys):
            raise CaseFileError("случай содержит неподдерживаемые поля")
        ident = _ident(entry["id"])
        if ident in seen:
            raise CaseFileError("повтор идентификатора случая")
        seen.add(ident)
        if entry.get("allow_model", False) is not False:
            raise CaseFileError("модельные вызовы в этой приёмке запрещены")
        given = entry["given"]
        if subject in {"reviewer", "router"}:
            given = _text(given)
        elif subject == "tool_gate":
            if (not isinstance(given, Mapping) or set(given) != {"tool_name", "args"}
                    or not isinstance(given["tool_name"], str) or not given["tool_name"].strip()
                    or not isinstance(given["args"], Mapping)):
                raise CaseFileError("сторожу нужны tool_name и объект args")
        options = {key: entry[key] for key in route_keys if key in entry}
        topic = options.get("topic")
        attachments = options.get("attachments", [])
        if (topic is not None and (type(topic) is not int or topic < 0)
                or type(options.get("pending_question", False)) is not bool
                or not isinstance(attachments, list) or any(not isinstance(kind, str) for kind in attachments)):
            raise CaseFileError("неверный контекст маршрутизации")
        cases.append(Case(ident, given, _expect(entry["expect"], subject),
                          _text(entry.get("intent", "")), _text(entry.get("context", "")), options))
    return Group(name, subject, track, threshold, tuple(cases), origin)


def _files(root: Path, *, optional: bool = False):
    try:
        root.stat()
    except FileNotFoundError:
        if optional and not root.is_symlink():
            return
        raise CaseFileError("источник сценариев отсутствует или содержит висячую ссылку") from None
    if root.is_file():
        if root.suffix not in {".yaml", ".yml"}:
            raise CaseFileError("файл сценариев должен иметь расширение yaml или yml")
        yield root
    elif root.is_dir():
        for child in sorted(root.iterdir()):
            if child.is_symlink() and child.is_dir():
                raise CaseFileError("каталоги сценариев по символьным ссылкам не обходятся")
            if child.is_dir() or child.suffix in {".yaml", ".yml"}:
                yield from _files(child)
    else:
        raise CaseFileError("источник сценариев должен быть обычным файлом или каталогом")


def load(roots: Sequence[Path] | None = None) -> tuple[Group, ...]:
    """Default halves add claims; explicit sources describe a separate partial run."""
    search = ([(Path(path), "custom", False) for path in roots] if roots is not None else [
        (PACKAGED, "packaged", False),
        (home() / "role/tests/golden", "role", True),
        (home() / "tests/golden", "private", True),
    ])
    groups = []
    seen = set()
    try:
        for root, origin, optional in search:
            for path in _files(root, optional=optional):
                group = parse(yaml_data.loads(path.read_text(encoding="utf-8")), origin=origin)
                key = (origin, group.subject, group.track, group.name)
                if key in seen:
                    raise CaseFileError("повтор группы внутри одного слоя сценариев")
                seen.add(key)
                groups.append(group)
    except (OSError, UnicodeError, yaml_data.DataError):
        raise CaseFileError("сценарии не прочитаны однозначно; приёмка не выполнена") from None
    return tuple(groups)
