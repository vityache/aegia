"""Calendar ceilings for explicit Ledger callers, in the task transaction.

Invoices belong to the calendar of admission. Unfinished reservations carry
forward across midnight until a trustworthy receipt or proof of no handoff.
This ledger has no claim to cover the separate spend observer's history.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
import sqlite3
from zoneinfo import ZoneInfo

from . import costs, strong
from .limits import Settings
from .task_budget import BudgetDenied, BudgetError, Ledger
from .words import tr


@dataclass(frozen=True)
class Balance:
    scope: str
    start: datetime
    end: datetime
    zone: str
    limit: Decimal
    charged: Decimal
    held: Decimal
    unknown: int
    overrun: bool
    untracked: bool
    bounded_unknown: int = 0

    @property
    def remaining(self) -> Decimal | None:
        committed = costs.total((self.charged, self.held))
        if self.unknown != self.bounded_unknown or self.overrun or self.untracked or committed > self.limit:
            return None
        return costs.difference(self.limit, committed)


def enabled(config: Settings) -> bool:
    return (config.enabled and config.on_limit == "stop"
            and (config.per_day is not None or config.per_month is not None))


def _moment(raw: str) -> datetime:
    try:
        value = datetime.fromisoformat(raw)
        if value.utcoffset() is None:
            raise ValueError
        return value.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise BudgetError("invalid_admission_time") from None


def _rows(db: sqlite3.Connection, zone: str, role: str | None = None):
    # Read old schemas without altering them. Undated nonzero spending blocks
    # admission; assigning a migration-time date would manufacture coverage.
    columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    at = "a.admitted_at" if "admitted_at" in columns else "NULL"
    contract = "p.contract" if "adapter_attempts" in tables else "NULL"
    adapter = " LEFT JOIN adapter_attempts p ON p.id=a.id" if "adapter_attempts" in tables else ""
    rows = db.execute(f"SELECT a.reserved,a.actual,a.status,{at},{contract} FROM attempts a{adapter} WHERE ? IS NULL OR a.role=?",
                      (role, role)).fetchall()
    Ledger._usage([row[:3] for row in rows])
    policy = db.execute("SELECT timezone FROM calendar_policy WHERE id=1").fetchone() if "calendar_policy" in tables else None
    if policy is not None and policy[0] != zone:
        raise BudgetDenied("calendar_timezone_changed")
    return [(reserved, actual, status, None if at is None else _moment(at), contract)
            for reserved, actual, status, at, contract in rows]


def collect(db: sqlite3.Connection, config: Settings, now: datetime, role: str | None = None) -> tuple[Balance, ...]:
    if not enabled(config):
        return ()
    if now.utcoffset() is None:
        raise BudgetError("invalid_admission_time")
    zone = ZoneInfo(config.timezone)
    day = now.astimezone(zone).date()
    month = day.replace(day=1)
    following = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    rows = _rows(db, config.timezone, role)
    result = []
    for scope, first, after, cap in (("day", day, day + timedelta(days=1), config.per_day),
                                   ("month", month, following, config.per_month)):
        if cap is None:
            continue
        start = datetime.combine(first, time(), tzinfo=zone)
        end = datetime.combine(after, time(), tzinfo=zone)
        # Compare instants in UTC (including both sides of a DST fold).
        first_utc = start.astimezone(timezone.utc)
        from .openrouter_route import CONTRACTS
        selected, untracked, bounded_unknown = [], False, 0
        for reserved, actual, status, at, contract in rows:
            amounts = (reserved, actual, status)
            if at is None:
                charged, held = Ledger._usage([amounts])
                untracked |= bool(charged or held or status in {"reserved", "unknown"})
            # Carry outstanding calls from all windows, also during clock rollback.
            if status in {"reserved", "unknown"} or (at is not None and at >= first_utc):
                # Future-dated invoices are conservative commitments too.
                selected.append(amounts)
                # Each of these contracts reserves the most its request can cost.
                bounded_unknown += status == "unknown" and at is not None and contract in CONTRACTS
        charged, held = Ledger._usage(selected)
        result.append(Balance(scope, start, end, config.timezone, cap, charged, held,
                              sum(row[2] == "unknown" for row in selected),
                              any(row[2] == "overrun" for row in selected), untracked, bounded_unknown))
    return tuple(result)


def admit(db: sqlite3.Connection, config: Settings, now: datetime, upper: Decimal, role: str = "main") -> None:
    for balance in collect(db, config, now):
        if balance.remaining is None:
            raise BudgetDenied("calendar_remaining_unknown")
        if upper > balance.remaining:
            raise BudgetDenied("calendar_" + balance.scope + "_limit")
    if role == strong.ROLE:
        chosen = strong.settings()
        if chosen is None:
            raise BudgetDenied("strong_not_chosen")
        for balance in collect(db, config, now, role):
            if costs.total((balance.charged, balance.held, upper)) > balance.limit * chosen.share:
                raise BudgetDenied("strong_share")
    if enabled(config):
        # Persist in the same transaction as the first admitted reservation.
        db.execute("INSERT OR IGNORE INTO calendar_policy VALUES (1, ?)", (config.timezone,))


def render(balances: tuple[Balance, ...] | None, *, transport_required: bool = False) -> str:
    stock_status = tr("Штатные клиенты Hermes к этим воротам пока не подключены.")
    if balances is None:
        missing = tr("Журнал календарного резерва не найден; остаток неизвестен.")
        return missing if transport_required else f"{missing} {stock_status}"
    if not balances:
        return ""
    if transport_required:
        out = [tr("Календарный резерв учитывает попытки, учтённые при допуске. Суммы журнала наблюдений показаны отдельно.")]
    else:
        out = [tr("Календарный резерв: только явно подключённые попытки; с журналом наблюдений суммы не складываются.")]
    for balance in balances:
        name = tr("День") if balance.scope == "day" else tr("Месяц")
        out.append(tr("{name} с {start} ({zone}). Потолок ${limit}, подтверждено ${charged}, удержано ${held}.",
                      name=name, start=balance.start.date(), zone=balance.zone, limit=f"{balance.limit:f}",
                      charged=f"{balance.charged:f}", held=f"{balance.held:f}"))
        if balance.remaining is None:
            out.append(tr("Календарный остаток неизвестен: новые подключённые попытки отклоняются."))
        elif transport_required:
            out.append(tr("Гарантированно доступно ${amount}.", amount=f"{balance.remaining:f}"))
        else:
            out.append(tr("Календарный остаток по этому журналу: ${amount}.", amount=f"{balance.remaining:f}"))
    if not transport_required:
        out.append(stock_status)
    return "\n".join(out)
