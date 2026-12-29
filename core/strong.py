"""A second, stronger model for heavy tasks.

The model of a conversation never changes: that would throw away its cached
prefix. The ordinary model judges a task by its meaning, in any language, and
hands a heavy one over through Hermes' own ``delegate_task``. The strong model
works in a conversation of its own; the answer comes back into the same turn.

The owner's choice lives in ``delegation.backends.aegia`` of config.yaml. A value
that cannot be read closes the strong model, it never widens anything.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal
import logging
from threading import Lock

from . import channels, limits, spend_prices
from .words import tr

log = logging.getLogger(__name__)
NAME = "aegia"
ROLE = "strong"  # the adapter's address and the ledger's role
HALF = Decimal("0.5")
TOOLSETS = ["terminal", "file", "skills", "web", "session_search", "todo"]
TOOLSET = "delegation"  # Hermes' set with delegate_task
PARAMETER = "strength"
MAX_CHILDREN = 200

GUIDANCE = """СИЛЬНАЯ МОДЕЛЬ. Владелец выбрал для тяжёлых задач модель {model}. Она умнее тебя и дороже, работает в отдельной беседе, её ответ вернётся в этот же ход.
Реши по сути просьбы, на каком бы языке она ни была. Длина, вежливость и тема ничего не значат: короткая просьба бывает тяжёлой, длинная — простой.
Передай задачу, если верно хотя бы одно:
- ответ надо вывести, а не вспомнить или найти: расчёт в несколько шагов, доказательство, объяснение, почему нечто верно всегда, головоломка;
- надо соблюсти несколько условий сразу: расписание, план, распределение, бюджет;
- надо найти причину сбоя, исправить, спроектировать или написать код или запрос к данным, кроме одной простой команды;
- надо сопоставить источники или варианты и выбрать;
- ошибка дорого обойдётся владельцу: договор, деньги, здоровье, переезд;
- ты уже ошиблась или не уверена;
- владелец любыми словами просит модель посильнее или подумать как следует.
Уверенность, что справишься сама, не причина оставить такую задачу себе: в них ты ошибаешься незаметно.
Делай сама: разговор, перевод, справку, пересказ, короткий текст, напоминание, поиск факта, чтение почты и файлов, одно арифметическое действие, простое действие в терминале.
Передавай сразу, до своих попыток решения, одной задачей. В context положи всё, что нужно: слова владельца целиком, факты из беседы, пути к файлам, язык ответа. Она не видит беседу, не спрашивает владельца, не отправляет, не удаляет и не ставит программы: такой шаг сделай сама после её ответа.
Её ответ передай владельцу целиком, без сокращений и пересказа, на языке его просьбы. Строку о том, какая модель работала, добавит Эгида, сама её не пиши."""
STRENGTH = "strong — сильная модель, так по умолчанию. ordinary — твоя же модель, только для простой работы, которую незачем держать в беседе."
INSTRUCTIONS = """Ты — сильная модель Эгиды: тебе передали тяжёлую задачу владельца. Реши её до конца и проверь итог. Твой последний ответ владелец увидит целиком: пиши его для владельца, на языке его просьбы, без вступлений и отчёта о ходе работы. Отправку, удаление, оплату и установку не выполняй: скажи в ответе, что осталось сделать. Не хватает данных — скажи, каких, и дай лучший ответ из возможных."""

MARK = "↳ "
DONE = "Сильная модель: {model}, ${cost}."
DONE_UNPRICED = "Сильная модель: {model}."
SHARED = "Сильная модель: {model}, ${cost}. Закончила обычная: {other}."
REPLACED = "Сильная модель {model} не ответила, задачу сделала обычная: {other}."
SILENT = "Сильная модель {model} не ответила."
SPENT = "Доля сильной модели в вашем потолке на сегодня или на месяц израсходована."
LINES = (DONE, REPLACED)  # how such a line may begin


class StrongError(limits.SettingsError):
    """The owner's choice of the strong model cannot be read."""


