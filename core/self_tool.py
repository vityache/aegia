"""One tool and one command: what is broken here, what has been spent, and what the owner is no longer asked about."""

import json
import logging
import sqlite3

from . import channels, plans, remembered, self_check, spend
from .words import tr

logger = logging.getLogger("aegia")
TOOL = "aegia_self"
SCHEMA = {"name": TOOL, "description": (
    "Проверка самой себя, потраченные деньги и список шагов, о которых владелец разрешил больше не спрашивать. "
    "check — владелец просит проверить себя, спрашивает, что сломалось, всё ли работает, почему что-то перестало получаться. "
    "Перескажи найденное простыми словами: что не работает, что это значит, что сделать; о работающем — одной фразой. "
    "spent — владелец спрашивает, сколько потрачено или во что обошлось: сегодня и за месяц. Назови сумму сразу, одной-двумя фразами, "
    "рядом потолок, если он есть; разбивку — только если просят. Нынешний ответ туда ещё не вошёл. Свою сумму не прикидывай. "
    "allowed — показать разрешённое без вопросов. ask_again — снова спрашивать: number из allowed, 0 — обо всём сразу. "
    "Новое разрешение даёт только владелец кнопкой на карточке, отсюда его не добавить."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["operation"], "properties": {
        "operation": {"type": "string", "enum": ["check", "spent", "allowed", "ask_again"]},
        "number": {"type": "integer", "minimum": 0, "description": "Для ask_again."}}}}


class SelfTool:
    def __init__(self, tools):
        self.tools = tools

    def enabled(self):
        pilot = self.tools.config()
        return self.tools.enabled() and (pilot.get("self_check") is True or pilot.get("remember_decisions") is True)

    def register(self, ctx, toolset):
        ctx.register_tool(TOOL, toolset, SCHEMA, self.handle, default_platforms=channels.OWN, check_fn=self.enabled)

    def handle(self, args, **_kwargs):
        try:
            result = self.run(args if isinstance(args, dict) else {})
        except Exception as exc:
            logger.warning("Self tool failed type=%s", type(exc).__name__)
            result = {"status": "unavailable"}
        return json.dumps(result, ensure_ascii=False)

    def run(self, args):
        context = self.tools.current()
        if context is None or context[0].ingress.forwarded:
            return {"status": "unavailable", "message": "Доступно только в личном сообщении владельца."}
        if args.get("operation") == "check":
            return {"status": "checked", "report": self_check.check()}
        if args.get("operation") == "spent":
            return spent()
        if args.get("operation") == "allowed":
            return {"status": "found", "steps": [{"number": number, "step": what, "since": since} for number, what, since in remembered.rules()]}
        number = args.get("number")
        if args.get("operation") != "ask_again" or type(number) is not int:
            return {"status": "invalid", "message": "Для ask_again нужен number из allowed."}
        gone = remembered.ask_again(number)
        return {"status": "removed", "steps": gone, "message": "Об этом владелец снова увидит карточку."} if gone else {"status": "not_found"}


def spent() -> dict:
    if plan := plans.current():
        return {"status": "plan", "message": f"Модель работает по подписке владельца {plan.name}, доплаты за запросы нет. Расход и пределы: {plan.page}"}
    if own := plans.own_balance():
        return {"status": "elsewhere", "message": f"Запросы оплачиваются со счёта владельца в {own.name}, здесь сумма не видна. Остаток и расход: {own.page}"}
    try:
        return {"status": "counted", **spend.brief()}
    except (OSError, sqlite3.Error, ValueError, ArithmeticError):
        return {"status": "unavailable", "message": "Журнал расходов не прочитан, сумма неизвестна. Так и скажи."}


def said(raw_args) -> str | None:
    """The same for the owner without a model: it works also when the model itself is what broke."""
    words = raw_args.split()
    if not words:
        return "\n\n".join(filter(None, (self_check.check(), remembered.report())))
    if words[0].casefold() != "ask" or len(words) != 2 or not words[1].isdecimal():
        return None
    gone = remembered.ask_again(int(words[1]))
    return tr("Снова буду спрашивать: {what}.", what=gone) if gone else tr("Такого номера в списке нет. Список: /aegia")
