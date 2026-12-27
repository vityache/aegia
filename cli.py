"""``hermes aegia ...`` — the plugin's own commands."""

from __future__ import annotations

import argparse


def setup(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="aegia_action")
    sub.add_parser("status", help="Plugin version and whether this Hermes offers every surface Aegia uses")
    spend = sub.add_parser("spend", help="Записанные вызовы и расходы за день или месяц")
    spend.add_argument("period", nargs="?", choices=("day", "month", "день", "месяц"), default="day")
    spend.add_argument("--day", type=_day, help="День в формате ГГГГ-ММ-ДД; по умолчанию сегодня в выбранной зоне")
    spend.add_argument("--timezone", type=_zone, help="Часовой пояс IANA, по умолчанию из настроек лимитов")
    limits = sub.add_parser("limits", help="Дневной и месячный бюджет по записанным расходам")
    limits.add_argument("--timezone", required=True, type=_zone, help="Часовой пояс IANA")
    limits.add_argument("--task", help="Идентификатор задачи или привязанного участника; только чтение журнала")
    evaluation = sub.add_parser("eval", help="Бесплатная приёмка перенесённых проверок")
    evaluation.add_argument("--cases", action="append", help="Файл или каталог сценариев; можно указать несколько")
    route = sub.add_parser("route", help="Показать предложенный маршрут без запуска исполнителя")
    route.add_argument("text", nargs="?", help="Текст задачи; при отсутствии читается stdin")
    route.add_argument("--topic", type=_topic, help="Идентификатор топика проекта")
    route.add_argument("--attachment", action="append", default=[], choices=["image", "audio", "document", "video"])
    route.add_argument("--pending-question", action="store_true", help="Агент ждёт ответ на свой вопрос")


def run(args: argparse.Namespace) -> int:
    action = getattr(args, "aegia_action", None) or "status"
    if action == "status":
        return _status()
    if action == "spend":
        return _spend(args)
    if action == "limits":
        return _limits(args)
    if action == "eval":
        return _eval(args)
    if action == "route":
        return _route(args)
    return 2


def _day(value: str):
    from datetime import date

    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Ожидается дата ГГГГ-ММ-ДД") from exc


def _zone(value: str):
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise argparse.ArgumentTypeError("Неизвестный часовой пояс IANA") from exc


def _topic(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Топик должен быть неотрицательным целым") from None
    if number < 0:
        raise argparse.ArgumentTypeError("Топик должен быть неотрицательным целым")
    return number


def _spend(args: argparse.Namespace) -> int:
    import sqlite3
    from .commands import calendar_status
    from .core import spend

    period = "month" if args.period in ("month", "месяц") else "day"
    try:
        text = spend.report(period, args.day, args.timezone)
        if args.day is None and args.timezone is None:
            text += calendar_status()
    except (OSError, sqlite3.Error, ValueError, ArithmeticError):
        print("Эгида: журнал расходов не прочитан; сумма неизвестна.")
        return 1
    print(text)
    return 0


def _status() -> int:
    from . import __version__, compat
    from .core import capabilities

    report = compat.check()
    print(f"Aegia {__version__} on Hermes {report.hermes_version}")
    if report.ok:
        print("Every Hermes surface Aegia relies on is present.")
        absent = capabilities.absent_toolsets()
        if absent:
            print(f"Everyday toolsets not enabled for Telegram: {', '.join(absent)}")
        if capabilities.self_installs_allowed():
            print("Hermes may install packages on its own; set security.allow_lazy_installs: false")
        return 0
    for label, names in (("hooks", report.missing_hooks),
                         ("middleware", report.missing_middleware),
                         ("context methods", report.missing_context_methods),
                         ("helpers", report.missing_helpers)):
        if names:
            print(f"Missing {label}: {', '.join(names)}")
    return 1


def _limits(args: argparse.Namespace) -> int:
    import sqlite3
    from datetime import datetime
    from hermes_cli.plugins import VALID_HOOKS
    from .core import calendar_budget, limits
    from .core import task_budget

    try:
        config = limits.settings()
        windows = limits.collect(config=config, now=datetime.now(args.timezone), zone=args.timezone)
        task = task_budget.Ledger().inspect(args.task) if args.task is not None else None
        periods = task_budget.Ledger().periods()
        required = False
        if {"pre_provider_attempt", "provider_attempt_finished"} <= VALID_HOOKS:
            from hermes_cli.config import read_raw_config_readonly

            plugin_config = read_raw_config_readonly().get("plugins")
            required = isinstance(plugin_config, dict) and plugin_config.get("require_provider_attempt_policy") is True
    except limits.SettingsError as exc:
        print(f"Эгида: настройки потолков не прочитаны: {exc}.")
        return 1
    except (OSError, sqlite3.Error, ValueError, ArithmeticError):
        print("Эгида: журнал расходов не прочитан; состояние бюджета неизвестно.")
        return 1
    print(f"Эгида: бюджет ({args.timezone.key})")
    print(limits.render(config, windows, transport_required=required))
    if periods is None or periods:
        print(calendar_budget.render(periods, transport_required=required))
    if args.task is not None:
        print(limits.render_task(task))
    return 0


def _eval(args: argparse.Namespace) -> int:
    from pathlib import Path
    from .core import eval as acceptance
    from .core.eval import cases

    try:
        roots = [Path(path).expanduser() for path in args.cases] if args.cases is not None else None
        report = acceptance.run(cases.load(roots))
    except cases.CaseFileError as exc:
        print(f"Эгида: {exc}.")
        return 2
    print(report.render())
    return 0 if report.ok else 1


def _route(args: argparse.Namespace) -> int:
    import json
    import sys
    from .core import router

    try:
        text = args.text if args.text is not None else sys.stdin.read()
        result = router.classify(text, topic=args.topic, attachments=args.attachment,
                                 pending_question=args.pending_question)
    except (OSError, UnicodeError, ValueError):
        print("Эгида: маршрут не определён — проверьте входные данные и реестр маршрутов.")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["resolved"] or result["bypass"] or result["await_instruction"] else 1
