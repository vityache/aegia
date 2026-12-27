"""Layer Ф: what never reaches the pipeline at all.

Most of what arrives in a chat is not a task. "ок", "продолжай", an answer
to a question the agent itself asked, and — the one that actually matters —
"стой". Paying a classifier to read "ок" is the cheapest possible waste, and
a stop word that waits on a model round-trip has already failed to stop
anything.

The agreed rule is negative: under 100 characters and no path, URL,
attachment, project name or trigger word, with "when in doubt, classify".
Implemented literally as a negative test it swallows real work — "Опиши
состояние системы" is 23 characters and names nothing. So the test here is
positive: the message must look like one of three known conversational
shapes. Everything else is classified, which is what "when in doubt" asks
for.

The three shapes are not equal, and the difference is deliberate:

* a **stop word** bypasses unconditionally. It is an interrupt; weighing it
  against anything is how a stop arrives late;
* an **acknowledgement** must be the whole message. "Проверил" is a reply,
  "Проверил почту, там письмо" is a task;
* an **answer** to the agent's question bypasses only while it stays short,
  names nothing addressable, and carries no strong task signal. "Да,
  прокрути" is an answer; "Да, сделай презентацию на 5 слайдов" is a task
  wearing "да" as a hat.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Length ceiling from the agreed formula. It only guards the "answer" shape:
# acknowledgements are matched whole, and a stop word is a stop word at any
# length.
MAX_ANSWER_LENGTH = 100

# A task signal at or above this score cancels the "answer" shape. Set so
# that a passing verb ("прокрути") does not cancel it but a named artefact
# ("презентацию из 3 слайдов") does.
ANSWER_SIGNAL_CEILING = 5

# Words a message can be built entirely out of and still say nothing to do:
# "спасибо, всё верно", "да, готово", "ок, понял". A fixed list of whole
# phrases catches only the ones somebody thought to write down; a vocabulary
# checked word by word catches the combinations, which is what people type.
# Stored ё-folded, because that is the form ``normalise`` produces.
ACK_WORDS = frozenset(
    {
        "ага", "верно", "все", "готово", "да", "давай", "давайте",
        "действительно", "договорились", "здорово", "здравствуй",
        "здравствуйте", "именно", "класс", "ладно", "нет", "норм",
        "нормально", "ок", "окей", "ok", "отлично", "пока", "пойдет",
        "понял", "поняла", "понятно", "привет", "принял", "проверено",
        "проверил", "проверила", "продолжаем", "продолжай", "работает",
        "спасибо", "спс", "супер", "так", "тест", "тоже", "точно", "угу",
        "уже", "хорошо", "это", "ясно",
    }
)

# Greetings whose parts are not acknowledgement words on their own, so the
# vocabulary check cannot reach them.
FIXED_REPLIES = frozenset({"добрый день", "доброе утро", "добрый вечер", "не надо"})

# Above this many words the message is saying something, whatever its
# vocabulary. Set low on purpose: "when in doubt, classify".
MAX_ACK_WORDS = 4

# Openers that mark a reply to something the agent asked.
ANSWER_OPENERS = frozenset(
    {
        "да",
        "нет",
        "ага",
        "угу",
        "верно",
        "именно",
        "точно",
        "ок",
        "окей",
        "хорошо",
        "конечно",
        "давай",
        "давайте",
        "понял",
        "ясно",
    }
)

# Interrupts. Executed immediately, never weighed against anything.
STOP_WORDS = frozenset(
    {
        "стой",
        "стоп",
        "стойте",
        "отмена",
        "отменяй",
        "отставить",
        "хватит",
        "прекрати",
        "прекращай",
        "погоди",
        "подожди",
    }
)

BYPASS_STOP = "stop"
BYPASS_ACK = "ack"
BYPASS_ANSWER = "answer"

# Anything addressable in the message means it is about work, whatever it
# opens with. Mirrors the "no path / URL / attachment" half of the formula.
_ADDRESSABLE = re.compile(
    r"https?://|www\.|"                     # URL
    r"(?:^|\s)(?:~|/)[\w.-]+/|"             # path
    r"\.(?:py|js|ts|go|rs|sh|ya?ml|json|md|pptx?|docx?|pdf|zip|png|jpe?g|csv|sql)\b"
)

_WORD = re.compile(r"[^\w\s-]+", re.UNICODE)


def normalise(text: str) -> str:
    """Case, ё and stray punctuation folded away; word order kept."""
    lowered = text.strip().casefold().replace("ё", "е")
    return re.sub(r"\s+", " ", lowered)


def _bare(text: str) -> str:
    """The message with punctuation dropped, for whole-message matching."""
    return _WORD.sub(" ", normalise(text)).strip()


def _first_word(text: str) -> str:
    bare = _bare(text)
    return bare.split(" ", 1)[0] if bare else ""


@dataclass(frozen=True)
class Bypass:
    """Why a message went past the pipeline. Empty ``kind`` means it did not."""

    kind: str = ""
    reason: str = ""

    def __bool__(self) -> bool:
        return bool(self.kind)


def detect(
    text: str,
    *,
    task_score: int = 0,
    addressable: bool | None = None,
    has_attachment: bool = False,
) -> Bypass:
    """Decide whether *text* skips the pipeline.

    *task_score* is the strongest domain score the rules found. It is passed
    in rather than computed here so that this layer stays free of the
    scoring table, and so the caller decides how much evidence is enough.

    *has_attachment* says a file came with the message. A photo sent without
    a caption is not an empty message — it is a message whose content is the
    photo, and treating it as an acknowledgement sends it past the router
    entirely. This mattered only once the router stopped reading the vision
    model's description as if the operator had typed it (журнал, 165): until
    then the text was never empty, because we had filled it ourselves.
    """
    stripped = text.strip()
    if not stripped:
        if has_attachment:
            return Bypass()
        return Bypass(BYPASS_ACK, "пустое сообщение")

    first = _first_word(stripped)
    if first in STOP_WORDS:
        return Bypass(BYPASS_STOP, f"стоп-слово «{first}» — приоритетная остановка")

    bare = _bare(stripped)
    if bare in FIXED_REPLIES and not has_attachment and task_score < ANSWER_SIGNAL_CEILING:
        return Bypass(BYPASS_ACK, f"реплика «{bare}», задачи в ней нет")

    words = bare.split()
    if (words and len(words) <= MAX_ACK_WORDS and all(word in ACK_WORDS for word in words)
            and not has_attachment and task_score < ANSWER_SIGNAL_CEILING):
        return Bypass(BYPASS_ACK, f"реплика из слов-подтверждений «{bare}», задачи в ней нет")

    if first in ANSWER_OPENERS:
        if has_attachment:
            return Bypass()
        if len(stripped) > MAX_ANSWER_LENGTH:
            return Bypass()
        has_address = _ADDRESSABLE.search(normalise(stripped)) is not None if addressable is None else addressable
        if has_address:
            return Bypass()
        if task_score >= ANSWER_SIGNAL_CEILING:
            return Bypass()
        return Bypass(BYPASS_ANSWER, f"ответ на вопрос агента (начинается с «{first}»)")

    return Bypass()
