"""Load opt-in executor capabilities and their allowed canonical projects."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

from .codex_desktop import Desktop
from .codex_cli import CLI
from .executor_contract import Adapter, Unavailable

KEY = re.compile(r"[a-z][a-z0-9-]{0,31}")
LABEL = re.compile(r"[\w .-]{1,48}")
MUTATIONS = frozenset({"new", "start", "steer", "stop"})
OPERATIONS = MUTATIONS | {"list", "status"}


@dataclass(frozen=True)
class Entry:
    key: str
    adapter: Adapter
    projects: dict[str, Path]
    write_enabled: bool
    fingerprint: str

    @property
    def operations(self):
        return self.adapter.capabilities & (OPERATIONS if self.write_enabled else OPERATIONS - MUTATIONS)

    def cwd(self, workplace):
        project, separator, folder = workplace.partition("/")
        root = self.projects.get(project)
        if root is None or not separator:
            return root
        if not getattr(self.adapter, "project_tasks", False) or not folder:
            return None
        relative = Path(folder)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != folder:
            return None
        try:
            directory = root / relative
            return directory if directory.resolve(strict=True) == directory and directory.is_dir() else None
        except (OSError, ValueError):
            return None

    def target(self, workplace):
        cwd = self.cwd(workplace)
        if cwd is None:
            return None
        return sha256(f"{self.fingerprint}\0{cwd}".encode()).hexdigest()


class Registry:
    def __init__(self, factories=None):
        self.factories = {"codex-desktop": Desktop.from_config, "codex-cli": CLI.from_config} if factories is None else factories

    @staticmethod
    def configured(settings):
        if "executors" in settings:
            nodes = settings["executors"]
            return nodes if isinstance(nodes, dict) else {}
        return {"codex-desktop": settings.get("codex")}

    def entries(self, settings):
        result = {}
        for key, node in self.configured(settings).items():
            if (not isinstance(key, str) or not KEY.fullmatch(key) or not isinstance(node, dict)
                    or node.get("enabled") is not True):
                continue
            factory = self.factories.get(node.get("adapter", key)) if isinstance(node.get("adapter", key), str) else None
            if factory is None:
                continue
            try:
                raw = node["projects"]
                if not isinstance(raw, dict) or not 1 <= len(raw) <= 8:
                    continue
                projects = {}
                for label, value in raw.items():
                    if not (isinstance(label, str) and LABEL.fullmatch(label) and isinstance(value, str)):
                        raise ValueError
                    path = Path(value)
                    if not path.is_absolute():
                        raise ValueError
                    projects[label] = path.resolve(strict=True)
                    if not projects[label].is_dir():
                        raise ValueError
                if len(set(projects.values())) != len(projects):
                    continue
                adapter = factory(node)
                fingerprint = sha256(json.dumps(node, sort_keys=True).encode()).hexdigest()
                result[key] = Entry(key, adapter, projects, node.get("write_enabled") is True, fingerprint)
            except (OSError, KeyError, TypeError, ValueError, Unavailable):
                continue
        return result
