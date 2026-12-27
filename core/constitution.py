"""Constitution parser and profile-scoped packaged, role and private halves.

The packaged principles ship with the plugin; optional role/private files
belong to the current Hermes profile. Broken existing files stop review.
Only principle statements enter the prompt, not their rationale.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .profile import home

PACKAGED_CONSTITUTION = Path(__file__).resolve().parent / "templates" / "constitution.md"

_PRIVATE_FILENAME = "constitution.md"

# The installed role kit. Singular on purpose: one role at a time is what
# makes a bare ``Р1`` unambiguous.
_ROLE_DIRNAME = "role"

# The three halves, named. Callers ask "is the private half loaded" by
# name rather than by counting sources: with only two halves the count
# happened to answer correctly, and it would have started lying the moment
# a third appeared, without a line of it being touched (журнал, 154).
HALF_PACKAGED = "packaged"
HALF_ROLE = "role"
HALF_PRIVATE = "private"

# A principle opens a paragraph: identifier, dot, space, statement. The
# identifier is a Cyrillic letter and a number — П for the packaged half,
# Р for the role kit, Л for the private one.
_PRINCIPLE_RE = re.compile(r"^([ПРЛ]\d+)\.\s+(\S.*)$")

_SECTION_RE = re.compile(r"^##\s+(\S.*)$")

# Everything above the first `---` is the file explaining its own format.
_FRONT_MATTER_END = "---"


class ConstitutionError(ValueError):
    """The constitution could not be read. Fatal: reviewing without it is guessing."""


@dataclass(frozen=True)
class Principle:
    """One rule, and what it cost.

    *statement* is the opening paragraph — the rule itself, and the only
    part that goes into the reviewer's prompt. *rationale* is the
    paragraphs after it: the incident that paid for the rule. It is kept
    out of the prompt deliberately. Prompt bytes are spent on every review,
    and a reviewer that has been told the rule does not need to be told the
    story to apply it.

    The split is by blank line rather than by newline. A statement long
    enough to wrap is still one statement, and a parser that cut it at the
    line break would put half a rule in the prompt and file the other half
    under history — measured on П2, whose second line carries the part that
    names what must not be deleted.
    """

    ident: str
    statement: str
    rationale: str = ""
    section: str = ""
    source: str = ""

    @property
    def is_private(self) -> bool:
        return self.ident.startswith("Л")

    @property
    def is_role(self) -> bool:
        return self.ident.startswith("Р")


@dataclass(frozen=True)
class Constitution:
    principles: tuple[Principle, ...]
    # Which files were actually read, in load order. Reported so an operator
    # can tell a missing private half from an empty one — the same
    # distinction the route register keeps, and for the same reason.
    sources: tuple[str, ...] = ()
    # Which halves those files were, by name. Kept beside `sources` rather
    # than derived from its length: the length answered correctly while
    # there were two halves and would have answered wrongly from the moment
    # there were three (журнал, 154).
    halves: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.principles:
            raise ConstitutionError(
                "конституция пуста — у рецензора нет критериев проверки"
            )

    @property
    def has_private_half(self) -> bool:
        return HALF_PRIVATE in self.halves

    @property
    def has_role_half(self) -> bool:
        return HALF_ROLE in self.halves

    def get(self, ident: str) -> Principle | None:
        wanted = ident.strip()
        for principle in self.principles:
            if principle.ident == wanted:
                return principle
        return None

    def for_prompt(self) -> str:
        """The text the reviewer is given: identifier and statement, nothing else."""
        return "\n".join(f"{p.ident}. {p.statement}" for p in self.principles)


def private_constitution_path() -> Path:
    """Where the owner's own principles live.

    Resolved the same way as the private route register and the private
    golden set, rather than by a third competing convention.
    """
    return home() / _PRIVATE_FILENAME


def role_constitution_path() -> Path:
    """Where the installed role kit keeps its own principles."""
    return home() / _ROLE_DIRNAME / _PRIVATE_FILENAME


def parse(text: str, source: str) -> tuple[Principle, ...]:
    """Read principles out of one half. Any malformation raises."""
    lines = text.split("\n")

    start = 0
    for index, line in enumerate(lines):
        if line.strip() == _FRONT_MATTER_END:
            start = index + 1
            break

    principles: list[Principle] = []
    section = ""
    current_ident = ""
    # Paragraphs of the principle being read: the first is the statement,
    # the rest are its rationale.
    paragraphs: list[list[str]] = []

    def flush() -> None:
        nonlocal current_ident, paragraphs
        if not current_ident:
            paragraphs = []
            return
        blocks = [" ".join(block).strip() for block in paragraphs if block]
        principles.append(
            Principle(
                ident=current_ident,
                statement=blocks[0] if blocks else "",
                rationale="\n\n".join(blocks[1:]).strip(),
                section=section,
                source=source,
            )
        )
        current_ident = ""
        paragraphs = []

    for line in lines[start:]:
        stripped = line.strip()

        section_match = _SECTION_RE.match(stripped)
        if section_match:
            flush()
            section = section_match.group(1).strip()
            continue

        principle_match = _PRINCIPLE_RE.match(stripped)
        if principle_match:
            flush()
            current_ident = principle_match.group(1)
            paragraphs = [[principle_match.group(2)]]
            continue

        if re.match(r"^[ПРЛ]\d+\b", stripped):
            raise ConstitutionError(f"{source}: неверный формат идентификатора принципа")

        if not stripped:
            # A blank line ends the paragraph, not the principle. Opening a
            # new block only when something follows keeps a trailing blank
            # line from inventing an empty paragraph.
            if current_ident and paragraphs and paragraphs[-1]:
                paragraphs.append([])
            continue

        if current_ident:
            paragraphs[-1].append(stripped)
            continue

        # Prose outside any principle and outside the front matter. Left
        # alone on purpose: the document is read by people too, and a
        # sentence introducing a section is not a defect.

    flush()

    if not principles:
        raise ConstitutionError(
            f"{source}: принципы не найдены. Первая строка принципа начинается "
            "с идентификатора и точки, например "
            "'П1. Необратимое действие требует явного согласия.'"
        )

    seen: dict[str, int] = {}
    for principle in principles:
        if principle.ident in seen:
            raise ConstitutionError(
                f"{source}: повтор идентификатора {principle.ident!r}"
            )
        seen[principle.ident] = 1
        if not principle.statement:
            raise ConstitutionError(
                f"{source}: у принципа {principle.ident!r} нет утверждения"
            )

    return tuple(principles)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ConstitutionError(f"{path}: файл не прочитан ({type(exc).__name__})") from exc


_cache: dict[tuple[Any, ...], Constitution] = {}


def _signature(paths: tuple[Path, ...]) -> tuple[Any, ...]:
    marks: list[Any] = []
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            marks.append((str(path), None))
        else:
            marks.append((str(path), stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino, stat.st_size))
    return tuple(marks)


def clear_cache() -> None:
    """Drop the parsed constitution. For tests that write halves on the fly."""
    _cache.clear()


def _optional_present(path: Path) -> bool:
    """Missing is optional; unreadable, dangling or non-file is broken."""
    try:
        path.stat()
    except FileNotFoundError:
        if not path.is_symlink():
            return False
        raise ConstitutionError(f"{path}: ссылка на отсутствующий файл")
    except OSError as exc:
        raise ConstitutionError(f"{path}: файл недоступен ({type(exc).__name__})") from exc
    if not path.is_file():
        raise ConstitutionError(f"{path}: вместо файла указан другой объект")
    return True


def load(
    packaged: Path | None = None,
    private: Path | None = None,
    role: Path | None = None,
) -> Constitution:
    """Load the halves in force order: packaged, then role, then private.

    A missing role or private half is not an error: a fresh install reviews
    against the fork's own principles and says so. A half that exists and
    cannot be parsed *is* an error — someone wrote rules and they are not
    being applied, which is the one outcome worse than not having written
    them.

    The order is the order of decision 348. It does not decide precedence,
    because concatenated principles do not override one another; it decides
    what the reviewer reads first, and that the owner has the last word in
    the text it reads.

    Cached on file mtime, mirroring ``router.registry.load()``: reviewing a
    decision does not re-read and re-parse three files every time, an edit to
    any half is picked up without a restart, and a caller on a hot path (the
    reviewer gate checks every file edit against the identity guard's watched
    set, which reads this) does not pay parse cost per call.
    """
    packaged_path = packaged or PACKAGED_CONSTITUTION
    role_path = role if role is not None else role_constitution_path()
    private_path = private if private is not None else private_constitution_path()

    paths = [packaged_path]
    if _optional_present(role_path):
        paths.append(role_path)
    if _optional_present(private_path):
        paths.append(private_path)

    key = _signature(tuple(paths))
    cached = _cache.get(key)
    if cached is not None:
        return cached

    principles: list[Principle] = list(parse(_read(packaged_path), str(packaged_path)))
    if any(not p.ident.startswith("П") for p in principles):
        raise ConstitutionError(f"{packaged_path}: публичные принципы должны начинаться с П")
    sources = [str(packaged_path)]
    halves = [HALF_PACKAGED]

    for path, half, letter in (
        (role_path, HALF_ROLE, "Р"),
        (private_path, HALF_PRIVATE, "Л"),
    ):
        if path not in paths:
            continue
        added = parse(_read(path), str(path))
        seen = {p.ident: p for p in principles}
        for principle in added:
            clash = seen.get(principle.ident)
            if clash is not None:
                raise ConstitutionError(
                    f"{path}: идентификатор {principle.ident!r} совпадает с "
                    f"{clash.source}; в этой половине нужен префикс {letter}"
                )
            if not principle.ident.startswith(letter):
                raise ConstitutionError(f"{path}: в этой половине нужен префикс {letter}")
        principles.extend(added)
        sources.append(str(path))
        halves.append(half)

    constitution = Constitution(
        principles=tuple(principles),
        sources=tuple(sources),
        halves=tuple(halves),
    )
    # One version at a time: the key changes with every edit, and a process
    # that lives for weeks would otherwise keep every version it ever read.
    _cache.clear()
    _cache[key] = constitution
    return constitution
