"""Named routes: the user already said which tool or which model.

"Через aider на deepseek", "сделай через клода", "напиши текст опусом". The
acceptance bar for these is 100%, and it should be: the instruction is
unambiguous and obeying it costs the router nothing. Guessing here is not a
near miss, it is ignoring what was said.

Two things are read separately, because they are separate:

* an **executor** named outright. Claude Code and Codex also fix the
  domain — asking for either is asking for a coding session, which is what
  ``coding.claude_code`` and ``coding.codex`` are;
* a **model** named outright, which does not fix the domain at all.
  "напиши текст опусом" is text work on an expensive model; "сделай
  фэйблом" is text work too, and only reaches Claude Code because that is
  the sole way this machine can run Fable.

An explicitly named model is obeyed without argument, including when it is
the expensive one — that was decided, and a router that re-litigates it is
just a slower way to do as it was told.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

EXECUTOR_AIDER = "aider"
EXECUTOR_CLAUDE_CODE = "claude_code"
EXECUTOR_CODEX = "codex"
EXECUTOR_INTERNAL = "internal"
EXECUTOR_AUX = "aux"

CLAUDE_CODE_DOMAIN = "coding.claude_code"
CODEX_DOMAIN = "coding.codex"

# Executors that are a whole coding session: naming one fixes the domain.
_EXECUTOR_DOMAINS = {
    EXECUTOR_CLAUDE_CODE: CLAUDE_CODE_DOMAIN,
    EXECUTOR_CODEX: CODEX_DOMAIN,
}

# Inherited subscription policy, not live discovery of model availability.
# Naming one of these models also proposes the subscription executor.
SUBSCRIPTION_ONLY = frozenset({"fable"})

# A model counts as named when the sentence **asks for it**, not when it
# mentions it. The bar was already set for the artifact format (decision 266):
# «конвертируй aviation.pptx» names a source, not a target format. The same
# bar was missing here, and it cost money in the obvious direction — measured
# on a live turn, «почему opus такой дорогой» routed the work to Opus, and
# «что там с qwen» routed it to qwen while the operator was asking *about*
# the model, not asking to use it.
#
# Two forms count, both narrow and both deterministic:
#   * a means frame — «через opus», «используй gemini», «с помощью дипсика»;
#   * the Russian instrumental — «опусом», «квеном», «локальной моделью»,
#     which in this language *is* the request.
#
# Ambiguous prepositions are deliberately left out. «на квене» is both "using
# qwen" and "on qwen", and the router's rule is that it abstains rather than
# sends work to the wrong place — the same reason the rules layer answers
# "не знаю" on nine phrases out of twenty-four instead of guessing.
_MEANS = (
    r"(?:через|c\s+помощью|с\s+помощью|используя|используй|возьми|"
    r"запусти\s+в|вызови|позови|поручи|спроси\s+у|обратись\s+к)\s+"
)

# (name, bare form for the means frame, instrumental form that stands alone)
_MODEL_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("opus", r"opus\b|опус\w*", r"\bопусом\b"),
    ("sonnet", r"sonnet\b|соннет\w*|сонет\w*", r"\bсоннетом\b|\bсонетом\b"),
    ("fable", r"fable\b|фэйбл\w*|фейбл\w*|фабл\w*", r"\bфэйблом\b|\bфейблом\b|\bфаблом\b"),
    ("gemini", r"gemini\b|джемини\w*|гемини\w*", r"(?!)"),
    ("deepseek-pro", r"deepseek[ -]pro\b|дипсик\w*\s+про\b", r"\bдипсиком\s+про\b"),
    ("deepseek", r"deepseek\b|дипсик\w*", r"\bдипсиком\b"),
    ("qwen", r"qwen\b|квен\w*|локальн\w+\s+модел\w*", r"\bквеном\b|\bлокальной\s+моделью\b"),
)

_EXECUTOR_PATTERNS: tuple[tuple[str, str], ...] = (
    (
        EXECUTOR_CLAUDE_CODE,
        rf"{_MEANS}(?:claude\s*code\b|клод\w*(?:\s*код\w*)?|консол\w*)|"
        r"\bв\s+(?:claude\s*code\b|клод\w*\s*код\w*|консоли\b)",
    ),
    # Mentions and comparisons do not ask to start an executor.
    (EXECUTOR_CODEX, rf"{_MEANS}(?:codex\b|кодекс\w*)"),
    (EXECUTOR_AIDER, rf"{_MEANS}(?:aider\b|айдер\w*)"),
)

_MODELS = tuple(
    (
        name,
        re.compile(rf"(?:{_MEANS}(?:{bare}))|(?:{instrumental})", re.UNICODE),
    )
    for name, bare, instrumental in _MODEL_PATTERNS
)
_EXECUTORS = tuple((name, re.compile(pattern, re.UNICODE)) for name, pattern in _EXECUTOR_PATTERNS)


@dataclass(frozen=True)
class Explicit:
    """What the message named outright."""

    executor: str | None = None
    model: str | None = None
    domain: str | None = None
    fired: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.executor or self.model)


def _requested(pattern, text):
    return any(not re.search(r"\b(?:не|без)(?:\s+\w+){0,2}\s*$", text[:match.start()])
               for match in pattern.finditer(text))


def detect(text: str, *, aliases: tuple[str, ...] = ()) -> Explicit:
    """Read the named executor and model out of *text* (already normalised)."""
    fired: list[str] = []

    executor: str | None = None
    domain: str | None = None
    for name, pattern in _EXECUTORS:
        if _requested(pattern, text):
            executor = name
            fired.append(f"назван исполнитель «{name}»")
            domain = _EXECUTOR_DOMAINS.get(name)
            break

    model: str | None = None
    # Prefer complete configured aliases over a shorter family name.
    for name in sorted(aliases, key=len, reverse=True):
        if len(name) < 3:
            continue
        pattern = re.compile(rf"{_MEANS}{re.escape(name)}(?![\w-])", re.UNICODE)
        if _requested(pattern, text):
            model = name
            fired.append(f"названа модель «{name}»")
            break
    if model is None:
        for name, pattern in _MODELS:
            if _requested(pattern, text):
                model = name
                fired.append(f"названа модель «{name}»")
                break

    # Fable is reachable only through the subscription, so naming it names
    # the executor too. Stated here rather than left to the domain standard:
    # the alternative is a route that promises Fable and runs something else.
    if model in SUBSCRIPTION_ONLY and executor is None:
        executor = EXECUTOR_CLAUDE_CODE
        fired.append("Fable доступен только через Claude Code")

    return Explicit(executor=executor, model=model, domain=domain, fired=tuple(fired))
