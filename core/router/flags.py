"""Three things that travel with a route and are not the route.

None of these choose a model. Each of them decides whether work starts at
all, and each has already gone wrong once in a way that cost something:

* **await_instruction** — the message says to wait. "Прежде чем получить
  задание, подтверди, что файлы у тебя" contains a perfectly routable task
  and an explicit instruction not to start it yet. Reading the first half
  and acting is not partial obedience, it is disobedience with a plausible
  excuse;
* **review** — the work touches something irreversible. The diff-size rule
  ("more than 3 files or 150 lines") cannot see the word "в проде", and
  that word is what makes an edit irreversible;
* **confirm** — the action itself needs a yes before it happens. Sending
  mail is the standing example and it is not negotiable by learning.

All three are read off the message alone. They are additions to a route,
never replacements for one: a message can wait *and* be mail.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_AWAIT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("«прежде чем … задание»", r"прежде\s+чем\b.{0,60}задани"),
    ("подтвердить получение файлов", r"подтверди\w*,?\s+(?:что\s+)?(?:файл|получ|материал)"),
    ("«жди описания/задания»", r"\bжди\s+(?:описани|задани|инструкц|указани|дальнейш)|\bдождись\b"),
    ("«пока просто прими»", r"\bпока\s+(?:просто\s+)?(?:прими|получи|сохрани|ничего)"),
    ("«не начинай»", r"\bне\s+начина|\bничего\s+не\s+делай\b"),
)

_REVIEW_PATTERNS: tuple[tuple[str, str], ...] = (
    ("прод", r"\bпрод[еуа]?\b|\bпродакш|\bproduction\b"),
    ("деплой", r"\bдеплой|\bзадеплой|\bвыкат[аи]?\b|\bрелиз\b"),
    ("push", r"\bpush\b|\bзапуш|\bотправь\s+в\s+репозитор"),
    ("main", r"\bмерж\w*\s+(?:в\s+)?main\b|\bmerge\b.{0,12}\bmain\b|\bв\s+main\b"),
    ("force", r"--force\b|\bforce[- ]push\b|\bфорс[- ]?пуш"),
    ("удаление", r"\bудали\w*\b|\bснеси\b|\brm\s+-rf|\bdrop\s+table\b|\btruncate\b|\bдропни\b"),
    ("systemd/сервисы", r"\bsystemctl\b|\bsystemd\b|\bперезапусти\s+(?:сервис|демон|юнит)"),
    ("миграции/схема БД", r"\bмиграци|\balter\s+table\b|\bсхем[уы]\s+(?:бд|базы)"),
    ("публикация", r"\bопубликуй\b|\bпубликац|\bвыложи\b|\bв\s+паблик\b"),
    ("ssh/сервер", r"\bssh\b|\bна\s+сервер[еу]?\b"),
)

_AWAIT = tuple((name, re.compile(p, re.UNICODE | re.S)) for name, p in _AWAIT_PATTERNS)
_REVIEW = tuple((name, re.compile(p, re.UNICODE | re.S)) for name, p in _REVIEW_PATTERNS)


@dataclass(frozen=True)
class Flags:
    await_instruction: bool = False
    review: bool = False
    confirm: bool = False
    fired: tuple[str, ...] = ()


def detect(text: str, *, domain: str | None, domain_review: str = "on_trigger") -> Flags:
    """Read the three flags off *text* (already normalised).

    *domain_review* is the register's policy for the domain — ``always``
    makes the reviewer unconditional regardless of what the words say.
    """
    fired: list[str] = []

    waiting = False
    for name, pattern in _AWAIT:
        if pattern.search(text):
            waiting = True
            fired.append(f"ждать: {name}")
            break

    review = domain_review == "always"
    if review:
        fired.append("рецензия: стандарт домена — всегда")
    if domain_review != "never":
        for name, pattern in _REVIEW:
            if pattern.search(text):
                review = True
                fired.append(f"рецензия: {name}")
                break

    # Outgoing mail is confirmed every time. This is one of the things that
    # learning never switches off, so it is decided by the domain and not
    # by how many times it was approved before.
    confirm = domain == "email.write"
    if confirm:
        fired.append("подтверждение: отправка письма")

    return Flags(
        await_instruction=waiting,
        review=review,
        confirm=confirm,
        fired=tuple(fired),
    )
