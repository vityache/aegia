"""What the owner's session can really do, and the duty to look before refusing.

Hermes has no per-session toolset hook yet (proposal P6), so the everyday set is
declared once in the profile. The model still has to notice that a mailbox or a
calendar is reachable through a skill and a program, not through a named tool.
"""

from __future__ import annotations

import logging
from pathlib import Path
import shutil

from . import channels, libraries
from .profile import home

log = logging.getLogger(__name__)
SECTION_ID = "aegia.capabilities"
MAX_CHARS = 3200
MAX_PROGRAMS = 40

# Free of extra keys. Pictures are the only paid set: about four cents each, inside the shared daily limit.
EVERYDAY = ("terminal", "file", "skills", "web", "memory", "session_search", "todo", "clarify", "cronjob",
            "image_gen")

GUIDANCE = """Прежде чем ответить «не умею» или «нет доступа», проверь это делом:
1. Посмотри список навыков. Если навык подходит хотя бы частично, загрузи его и действуй по нему. Почта, календарь, документы, заметки и сайты обычно доступны через навык и программу в терминале, а не через отдельный инструмент.
2. Проверь программу в терминале и сделай безопасное чтение. Просьба прочитать, найти или посмотреть — это поручение выполнить, а не вопрос о твоих возможностях.
3. Отказывай только по результату проверки. Одной фразой скажи, что именно проверила и чего не хватает, и предложи, что установить или включить. Недостающий навык, программу, библиотеку Python или подключение к сервису найди и поставь через aegia_install: владелец подтвердит кнопкой.
Картинку с нуля рисуй через image_generate, она стоит около 4 центов. Одну просьбу выполняй одной картинкой, если владелец не попросил больше.
Отправка писем и сообщений, удаление, покупки и другие необратимые действия требуют отдельного подтверждения.
Владелец может писать на любом языке и менять его, понимай просьбу одинаково. Всё, что видит владелец, пиши на языке его последнего сообщения: ответ, итог после инструмента или карточки, вопрос с вариантами и каждую короткую реплику перед вызовом инструмента. Язык этих указаний, карточек и результатов инструментов на это не влияет. Английскими остаются только имена, команды и цитаты. Реплика перед чтением файла тоже такая: «Сначала посмотрю файл», а не «I'll look at the file first»."""
# Only where the guard can really ask: otherwise the question would never come.
OWNER_DECIDES = ("Удаление файлов, git push, публикацию через gh и отправку письма или сообщения из терминала по прямой просьбе владельца "
                 "выполняй сразу, без своего вопроса: сторож сам остановит команду и покажет её владельцу на карточке. "
                 "Адрес и текст письма пиши прямо в команде, чтобы владелец их увидел; длинное письмо сначала покажи в ответе. "
                 "В задаче по расписанию карточку показать некому, такой шаг там не выполнится: предупреди об этом заранее. "
                 "Готовый скрипт сторож читает перед запуском, при постановке в расписание и при правке там, опасную строку владелец увидит на карточке. "
                 "Команду пиши короткой и одну на действие. "
                 "Файлы с ключами и паролями (.env, ~/.ssh, настройки почты) сторож тоже показывает на карточке, открывай их только по прямой просьбе. "
                 "Имена без значений даёт «cut -d= -f1 .env», а нужное значение бери в переменную, не печатая. "
                 "Открытое по разрешению прочитано целиком: не уверяй, что пароля в нём не видела. "
                 "В своих рабочих командах удаления не пиши: вместо «rm -rf проверка && mkdir проверка» пиши «mktemp -d», иначе владелец получит лишнюю карточку.")


def commands_of(meta) -> list[str]:
    """Program names a skill declares, without anything that is not a bare name."""
    wanted = (meta.get("prerequisites") or {}).get("commands") or ()
    return [name for name in wanted if isinstance(name, str) and name.isprintable()
            and 0 < len(name) <= 40 and not set(name) & set("/ \t")]


def _commands(root: Path) -> tuple[str, ...]:
    from agent.skill_utils import parse_frontmatter, skill_matches_platform

    names = set()
    for path in sorted(root.rglob("SKILL.md")):
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        try:
            meta, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
            if skill_matches_platform(meta):
                names.update(commands_of(meta))
        except (OSError, UnicodeError, ValueError, AttributeError, TypeError) as exc:
            log.warning("Skill prerequisites are unreadable: %s", type(exc).__name__)
    return tuple(sorted(names)[:MAX_PROGRAMS])


def programs() -> tuple[list[str], list[str]]:
    """Programs the installed skills need: visible to this very process, and not."""
    found, missing = [], []
    for name in _commands(home() / "skills"):
        (found if shutil.which(name) else missing).append(name)
    return found, missing


def _pilot() -> dict:
    from .pilot import config
    return config()


def _libraries() -> str:
    try:
        return libraries.note()
    except (OSError, ValueError, KeyError) as exc:
        log.warning("Library list is unreadable: %s", type(exc).__name__)
        return ""


def session_note(session) -> str:
    if not channels.own(session):
        return ""
    found, missing = programs()
    lines = [GUIDANCE]
    if _pilot().get("owner_decides") is True:
        lines.append(OWNER_DECIDES)
    if found:
        lines.append("Программы для навыков, уже доступные в терминале: " + ", ".join(found) + ".")
    if missing:
        lines.append("Навыкам нужны, но не найдены: " + ", ".join(missing) + ".")
    if text := _libraries():
        lines.append(text)
    return "\n".join(lines)


def absent_toolsets() -> list[str]:
    """Everyday sets the owner's chat does not enable."""
    configured = channels.toolsets()
    return [name for name in EVERYDAY if name not in configured] if isinstance(configured, list) else []


def self_installs_allowed() -> bool:
    """Whether a bare ``hermes`` command may change this profile on its own.

    With the stock default, any CLI start installs Hermes' default plugins and
    switches the gateway to a new package environment at its next restart. On
    2026-12-23 that environment had no Telegram library, so the bot went silent.
    """
    from hermes_cli.config import load_config_readonly

    return (load_config_readonly().get("security") or {}).get("allow_lazy_installs") is not False
