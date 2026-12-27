"""Operations and data exchanged between the owner bridge and executor adapters."""

from dataclasses import dataclass
from pathlib import Path
import re
from typing import AsyncContextManager, Protocol

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


class Unavailable(RuntimeError):
    pass


class Refused(RuntimeError):
    pass


def checked_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Unavailable
    return value


@dataclass(frozen=True)
class Turn:
    id: str
    state: str
    result: str = ""
    files: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Dialog:
    id: str
    project: Path
    name: str
    state: str = "unknown"
    turns: tuple[Turn, ...] = ()


class Connection(Protocol):
    async def list(self, project: Path) -> list[Dialog]: ...
    async def read(self, project: Path, dialog: str) -> Dialog: ...
    async def allowance(self) -> tuple[bool, str]: ...
    async def prepare_start(self, project: Path, dialog: str) -> None: ...
    async def create(self, project: Path) -> Dialog: ...
    async def start(self, dialog: str, text: str, request_id: str) -> str: ...
    async def steer(self, dialog: str, turn: str, text: str, request_id: str) -> None: ...
    async def stop(self, dialog: str, turn: str) -> None: ...


class Adapter(Protocol):
    label: str
    capabilities: frozenset[str]

    def open(self) -> AsyncContextManager[Connection]: ...
