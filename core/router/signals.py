"""Layer 1: the deterministic rules, and what each of them is worth.

A signal is a pattern with a weight and a name. Domains accumulate the
weights of the signals that fired; the heaviest domain wins. The names are
not decoration — they are what ``/why`` prints, and a route that cannot say
which words produced it is a claim rather than a decision.

Weights are ordinal, not measured. They encode two judgements:

* a signal that names an artefact ("презентацию", "скриншот", ".pptx")
  outweighs one that names an action, because actions are shared between
  domains and artefacts are not;
* a signal that is only meaningful together with another one is written as
  a single combined pattern rather than as two independent weights. "почта"
  plus "пришли" is an outgoing letter; either alone is not. Splitting them
  into separate weights is how "я переслал письмо, проверь, что мы сломали"
  ends up routed as mail.

Scoring is deliberately not a classifier. It answers confidently on the
phrasings the golden set is made of and abstains elsewhere, and abstention
is where the LLM classifier is meant to attach. The layer reports which of
the two happened; it does not paper over the difference.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from .registry import Registry

# A domain must reach this to be an answer at all, and must beat the runner
# up by this margin. Below either bar the rules abstain and say so.
MIN_SCORE = 4
MIN_MARGIN = 2


@dataclass(frozen=True)
class Signal:
    domain: str
    name: str          # Russian: shown to the operator by /why
    pattern: re.Pattern[str]
    weight: int


def _s(domain: str, name: str, pattern: str, weight: int) -> Signal:
    return Signal(domain, name, re.compile(pattern, re.UNICODE), weight)


# A path in the message. URLs are stripped before this is tried, so that
# "https://example.org/form" is a link and not a directory.
PATH = r"(?:^|[\s(«\"'])(?:~|/)[\w.@-]+(?:/[\w.@-]+)+"

URL = r"https?://\S+|\bwww\.\S+\.\w+"

# Extensions that mean source code. Markdown is deliberately absent: a .md
# file is documentation, and documentation is text work wherever it lives.
CODE_EXT = r"\.(?:py|js|jsx|ts|tsx|go|rs|java|rb|php|sh|bash|ya?ml|json|toml|ini|cfg|sql|c|h|cpp|css|html)\b"

# Written once because it appears in four patterns; four copies drifting
# apart is how "ящик" ends up meaning mail when reading and not when
# sending.
MAIL_NOUN = r"\bпочт|\bписьм|\bмейл|\be-?mail\b|\bинбокс|\bвходящ|\bящик[еуа]?\b"

DOMAIN_SIGNALS: tuple[Signal, ...] = (
    # ── coding.project ───────────────────────────────────────────────────
    _s("coding.project", "баг", r"\bбаг[ауеовми]*\b|\bbug\b", 4),
    _s("coding.project", "что-то сломалось", r"\bсломал|\bпадает\b|\bне видит\b|\bперестал", 4),
    # Imperatives only. "что исправлено и почему" describes past work and is
    # a request to write it down, which is text; "исправь" is a request to
    # change code. Matching the description as if it were the instruction is
    # how documentation about a project gets routed into aider.
    _s("coding.project", "починка", r"\bпочини\w*\b|\bчинил|\bфикс[аи]?\b|\bпофикси\b", 3),
    _s("coding.project", "код", r"\bкод[еауом]?\b|\bcode\b|\bфункци|\bклass\b|\bмодул", 3),
    _s("coding.project", "скрипты", r"\bскрипт", 3),
    _s("coding.project", "ветка/коммит", r"\bветк|\bbranch\b|\bкоммит|\bcommit\b|\bpull request\b", 3),
    _s("coding.project", "merge/diff", r"\bмерж|\bmerge\b|\bdiff\b|\bдифф\b|\bmain\b", 2),
    _s("coding.project", "файл с кодом", CODE_EXT, 3),
    _s("coding.project", "указан файл", r"\bв файле\b|\bфайл[еы]\b", 2),
    _s("coding.project", "путь в сообщении", PATH, 2),
    _s("coding.project", "правка кода", r"\b(?:поправь|исправь|перепиши|отрефактори|рефактори|допиши|дореализуй)\b", 3),
    _s("coding.project", "библиотеки/зависимости", r"\bбиблиотек|\bзависимост|\bимпорт", 2),
    _s("coding.project", "конфиг", r"\bконфиг", 2),
    _s("coding.project", "тесты/CI", r"\bтесты\b|\bтестами\b|\bпайплайн|\bлинтер|\bci\b", 3),
    _s("coding.project", "проверка своих изменений", r"\b(?:тво[ияей]|наши|внесённ\w+|внесенн\w+)\s+изменени", 5),
    _s("coding.project", "убедиться, что верно", r"\bубедиться,?\s+что\b.{0,40}\bверн", 4),
    _s("coding.project", "джоба/подзадачи", r"\bджоб|\bподзадач", 2),
    _s("coding.project", "исполнитель aider", r"\baider\b|\bайдер", 5),
    _s("coding.project", "слово «проект»", r"\bпроект", 1),
    _s("coding.project", "директория", r"\bдиректори|\bкаталог", 1),

    # ── coding.new ───────────────────────────────────────────────────────
    _s("coding.new", "новый проект", r"\bнов\w*\s+проект|\bпроект\s+с нуля\b|\bс нуля\b", 6),
    _s("coding.new", "завести проект", r"\b(?:заведи|создай|начни|сделай)\s+(?:мне\s+)?(?:новый\s+)?проект", 6),
    _s("coding.new", "новый репозиторий", r"\bнов\w*\s+репозитор", 5),

    # ── presentation ─────────────────────────────────────────────────────
    _s("presentation", "презентация", r"\bпрезентац|\bдеку?\b|\bdeck\b", 5),
    _s("presentation", "слайды", r"\bслайд", 4),
    _s("presentation", "pptx", r"\.pptx?\b|\bpowerpoint\b", 5),
    _s("presentation", "шаблон", r"\bшаблон", 2),

    # ── text ─────────────────────────────────────────────────────────────
    _s("text", "markdown-документ", r"\.md\b", 7),
    _s(
        "text",
        "написать документ",
        r"(?s)(?=.*(?:созда[йи]|напиши|сделай|подготовь|собери))(?=.*(?:\.md\b|документаци|\bспецификаци))",
        3,
    ),
    _s("text", "спека/документация", r"\bспек[аиу]\b|\bspec\b|\bдокументаци|\breadme\b|\bcontext\b", 3),
    _s("text", "написать текст", r"\bнапиш[иа]\w*\s+(?:мне\s+)?(?:текст|статью|пост|описание|заметку|письмо)|\bсоставь\s+текст|\bсочини", 5),
    _s("text", "правка текста", r"\b(?:перепиши|отредактируй|сократи|расширь)\s+(?:этот\s+)?(?:текст|абзац|статью|письмо)", 5),
    # Свести несколько текстов в один — работа со словами, а не с браузером,
    # даже когда в сообщении есть ссылка на источник. Боевой промах 07.09:
    # «Собери из двух статей одну, взяв лучшее из каждой, грамотным простым
    # языком» не дал **ни одного** признака, и маршрут решила ссылка
    # (журнал, 199).
    _s("text", "свести тексты", r"\b(?:собер[иь]|сведи|объедини|скомпилируй)\b[^.!?]{0,40}\b(?:стать\w*|стат[ье]\w*|текст\w*|обзор\w*|заметк\w*|пост\w*)", 5),
    # Как писать, а не что сделать: просьба о стиле — тоже текстовая работа.
    _s("text", "простым языком", r"\bпрост[ыои]\w*\s+(?:и\s+\w+\s+)?язык|\bсвоими словами\b|\bбез\s+воды\b|\bграмотн\w*\s+(?:и\s+)?(?:прост\w+\s+)?язык", 3),
    _s(
        "text",
        "письменная работа",
        r"\bнапиши\b|\bсоставь\b|\bперескажи\b|\bпереведи\b|\bсформулируй\b|\bизложи\b|"
        r"\bнабросай\b|\bотредактируй\b|\bсократи\b|\bдопиши текст\b",
        4,
    ),
    _s("text", "описать словами", r"\bопиши\b|\bрасскажи\b", 2),

    # ── email ────────────────────────────────────────────────────────────
    # The noun alone says the message is about mail, not what to do with it;
    # the verb alone says nothing about mail at all. Hence one combined
    # pattern per direction rather than two independent weights — that
    # split is what routes "я переслал письмо, проверь, что мы сломали"
    # into the mailbox instead of into the project.
    _s("email.read", "почта упомянута", MAIL_NOUN, 2),
    _s("email.write", "почта упомянута", MAIL_NOUN, 2),
    _s("email.read", "вложение", r"\bаттач|\bвложени|\battachment", 2),
    _s("email.read", "himalaya", r"\bhimalaya\b", 4),
    _s(
        "email.read",
        "чтение почты",
        r"(?s)(?=.*(?:почт|письм|аттач|вложени|инбокс|ящик))"
        r"(?=.*(?:провер|найд|возьм|прочит|поищ|суммир|перешл|посмотр|сходи))",
        6,
    ),
    _s(
        "email.write",
        "отправка почты",
        r"(?s)(?=.*(?:почт|письм|мейл|адрес|ящик))"
        r"(?=.*(?:пришл|отправ|ответь|скинь|напиши письмо))",
        7,
    ),

    # ── computer.browser ─────────────────────────────────────────────────
    # Сигнала «ссылка» здесь нет намеренно: его вес зависит от того, дали ли
    # что-нибудь слова, и потому он приезжает из ``router.classify`` как
    # extra — тем же способом, каким туда приезжает вложение (решение 477).
    _s("computer.browser", "браузер/вкладка", r"\bбраузер|\bchrome\b|\bchromium\b|\bвкладк", 4),
    _s("computer.browser", "страница/сайт", r"\bстраниц|\bсайт", 3),
    _s("computer.browser", "скролл", r"\bпроскролл|\bпрокрут|\bскролл|\bscroll", 3),
    _s("computer.browser", "заполнить форму", r"\b(?:заполн|введ|впиш)\w*\s+(?:\S+\s+){0,3}(?:поле|форм)", 4),
    _s("computer.browser", "клик", r"\bкликн|\bнажми\s+(?:на\s+)?кнопк", 3),

    # ── computer.gui ─────────────────────────────────────────────────────
    _s("computer.gui", "окна", r"\bокн[оаи]\w*\b|\bрабочий стол\b", 4),
    _s("computer.gui", "состояние системы", r"\bсостояни\w*\s+систем|\bчто\s+с\s+систем|\bсистемн\w+\s+состояни", 6),
    _s("computer.gui", "место на диске", r"\bна диске\b|\bдиск[еа]\b|\bсвободн\w+\s+мест|\bмест[оа]\b.{0,15}\bдиск", 5),
    _s(
        "computer.gui",
        "процессы/память машины",
        r"\bпроцесс[ыаов]*\b|\bоперативн|\bпамят[ьи]\b|\bcpu\b|\bпроцессор|\bуптайм|"
        r"\bзагрузк\w+\s+(?:cpu|проц|систем)",
        4,
    ),

    # ── vision ───────────────────────────────────────────────────────────
    _s("vision", "скриншот", r"\bскриншот|\bscreenshot\b|\bснимок экрана\b", 5),
    _s("vision", "изображение", r"\bизображени|\bкартинк|\bфото\b|\bфотк", 2),
    # Order-independent: "разбери этот скриншот" and "что за картинка,
    # опиши" are the same request, and a pattern that only reads verb-then-
    # noun understands half of how the question is actually asked.
    _s(
        "vision",
        "разбор изображения",
        r"(?s)(?=.*(?:скриншот|картинк|изображени|\bфото|\bфотк))"
        r"(?=.*(?:разбер|посмотр|опиш|проанализир|что за|что на|что изображ))",
        4,
    ),

    # ── research.web ─────────────────────────────────────────────────────
    _s("research.web", "поиск в интернете", r"\bпогугли|\bнайди\s+в\s+интернете|\bпоищи\s+в\s+сети|\bисследуй\b|\bисточник", 5),

    # ── self ─────────────────────────────────────────────────────────────
    # A question about the agent's own kit. It names other domains' things
    # (mail, a browser, a memory plugin) as candidates, not as work — so the
    # "what to connect" shape outweighs the mention of mail and himalaya
    # (2 + 4), which is where W3 went four times out of four (журнал, 271).
    _s(
        "self",
        "что подключить себе",
        # "подключить" alone is anyone's work ("какую библиотеку стоит
        # подключить в проект"); it is about the agent only with "тебе/себе"
        # beside it, or with "у тебя" somewhere in the same message.
        r"\b(?:подключить|поставить|доустановить)\s+(?:тебе|себе)\b|"
        r"\bтебе\s+(?:стоит\s+|надо\s+|нужно\s+|бы\s+)?(?:подключить|поставить|доустановить)\b|"
        r"^(?=[\s\S]*\bу\s+тебя\b)(?=[\s\S]*\b(?:подключить|поставить|доустановить)\b)|"
        r"\bчто\s+(?:бы\s+)?ты\s+(?:взял[аи]?|поставил[аи]?|добавил[аи]?)\s+себе\b|"
        r"\bчего\s+тебе\s+не\s+хватает\b",
        8,
    ),
    _s(
        "self",
        "что у тебя есть",
        r"\bу\s+тебя\s+(?:уже\s+)?(?:есть|стоит|подключен\w*|настроен\w*)\b|"
        r"\bкакие\s+у\s+тебя\s+(?:есть\s+)?(?:возможности|инструменты|навыки|скиллы)\b|"
        r"\bчто\s+ты\s+(?:вообще\s+)?умеешь\b",
        5,
    ),

    # ── memory ───────────────────────────────────────────────────────────
    _s("memory", "просьба запомнить", r"\bзапомни\b|\bне забудь\b|\bзапиши,?\s+что\b", 7),
)


@dataclass(frozen=True)
class Score:
    """What the rules made of a message."""

    domain: str | None
    points: int
    margin: int
    fired: tuple[str, ...]            # signal names for the winning domain
    table: Mapping[str, int]          # every domain that scored, for /why

    @property
    def confident(self) -> bool:
        return (
            self.domain is not None
            and self.points >= MIN_SCORE
            and self.margin >= MIN_MARGIN
        )


def strip_urls(text: str) -> str:
    return re.sub(URL, " ", text)


def has_url(text: str) -> bool:
    """Whether the message carries a link at all."""
    return bool(re.search(URL, text))


def matched_projects(
    text: str,
    *,
    topic: int | None,
    registry: Registry,
) -> list[tuple[Any, str]]:
    """Which of the operator's projects this message points at, and how.

    Returns the projects themselves rather than only their signals, because
    two callers want different things from the same match: the scorer wants
    a weight, and the topic keeper wants the project — to notice that a
    long-running one still has no topic of its own.
    """
    found: list[tuple[Any, str]] = []
    for project in registry.projects:
        # Set aside on purpose: recognising it is the first half of touching
        # it, and the operator asked for neither.
        if getattr(project, "ignored", False):
            continue
        if topic is not None and project.topic is not None and topic == project.topic:
            found.append((project, "топик"))
            continue
        if project.path and re.search(
            r"(?<![\w./~-])" + re.escape(project.path.casefold().rstrip("/") or "/")
            + r"(?=/|[\s,;:!?\)\]]|$)", text,
        ):
            found.append((project, "путь"))
            continue
        spoken = "|".join(re.escape(name.casefold()) for name in project.names)
        if re.search(rf"\b(?:{spoken})\b", text):
            found.append((project, "имя"))
    return found


def project_signals(
    text: str,
    *,
    topic: int | None,
    registry: Registry,
) -> list[tuple[str, str, int]]:
    """Signals that come from the private half of the register.

    Kept apart from the table above for one reason: these are the only
    signals whose patterns are the operator's own data, and they must stay
    loadable-or-absent rather than compiled into the package.
    """
    how = {"топик": "топик проекта", "путь": "путь проекта", "имя": "имя проекта"}
    return [
        (project.domain, f"{how[kind]} «{project.name}»", 6)
        for project, kind in matched_projects(text, topic=topic, registry=registry)
    ]


def register_signals(
    text: str,
    *,
    registry: Registry,
) -> list[tuple[str, str, int]]:
    """Signals a domain carries in the register rather than in this table.

    Same reason as ``project_signals`` directly above: these patterns are the
    operator's own subject matter. A domain added for private work needs
    words to reach it, and writing those words here would put them in a
    public file — so they load from the private half or they are absent.

    Without them a private domain is reachable only by naming its model,
    because this layer answers confidently long before the classifier is
    consulted and answers with whatever the packaged table recognises.
    """
    found: list[tuple[str, str, int]] = []
    for domain in registry.domains.values():
        for signal in getattr(domain, "signals", ()) or ():
            if signal.pattern.search(text):
                found.append((domain.name, signal.name, signal.weight))
    return found


def score(
    text: str,
    *,
    topic: int | None = None,
    registry: Registry,
    extra: Sequence[tuple[str, str, int]] = (),
) -> Score:
    """Add up the signals. *text* must already be normalised."""
    points: dict[str, int] = {}
    names: dict[str, list[str]] = {}

    def add(domain: str, name: str, weight: int) -> None:
        points[domain] = points.get(domain, 0) + weight
        names.setdefault(domain, []).append(name)

    # Every signal reads the text with links stripped: words that live inside
    # a URL are not words the operator wrote. The link itself is scored by
    # the caller, which knows whether the words scored anything.
    pathless = strip_urls(text)
    for signal in DOMAIN_SIGNALS:
        if signal.domain in registry.domains and signal.pattern.search(pathless):
            add(signal.domain, signal.name, signal.weight)

    for domain, name, weight in project_signals(text, topic=topic, registry=registry):
        add(domain, name, weight)
    for domain, name, weight in register_signals(pathless, registry=registry):
        add(domain, name, weight)
    for domain, name, weight in extra:
        add(domain, name, weight)

    if not points:
        return Score(None, 0, 0, (), {})

    ranked = sorted(points.items(), key=lambda item: (-item[1], item[0]))
    top_domain, top_points = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    return Score(
        domain=top_domain,
        points=top_points,
        margin=top_points - runner_up,
        fired=tuple(names.get(top_domain, ())),
        table=dict(ranked),
    )


def describe(fired: Iterable[str]) -> str:
    """Signal names as one readable phrase, for the route line and /why."""
    listed = list(fired)
    if not listed:
        return "признаков домена не найдено"
    return "признаки: " + ", ".join(listed)
