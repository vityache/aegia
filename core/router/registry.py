"""Read-only route data: packaged defaults, role refinements, owner overrides.

Routes are proposals, not evidence that an executor, subscription or model
is available. Standard model/backend pairs are replaced as one unit.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .. import yaml_data
from ..profile import home

PACKAGED_ROUTES = Path(__file__).resolve().parent.parent / "templates/routes.yaml"
HALF_PACKAGED, HALF_ROLE, HALF_PRIVATE = "packaged", "role", "private"
SUBSTANCES = ("text", "attachment", "sources", "self")
EXECUTORS = frozenset({"aider", "claude_code", "codex", "internal", "aux"})
BACKENDS = frozenset({"local", "direct", "openrouter", "subscription"})


class RegistryError(ValueError):
    """Broken existing route data stops classification; no source text is echoed."""


@dataclass(frozen=True)
class Project:
    name: str
    path: str = ""
    topic: int | None = None
    domain: str = "coding.project"
    aliases: tuple[str, ...] = ()
    one_off: bool = False
    ignored: bool = False

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name,) + self.aliases


@dataclass(frozen=True)
class Artifact:
    format: str = ""
    directory: str = ""
    asked: bool = False


@dataclass(frozen=True)
class DomainSignal:
    name: str
    pattern: re.Pattern[str]
    weight: int = 8


@dataclass(frozen=True)
class SessionRoute:
    toolsets: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    model: str | None = None
    complex_model: str | None = None
    min_remaining_usd: Decimal | None = None


@dataclass(frozen=True)
class Domain:
    name: str
    label: str = ""
    description: str = ""
    executor: str | None = None
    model: str | None = None
    backend: str | None = None
    review: str = "on_trigger"
    substance: str = "text"
    routeless: bool = False
    artifact: Artifact = field(default_factory=Artifact)
    signals: tuple[DomainSignal, ...] = ()
    escalation: Mapping[str, Any] = field(default_factory=dict)
    session: SessionRoute = field(default_factory=SessionRoute)


@dataclass(frozen=True)
class Registry:
    domains: Mapping[str, Domain]
    projects: tuple[Project, ...]
    default_domain: str
    sources: tuple[str, ...] = ()
    halves: tuple[str, ...] = ()

    def domain(self, name: str) -> Domain | None:
        return self.domains.get(name)

    @property
    def has_private_half(self) -> bool:
        return HALF_PRIVATE in self.halves

    @property
    def has_role_half(self) -> bool:
        return HALF_ROLE in self.halves


def private_routes_path() -> Path:
    return home() / "routes.yaml"


def role_routes_path() -> Path:
    return home() / "role/routes.yaml"


def _object(value, keys: set[str]) -> Mapping:
    if not isinstance(value, Mapping) or set(value) - keys:
        raise RegistryError("неверный объект или неподдерживаемые поля реестра")
    return value


def _text(value, *, empty=True) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise RegistryError("ожидается строка реестра")
    return value.strip()


def _bool(value) -> bool:
    if type(value) is not bool:
        raise RegistryError("логическое поле реестра должно быть true или false")
    return value


def _choice(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise RegistryError("неподдерживаемое значение поля реестра")
    return value


def _strings(value) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise RegistryError("ожидается список строк реестра")
    return tuple(_text(item, empty=False) for item in value)


def _signals(raw) -> tuple[DomainSignal, ...]:
    if not isinstance(raw, list):
        raise RegistryError("признаки домена должны быть списком")
    result = []
    for entry in raw:
        entry = _object(entry, {"words", "pattern", "weight", "name"})
        if ("words" in entry) == ("pattern" in entry):
            raise RegistryError("признаку нужны либо words, либо pattern")
        if "words" in entry:
            words = _strings(entry["words"])
            if not words or any(len(word) < 3 for word in words):
                raise RegistryError("признаки-слова должны быть не короче трёх символов")
            expression = "|".join(re.escape(word) for word in words)
        else:
            expression = _text(entry["pattern"], empty=False)
        try:
            pattern = re.compile(expression, re.IGNORECASE | re.UNICODE)
        except re.error:
            raise RegistryError("неверное регулярное выражение признака") from None
        weight = entry.get("weight", 8)
        if type(weight) is not int or weight <= 0:
            raise RegistryError("вес признака должен быть положительным целым")
        result.append(DomainSignal(_text(entry.get("name", "признак реестра")), pattern, weight))
    return tuple(result)


def _session(raw) -> SessionRoute:
    raw = _object(raw, {"toolsets", "skills", "model", "complex_model", "min_remaining_usd"})
    amount = None
    if "min_remaining_usd" in raw:
        try:
            amount = Decimal(_text(raw["min_remaining_usd"], empty=False))
            if not amount.is_finite() or amount <= 0:
                raise InvalidOperation
        except InvalidOperation:
            raise RegistryError("неверный минимальный остаток для модели сессии") from None
    return SessionRoute(
        _strings(raw.get("toolsets", [])), _strings(raw.get("skills", [])),
        _text(raw["model"], empty=False) if "model" in raw else None,
        _text(raw["complex_model"], empty=False) if "complex_model" in raw else None, amount,
    )


def _domain(name, raw) -> Domain:
    name = _text(name, empty=False)
    raw = _object(raw, {"label", "description", "standard", "review", "substance",
                        "routeless", "artifact", "signals", "escalation", "session"})
    standard = _object(raw.get("standard", {}), {"executor", "model", "backend"})
    if "standard" in raw and "executor" not in standard:
        raise RegistryError("standard заменяется целиком и должен назвать исполнителя")
    executor = _choice(standard["executor"], EXECUTORS) if "executor" in standard else None
    model = _text(standard["model"], empty=False) if "model" in standard else None
    backend = _choice(standard["backend"], BACKENDS) if "backend" in standard else None
    if backend and model is None and executor != "codex":
        raise RegistryError("backend без модели допустим только для конфигурации Codex")
    artifact = _object(raw.get("artifact", {}), {"format", "dir", "asked"})
    suffix = _text(artifact.get("format", "")).lstrip(".")
    if suffix and not re.fullmatch(r"[a-zA-Z0-9]+", suffix):
        raise RegistryError("формат артефакта должен быть расширением файла")
    escalation = _object(raw.get("escalation", {}), {"when", "to", "ask"})
    escalation_data = {}
    if "when" in escalation:
        escalation_data["when"] = _strings(escalation["when"])
    if "to" in escalation:
        escalation_data["to"] = _text(escalation["to"], empty=False)
    if "ask" in escalation:
        escalation_data["ask"] = _bool(escalation["ask"])
    return Domain(name, _text(raw.get("label", "")), _text(raw.get("description", "")),
                  executor, model, backend,
                  _choice(raw.get("review", "on_trigger"), {"never", "on_trigger", "always"}),
                  _choice(raw.get("substance", "text"), SUBSTANCES),
                  _bool(raw.get("routeless", False)),
                  Artifact(suffix, _text(artifact.get("dir", "")), _bool(artifact.get("asked", False))),
                  _signals(raw.get("signals", [])), MappingProxyType(escalation_data),
                  _session(raw.get("session", {})))


def _project(raw) -> Project:
    raw = _object(raw, {"name", "path", "topic", "domain", "aliases", "one_off", "ignored"})
    topic = raw.get("topic")
    if topic is not None and (type(topic) is not int or topic < 0):
        raise RegistryError("топик проекта должен быть неотрицательным целым или null")
    return Project(_text(raw.get("name"), empty=False), _text(raw.get("path", "")), topic,
                   _text(raw.get("domain", "coding.project"), empty=False),
                   _strings(raw.get("aliases", [])), _bool(raw.get("one_off", False)),
                   _bool(raw.get("ignored", False)))


def _read(path: Path) -> Mapping:
    try:
        data = yaml_data.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml_data.DataError):
        raise RegistryError("файл реестра не прочитан однозначно") from None
    if isinstance(data, Mapping) and "routes" in data:
        if set(data) != {"routes"}:
            raise RegistryError("рядом с routes не должно быть других разделов")
        data = data["routes"]
    data = _object(data, {"version", "default_domain", "domains", "projects"})
    if "version" in data and (type(data["version"]) is not int or data["version"] != 1):
        raise RegistryError("версия реестра не поддерживается")
    if "default_domain" in data:
        _text(data["default_domain"], empty=False)
    if "domains" in data:
        if not isinstance(data["domains"], Mapping):
            raise RegistryError("domains должен быть объектом")
        for name, body in data["domains"].items():
            _domain(name, body)
    if "projects" in data:
        if not isinstance(data["projects"], list):
            raise RegistryError("projects должен быть списком")
        for project in data["projects"]:
            _project(project)
    return data


def _merge(base: dict, overlay: Mapping) -> dict:
    result = base | dict(overlay)
    if "domains" in overlay:
        domains = dict(base.get("domains", {}))
        for name, body in overlay["domains"].items():
            previous = domains.get(name, {})
            combined = dict(previous) | dict(body)
            if "artifact" in body:
                combined["artifact"] = dict(previous.get("artifact", {})) | dict(body["artifact"])
            if "session" in body:
                combined["session"] = dict(previous.get("session", {})) | dict(body["session"])
            domains[name] = combined
        result["domains"] = domains
    return result


def _present(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        if not path.is_symlink():
            return False
        raise RegistryError("реестр содержит ссылку на отсутствующий файл") from None
    except OSError:
        raise RegistryError("реестр недоступен") from None
    if not path.is_file():
        raise RegistryError("вместо файла реестра указан другой объект")
    return True


def load(*, packaged: Path | None = None, role: bool = True, private: bool = True) -> Registry:
    """Read every time, honoring profile context and edits without a stale cache."""
    files = [(packaged if packaged is not None else PACKAGED_ROUTES, HALF_PACKAGED)]
    for enabled, path, half in ((role, role_routes_path(), HALF_ROLE),
                                (private, private_routes_path(), HALF_PRIVATE)):
        if enabled and _present(path):
            files.append((path, half))
    merged = {}
    for path, _half in files:
        merged = _merge(merged, _read(path))
    domains = {name: _domain(name, body) for name, body in merged.get("domains", {}).items()}
    default = merged.get("default_domain", "text")
    if not domains or default not in domains or any(domain.executor is None for domain in domains.values()):
        raise RegistryError("реестр должен задавать исполнителей доменов и существующий default_domain")
    projects = tuple(_project(raw) for raw in merged.get("projects", []))
    if any(project.domain not in domains for project in projects):
        raise RegistryError("проект ссылается на отсутствующий домен")
    names = [name.casefold() for project in projects for name in project.names]
    topics = [project.topic for project in projects if project.topic is not None and not project.ignored]
    if len(set(names)) != len(names) or len(set(topics)) != len(topics):
        raise RegistryError("имена проектов и активные топики должны быть однозначными")
    return Registry(MappingProxyType(domains), projects, default,
                    tuple(str(path) for path, _half in files), tuple(half for _path, half in files))
