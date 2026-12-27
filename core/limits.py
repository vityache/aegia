"""Profile-scoped budget diagnostics, without provider access or enforcement.

Ported daily/monthly thresholds use the plugin ledger only. Unpriced calls
and missing history prevent any claim that the budget is still available.
Nothing here registers a gate or sends background notifications.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import costs, spend, yaml_data
from .profile import home

DAY = "day"
MONTH = "month"
THRESHOLDS = {
    DAY: (Decimal("0.70"), Decimal("0.90"), Decimal("1")),
    MONTH: (Decimal("0.80"), Decimal("0.95"), Decimal("1")),
}


class SettingsError(ValueError):
    """Existing settings are invalid; diagnostics must not silently disable them."""


@dataclass(frozen=True)
class FreeLocalRoute:
    model: str
    chat_endpoint: str

    def __post_init__(self):
        try:
            endpoint = urlsplit(self.chat_endpoint)
            if (not isinstance(self.model, str) or not self.model.strip() or endpoint.scheme != "http"
                    or not ip_address(endpoint.hostname).is_loopback or endpoint.username is not None
                    or endpoint.password is not None or endpoint.query or endpoint.fragment
                    or not endpoint.port or not endpoint.path.endswith("/chat/completions")):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise SettingsError("для бесплатного маршрута нужны модель и точный локальный адрес Chat Completions") from None


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    per_day: Decimal | None = None
    per_month: Decimal | None = None
    on_limit: str = "warn"
    per_task: Decimal | None = None
    timezone: str = "UTC"
    free_local_route: FreeLocalRoute | None = None
    # What may be bought for text: any model without message storage, unless the owner narrows or widens it.
    models: tuple[str, ...] | None = None
    max_price: tuple[Decimal, Decimal] | None = None
    zdr: bool = True

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or self.on_limit not in ("warn", "stop"):
            raise SettingsError("неверный режим потолков")
        try:
            if not isinstance(self.timezone, str):
                raise ValueError
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise SettingsError("неверный часовой пояс потолков") from None
        for amount in (self.per_day, self.per_month, self.per_task):
            if amount is not None and (not isinstance(amount, Decimal)
                                       or not amount.is_finite() or amount <= 0):
                raise SettingsError("потолок должен быть конечной положительной Decimal или None")


def settings_path() -> Path:
    return home() / "limits.yaml"


def set_ceiling(scope: str, amount: Decimal) -> tuple[Decimal | None, Decimal]:
    """The owner's own number. Everything else in the file stays; returns what stood there and what stands now."""
    import json
    import os

    path, amount, name = settings_path(), _amount(amount), {DAY: "per_day", MONTH: "per_month"}[scope]
    now = settings(path)  # a file that cannot be read is never overwritten
    block = yaml_data.loads(path.read_text(encoding="utf-8"))["limits"] if path.exists() else {"timezone": now.timezone}
    before = block.get(name) if now.enabled and now.on_limit == "stop" else None
    block.update({"enabled": True, "on_limit": "stop", name: f"{amount.normalize():f}"})
    fresh = path.with_name(path.name + ".new")
    fresh.write_text("limits: " + json.dumps(block, default=str) + "\n", encoding="utf-8")
    settings(fresh)
    os.chmod(fresh, 0o600)
    os.replace(fresh, path)
    return _amount(before), getattr(settings(path), name)


def _amount(value) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise SettingsError("потолок должен быть положительной суммой или null")
    try:
        amount = Decimal(value)
    except (InvalidOperation, ValueError):
        raise SettingsError("неверная сумма потолка") from None
    if not amount.is_finite() or amount <= 0:
        raise SettingsError("потолок должен быть конечной положительной суммой; отсутствие — null")
    return amount


def settings(source: Path | None = None) -> Settings:
    """Read the active profile; missing is disabled, broken is an explicit error."""
    source = source if source is not None else settings_path()
    try:
        text = source.read_text(encoding="utf-8")
    except FileNotFoundError:
        if source.is_symlink():
            raise SettingsError("файл настроек — ссылка на отсутствующий файл") from None
        return Settings()
    except (OSError, UnicodeError):
        raise SettingsError("файл настроек не прочитан") from None
    try:
        raw = yaml_data.loads(text)
    except yaml_data.DataError:
        raise SettingsError("файл настроек не разобран однозначно") from None
    if not isinstance(raw, dict) or set(raw) != {"limits"} or not isinstance(raw["limits"], dict):
        raise SettingsError("ожидается единственный раздел limits")
    block = raw["limits"]
    allowed = {"enabled", "per_day", "per_month", "per_task", "on_limit", "timezone", "free_local_route",
               "models", "max_price", "zdr"}
    if set(block) - allowed:
        raise SettingsError("обнаружены неподдерживаемые настройки потолков")
    enabled = block.get("enabled", False)
    if type(enabled) is not bool:
        raise SettingsError("enabled должен быть true или false")
    action = block.get("on_limit", "warn")
    if action not in ("warn", "stop"):
        raise SettingsError("поддерживаются только on_limit: warn и stop; остановка ещё не подключена")
    local = block.get("free_local_route")
    if local is not None:
        if not isinstance(local, dict) or set(local) != {"model", "chat_endpoint"}:
            raise SettingsError("для бесплатного маршрута нужны модель и точный локальный адрес Chat Completions")
        local = FreeLocalRoute(**local)
    models, price, zdr = block.get("models"), block.get("max_price"), block.get("zdr", True)
    if models is not None and (not isinstance(models, list) or not models or not all(isinstance(name, str) for name in models)):
        raise SettingsError("models — список моделей или null")
    if price is not None:
        if not isinstance(price, dict) or set(price) != {"prompt", "completion"}:
            raise SettingsError("max_price — цена входа prompt и ответа completion в долларах за миллион")
        price = (_amount(price["prompt"]), _amount(price["completion"]))
        if None in price:
            raise SettingsError("max_price — цена входа prompt и ответа completion в долларах за миллион")
    if type(zdr) is not bool:
        raise SettingsError("zdr должен быть true или false")
    return Settings(enabled, _amount(block.get("per_day")), _amount(block.get("per_month")), action,
                    _amount(block.get("per_task")), block.get("timezone", "UTC"), local,
                    None if models is None else tuple(models), price, zdr)