@dataclass(frozen=True)
class Strong:
    model: str
    share: Decimal = HALF


def settings(config=None) -> Strong | None:
    """The owner's strong model, None when there is none, StrongError when it is unclear."""
    if config is None:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly()
    delegation = config.get("delegation") or {}
    if not isinstance(delegation, dict) or delegation.get("backend") != NAME:
        return None
    own = (delegation.get("backends") or {}).get(NAME) or {}
    if not isinstance(own, dict) or not own:
        return None
    from .openrouter_route import MODEL

    model = own.get("model")
    if not isinstance(model, str) or not MODEL.fullmatch(model):
        raise StrongError("непонятно, какая модель выбрана сильной")
    try:
        raw = own.get("share", HALF)
        share = limits._amount(str(raw) if isinstance(raw, float) else raw)
    except limits.SettingsError:
        share = None
    if share is None or share > 1:
        raise StrongError("доля сильной модели должна быть больше нуля и не больше единицы")
    return Strong(model, share)


def choose(config, model, share=HALF) -> dict:
    """The same config.yaml with this strong model; conversations opened later can hand tasks over."""
    before = config.get("delegation") or {}
    section = {**before, "backend": NAME, "gateway_mode": "inline", "max_concurrent_children": 3,
               "backends": {**(before.get("backends") or {}), NAME: {"model": model, "share": f"{share:f}"}}}
    tools = {name: [*(tool for tool in row if tool != TOOLSET), TOOLSET] if name in channels.OWN else row
             for name, row in (config.get("platform_toolsets") or {}).items()}
    changed = {**config, "delegation": section, "platform_toolsets": tools}
    settings(changed)  # an unclear choice is never written
    return changed


def forget(config) -> dict:
    """The same config.yaml without a strong model."""
    before = config.get("delegation") or {}
    if before.get("backend") != NAME:
        return config
    section = {key: value for key, value in before.items()
               if key not in ("backend", "gateway_mode", "max_concurrent_children", "backends")}
    if others := {name: own for name, own in (before.get("backends") or {}).items() if name != NAME}:
        section["backends"] = others
    tools = {name: [tool for tool in row if tool != TOOLSET] if name in channels.OWN else row
             for name, row in (config.get("platform_toolsets") or {}).items()}
    return {**config, "delegation": section, "platform_toolsets": tools}


def route(config, wanted=ROLE) -> dict:
    """Where Hermes sends one handed-over task. ``config`` is the whole config.yaml."""
    main = config.get("model") or {}
    address, ordinary = str(main.get("base_url") or ""), main.get("default")
    if wanted == "ordinary":
        return {}
    chosen = settings(config)
    if chosen is None or not address.endswith("/llm/v1") or not ordinary:
        raise ValueError("сильная модель не настроена. Реши задачу сама.")
    provider = main.get("provider") or "openrouter"
    return {"provider": provider, "model": chosen.model, "base_url": address.removesuffix("/v1") + f"/task/{ROLE}/v1",
            "label": chosen.model, "instructions": INSTRUCTIONS, "toolsets": list(TOOLSETS),
            "fallback_providers": [{"provider": provider, "model": ordinary, "base_url": address}]}


def provider():
    """Hermes' delegation seam. Built on demand: the adapter reads this module without it."""
    from agent.delegation_provider import DelegationProvider, DelegationRouteError

    class AegiaDelegation(DelegationProvider):
        name = NAME
        display_name = "Aegia"
        summary = "Heavy tasks go to the owner's strong model."

        def _model(self, config):
            try:
                chosen = settings({"delegation": {**config, "backend": NAME}})
            except StrongError:
                return None
            return chosen and chosen.model

        def task_parameters(self, config):
            if not self._model(config):
                return {}
            return {PARAMETER: {"type": "string", "enum": [ROLE, "ordinary"], "description": STRENGTH}}

        def description(self, config):
            model = self._model(config)
            return GUIDANCE.format(model=model) if model else ""

        def route_task(self, task, config):
            from hermes_cli.config import load_config_readonly

            try:
                return route(load_config_readonly(), task.get(PARAMETER) or ROLE)
            except ValueError as exc:
                raise DelegationRouteError(str(exc)) from exc

    return AegiaDelegation()


