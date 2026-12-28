"""Free in-session commands: return a reply through Hermes' normal command path."""

import json
import logging
import re

from .core.words import means, owner_word, tr

USAGE = "Эгида: /aegia — что работает и о чём я больше не спрашиваю, /aegia ask 1 — снова спрашивать. /aegia route <текст задачи> — показать предложение маршрута без запуска исполнителя."
UNAVAILABLE = "Эгида: предложение маршрута недоступно — проверьте реестр маршрутов."
logger = logging.getLogger("aegia")
SUM = re.compile(r"(.*?)[\s$]*(\d{1,6}(?:[.,]\d{1,2})?)\s*\$?", re.S)


def spend(raw_args: str, *, source=None, **_kwargs) -> str:
    import sqlite3

    from .core import spend as accounting

    from .core import plans

    plan = plans.current()
    if plan and SUM.fullmatch(raw_args.strip()):
        return tr("Потолок не нужен: модель работает по вашей подписке {service}, за запросы вы не доплачиваете. "
                  "Пределы самой подписки: {link}", service=plan.name, link=plan.page)
    if match := SUM.fullmatch(raw_args.strip()):
        month = means("month", match[1])
        if month or not match[1].strip() or means("day", match[1]):
            return ceiling("month" if month else "day", match[2].replace(",", "."), source)
    month = means("month", raw_args)
    if raw_args.strip() and not month and not means("day", raw_args):
        return tr("Эгида: /spend {day} или /spend {month}. Свой потолок в долларах: /spend 5 на день, /spend {month} 50 на месяц.",
                  day=owner_word("day_word"), month=owner_word("month_word"))
    try:
        report = accounting.report("month" if month else "day")
        return report + ("\n\n" + tr("Модель работает по вашей подписке {service}, доплаты за запросы нет. Расход и пределы: {link}",
                                     service=plan.name, link=plan.page) if plan else calendar_status())
    except (OSError, sqlite3.Error, ValueError, ArithmeticError):
        return tr("Эгида: журнал расходов не прочитан. Сумма неизвестна.")


def _owner(source) -> bool:
    """The terminal of this computer, or the owner's own private chat."""
    from .core.channels import OWN
    from .core.pilot import config

    if source is None:
        return True
    owners = config().get("owners")
    return (getattr(getattr(source, "platform", None), "value", None) in OWN and getattr(source, "chat_type", None) == "dm"
            and isinstance(owners, list) and str(getattr(source, "user_id", None)) in {str(owner) for owner in owners})


def ceiling(scope: str, amount: str, source=None) -> str:
    """The owner sets it with a number, in any language. The model has no such command."""
    from decimal import Decimal

    from .core import limits

    if not _owner(source):
        return tr("Потолок меняет только владелец в личном чате.")
    try:
        before, now = limits.set_ceiling(scope, Decimal(amount))
    except (limits.SettingsError, OSError, ValueError) as exc:
        logger.warning("Ceiling was not changed type=%s", type(exc).__name__)
        return tr("Потолок не изменён: нужна сумма больше нуля и целый файл limits.yaml.")
    was = f"${before.normalize():f}" if before is not None else tr("не было")
    period = tr("на день") if scope == limits.DAY else tr("на месяц")
    return tr("Потолок {period} теперь ${now}, прежний: {was}. Запрос сверх него не уйдёт.", period=period, now=f"{now.normalize():f}", was=was)


def calendar_status() -> str:
    from .core import calendar_budget, task_budget
    from .core.pilot import config
    if config().get("calendar_transport") is not True:
        return ""
    return "\n\n" + calendar_budget.render(task_budget.Ledger().periods(), transport_required=True)


def run(raw_args: str, *, source=None, **kwargs) -> str:
    from .core import router

    if not isinstance(raw_args, str):
        return tr(USAGE)
    if _owner(source):
        from .core import self_tool

        try:
            if (answer := self_tool.said(raw_args)) is not None:
                return answer
        except Exception as exc:
            logger.warning("Aegia self-check command failed (%s)", type(exc).__name__)
            return tr("Проверка себя не удалась. Попробуйте ещё раз через минуту.")
    parts = raw_args.split(maxsplit=1)
    if len(parts) != 2 or parts[0] != "route":
        return tr(USAGE)
    text = parts[1]
    # source is the public, adapter-derived session identity supplied to a
    # slash command. Nothing is parsed out of opaque routing/session keys.
    topic = None
    if source is not None:
        value = getattr(source, "thread_id", None)
        if value is not None and value != "":
            try:
                topic = int(value) if type(value) in (str, int) else -1
            except ValueError:
                topic = -1
            if topic < 0:
                return tr("Эгида: топик сообщения не распознан; предложение маршрута не вычислено.")
    try:
        result = router.classify(text.strip(), topic=topic)
    except Exception as exc:
        # A handler exception would reach Hermes' command error logger.
        # Its message may contain private input or a provider response.
        logger.warning("Aegia route command failed (%s)", type(exc).__name__)
        return tr(UNAVAILABLE)
    return tr("Предложение маршрута; исполнитель не запускался.") + "\n" + json.dumps(result, ensure_ascii=False, indent=2)