@dataclass(frozen=True)
class Window:
    scope: str
    start: datetime
    end: datetime
    limit: Decimal
    charged: Decimal
    estimated: Decimal
    calls: int
    unpriced: int
    reached: Decimal | None

    @property
    def observed(self) -> Decimal:
        return costs.total((self.charged, self.estimated))


def collect(*, config: Settings, now: datetime, zone: ZoneInfo,
            source: Path | None = None) -> tuple[Window, ...]:
    """Compare recorded costs with configured daily/monthly limits.

    A result below a threshold is not evidence of available budget: history
    and undelivered events are outside this ledger even with no NULL prices.
    """
    if now.utcoffset() is None:
        raise ValueError("Budget diagnostics require a timezone-aware moment")
    if not config.enabled:
        return ()
    moment = now.astimezone(zone)
    day = moment.date()
    month = day.replace(day=1)
    following_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    windows = ((DAY, day, day + timedelta(days=1), config.per_day),
               (MONTH, month, following_month, config.per_month))
    result = []
    for scope, first, after, limit in windows:
        if limit is None:
            continue
        start = datetime.combine(first, time(), tzinfo=zone)
        end = datetime.combine(after, time(), tzinfo=zone)
        lines = spend.collect(start, end, source)
        charged = costs.total(line.charged for line in lines)
        estimated = costs.total(line.estimated for line in lines)
        observed = costs.total((charged, estimated))
        # Avoid multiplying money under the caller's decimal precision.
        reached = [share for share in THRESHOLDS[scope]
                   if observed >= costs.fraction(limit, share)]
        result.append(Window(scope, start, end, limit, charged, estimated,
                             sum(line.calls for line in lines), sum(line.unpriced for line in lines),
                             max(reached, default=None)))
    return tuple(result)


def render(config: Settings, windows: tuple[Window, ...], *, transport_required: bool = False) -> str:
    if not config.enabled:
        return "Эгида: потолки расходов выключены."
    out = []
    for window in windows:
        label = window.start.date().isoformat() if window.scope == DAY else window.start.strftime("%Y-%m")
        name = "День" if window.scope == DAY else "Месяц"
        out.append(f"{name} {label}: известный счёт ${window.charged:f}, "
                   f"оценки ${window.estimated:f}; потолок ${window.limit:f}; "
                   f"вызовов {window.calls}, не оценено {window.unpriced}.")
        if window.reached is not None:
            percent = int(costs.fraction(window.reached, Decimal(100)))
            out.append(f"По записанным суммам достигнут порог {percent} %.")
        else:
            out.append("По записанным суммам пороги не достигнуты; доступный остаток не подтверждён.")
        if window.unpriced:
            out.append("Сумма неполна: стоимость части вызовов неизвестна.")
    if not windows:
        out.append("Потолки включены, но суммы за день и месяц не заданы.")
    if config.per_task is not None:
        out.append(f"Потолок задачи: ${config.per_task:f}; для просмотра её журнала укажите --task.")
    out.append("Покрытие: только события плагина; старые сессии и счёт поставщика не сверялись.")
    if config.on_limit == "warn":
        out.append("Режим warn: только отчёт, новые вызовы не блокируются.")
    elif transport_required:
        out.append("В профиле задан обязательный допуск перед отправкой через защищённый транспорт Гермеса.")
    else:
        out.append("Настроена остановка, но к штатным клиентам Hermes она ещё не подключена: новые вызовы не блокируются.")
    return "\n".join(out)


def render_task(balance) -> str:
    """A separate ledger for explicit callers; never claim native Hermes coverage."""
    if balance is None:
        return ("Журнал этой задачи не найден; доступный остаток неизвестен. "
                "Автоматическая привязка платных вызовов Hermes к бюджету задачи не подключена.")
    out = [f"Бюджет задачи: потолок ${balance.limit:f}, счёт ${balance.charged:f}, резерв ${balance.held:f}; "
           f"попыток {balance.attempts}, в работе {balance.in_flight}, без счёта {balance.unknown}."]
    if balance.closed:
        out.append("Бюджет задачи закрыт; подключённые к нему новые попытки отклоняются.")
    elif balance.remaining is None:
        out.append("Остаток недоступен: неизвестная цена или превышение резерва. Подключённые к бюджету новые попытки отклоняются.")
    else:
        out.append(f"Остаток по этому журналу: ${balance.remaining:f}.")
    out.append("Покрытие: только вызовы, явно подключённые к бюджету задачи; штатные клиенты Hermes пока не подключены.")
    return "\n".join(out)