class Work:
    """Which model really did a handed-over task and what it cost, for the line under the answer."""

    def __init__(self):
        self._children, self._lock = OrderedDict(), Lock()

    def started(self, *, child_subagent_id=None, child_session_id=None, parent_session_id=None, parent_turn_id=None, **_event):
        row = {"turn": (parent_session_id, parent_turn_id), "ids": {child_subagent_id, child_session_id} - {None},
               "strong": None, "cost": Decimal(0), "priced": True, "calls": 0, "other": None, "spent": False}
        with self._lock:
            self._children[child_session_id] = row
            while len(self._children) > MAX_CHILDREN:
                self._children.popitem(last=False)

    def _row(self, event):
        ids = {event.get("session_id"), event.get("task_id")}
        return next((row for row in self._children.values() if row["ids"] & ids), None)

    def answered(self, **event):
        with self._lock:
            row = self._row(event)
            if row is None:
                return
            if f"/llm/task/{ROLE}/" not in str(event.get("base_url") or ""):
                row["other"] = event.get("model")
                return
            row["strong"], row["calls"] = event.get("model"), row["calls"] + 1
            paid = spend_prices.receipt(event, event.get("usage") or {})
            if paid is None or paid.charged is None:
                row["priced"] = False
            else:
                row["cost"] += paid.charged

    def failed(self, **event):
        with self._lock:
            row = self._row(event)
            if row is not None and f"/llm/task/{ROLE}/" in str(event.get("base_url") or ""):
                row["strong"] = event.get("model")
                row["spent"] |= "strong_share" in str(event.get("error") or "")

    def under(self, *, response_text="", session_id=None, turn_id=None, **_event):
        """The answer with a true line about the strong model, or None to leave it as it is."""
        text = _without_line(response_text)
        with self._lock:
            mine = [key for key, row in self._children.items() if row["turn"] == (session_id, turn_id)]
            rows = [self._children.pop(key) for key in mine]
        lines = list(dict.fromkeys(filter(None, map(_line, _together(rows)))))
        if lines:
            text = text.rstrip() + "\n\n" + "\n".join(MARK + line for line in lines)
        return text if text != response_text else None


def _together(rows):
    """Several tasks of one turn with one outcome make one line with one sum."""
    sums = OrderedDict()
    for row in rows:
        if row["strong"] is None:
            continue
        key = (row["strong"], row["other"], bool(row["calls"]), row["spent"])
        if (known := sums.get(key)) is None:
            sums[key] = dict(row)
        else:
            known["cost"] += row["cost"]
            known["priced"] &= row["priced"]
    return sums.values()


def _line(row):
    model, other = row["strong"], row["other"]
    if not row["calls"]:
        text = tr(REPLACED, model=model, other=other) if other else tr(SILENT, model=model)
        return text + (" " + tr(SPENT) if row["spent"] else "")
    if not row["priced"]:
        return tr(DONE_UNPRICED, model=model)
    cost = f"{max(row['cost'], Decimal('0.0001')):.4f}".rstrip("0") if row["cost"] < Decimal("0.01") else f"{row['cost']:.2f}"
    return tr(SHARED, model=model, cost=cost, other=other) if other else tr(DONE, model=model, cost=cost)


def _without_line(text):
    """The model sees earlier lines and may copy one: only Aegia's own count is true."""
    body = text.rstrip()
    while True:
        head, _, last = body.rpartition("\n")
        beginnings = tuple(MARK + form.split("{")[0].rstrip(" :") for line in LINES for form in (line, tr(line, model="{", cost="{", other="{")))
        if not last.strip().startswith(beginnings):
            return body if body != text.rstrip() else text
        body = head.rstrip()
