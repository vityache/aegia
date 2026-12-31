"""Profile-owned accounting of observed attempts, never an enforcement gate.

Stock hooks expose tokens and optional structured billing (P3). A provider
receipt can also come from execution middleware. No prompts, responses, URLs or error
text enter this ledger. Monetary values use decimal strings, not SQL REAL.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ..safety import fail_open
from . import billing, costs, plans, spend_prices
from .profile import home
from .words import tr


def path() -> Path:
    return home() / "plugin-data" / "aegia" / "spend.sqlite3"


def _amount(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError("Invalid accounting amount")
    try:
        value = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Invalid accounting amount") from exc
    if not value.is_finite() or value < 0:
        raise ValueError("Invalid accounting amount")
    return value


@dataclass(frozen=True)
class Attempt:
    ident: str
    at: float
    kind: str
    session: str = ""
    task: str = ""
    model: str = ""
    provider: str = ""
    outcome: str = "ok"
    input_tokens: int | None = None
    output_tokens: int | None = None
    charged: Decimal | None = None
    estimated: Decimal | None = None
    task_id: str = ""
    turn_id: str = ""
    supplemental_estimated: Decimal | None = None
    billing_incomplete: bool = False
    final: bool = True


def record(attempt: Attempt, target: Path | None = None, *, adapter_receipt: bool = False) -> None:
    """Persist once per attempt; different retries remain separate rows."""
    if not attempt.ident:
        raise ValueError("Invalid accounting identity or timestamp")
    _moment(attempt.at)
    for amount in (attempt.charged, attempt.estimated, attempt.supplemental_estimated):
        _amount(amount)
    if type(attempt.final) is not bool or type(attempt.billing_incomplete) is not bool:
        raise ValueError("Invalid accounting completion flags")
    target = target or path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(target, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS attempts (
            ident TEXT PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL,
            session TEXT, task TEXT, model TEXT, provider TEXT, outcome TEXT,
            input_tokens INTEGER, output_tokens INTEGER, charged TEXT, estimated TEXT
        )""")
        # Keep old ledgers readable; serialize schema upgrades with writers.
        columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
        for name in ("task_id", "turn_id"):
            if name not in columns:
                db.execute(f"ALTER TABLE attempts ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
        if "supplemental_estimated" not in columns:
            db.execute("ALTER TABLE attempts ADD COLUMN supplemental_estimated TEXT")
        for name, default in (("billing_incomplete", 0), ("final", 1)):
            if name not in columns:
                db.execute(f"ALTER TABLE attempts ADD COLUMN {name} INTEGER NOT NULL DEFAULT {default}")
        if "final" not in columns:
            db.execute("UPDATE attempts SET final=0 WHERE outcome='streaming'")
        db.execute("CREATE INDEX IF NOT EXISTS attempts_at ON attempts(at)")
        amounts = tuple(None if value is None else str(value) for value in (
            attempt.charged, attempt.estimated, attempt.supplemental_estimated))
        existing = db.execute("SELECT final,charged,estimated,supplemental_estimated,billing_incomplete,"
                              "kind,task,model,provider "
                              "FROM attempts WHERE ident=?", (attempt.ident,)).fetchone()
        if existing is not None:
            if existing[0] not in (0, 1) or existing[4] not in (0, 1):
                raise ValueError("Invalid accounting completion state")
            if existing[0] and attempt.final:
                old = tuple(_amount(value) for value in existing[1:4]) + (bool(existing[4]),)
                new = tuple(_amount(value) for value in amounts) + (attempt.billing_incomplete,)
                if (adapter_receipt and old == (None, None, None, True)
                        and new[0] is not None and new[1:] == (None, None, False)
                        and existing[5:] == (attempt.kind, attempt.task, attempt.model, attempt.provider)):
                    # Preserve the older adapter's recorded start time for this same physical UUID.
                    db.execute("UPDATE attempts SET charged=?,billing_incomplete=0 WHERE ident=?",
                               (amounts[0], attempt.ident))
                    return
                if old != new:
                    raise ValueError("Conflicting final accounting delivery")
            if existing[0] or not attempt.final:
                return
            db.execute("""UPDATE attempts SET at=?,outcome=?,model=?,provider=?,input_tokens=?,output_tokens=?,
                charged=?,estimated=?,supplemental_estimated=?,billing_incomplete=?,final=1 WHERE ident=?""",
                       (attempt.at, attempt.outcome, attempt.model, attempt.provider,
                        attempt.input_tokens, attempt.output_tokens, *amounts, int(attempt.billing_incomplete), attempt.ident))
            return
        db.execute("""INSERT OR IGNORE INTO attempts
            (ident,at,kind,session,task,model,provider,outcome,input_tokens,output_tokens,charged,estimated,task_id,turn_id,
             supplemental_estimated,billing_incomplete,final)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            attempt.ident, attempt.at, attempt.kind, attempt.session, attempt.task,
            attempt.model, attempt.provider, attempt.outcome,
            attempt.input_tokens, attempt.output_tokens,
            None if attempt.charged is None else str(attempt.charged),
            None if attempt.estimated is None else str(attempt.estimated),
            attempt.task_id, attempt.turn_id,
            amounts[2], int(attempt.billing_incomplete), int(attempt.final),
        ))


def _moment(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Missing accounting timestamp")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("Invalid accounting timestamp")
    return result


def _tokens(usage: Mapping, key: str) -> int | None:
    value = usage.get(key)
    return value if type(value) is int and value >= 0 else None


def _observe(kind: str, payload: Mapping[str, Any]) -> None:
    local_attachment = False
    if kind == "auxiliary" and payload.get("aux_task") == "aegia_attachment_vision":
        from .pilot import config
        from .pilot_media import local_route

        route = local_route(config())
        local_attachment = bool(route and payload.get("model") == route[0] and
                                str(payload.get("base_url") or "").rstrip("/") == route[1])
    if os.environ.get("AEGIA_BUDGET_SOURCE") in ("adapter", "ionstream") and not local_attachment:
        # The adapter writes physical attempts; observations would count them twice.
        return
    started = _moment(payload.get("started_at"))
    ended = _moment(payload.get("ended_at"))
    if ended < started:
        raise ValueError("Accounting attempt ended before it started")
    request_id = payload.get("api_request_id")
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("Missing accounting request id")
    usage = payload.get("usage")
    usage = usage if isinstance(usage, Mapping) else {}
    final = payload.get("final", not payload.get("streaming", False) or bool(payload.get("error_type")))
    if type(final) is not bool:
        raise ValueError("Invalid accounting completion flag")
    try:
        amounts = billing.parse(payload.get("billing"), usage=usage, final=final)
    except billing.BillingError:
        amounts = billing.Amounts(incomplete=True)
    provider = str(payload.get("provider") or "")
    model = str(payload.get("response_model") or payload.get("model") or "")
    receipt = spend_prices.receipt(payload, usage)
    if local_attachment:
        # Loopback inference has no provider bill; the catalog omits local compute.
        amounts = billing.Amounts(estimated=Decimal(0))
    elif plan := plans.current():
        # The plan pays: the catalog's price for a token would be an invented sum.
        provider, amounts = plan.name, billing.Amounts(estimated=Decimal(0))
    elif payload.get("billing") is None and final and not payload.get("error_type") and kind != "api_error":
        if receipt is not None:
            amounts = receipt
        else:
            estimate = spend_prices.catalog_estimate(provider, model, usage)
            amounts = billing.Amounts(estimated=estimate)
    # retry_count distinguishes auxiliary attempts sharing one logical id.
    identity = json.dumps([kind, payload.get("session_id", ""), request_id,
                           started, payload.get("retry_count", 0)], ensure_ascii=False)
    ident = hashlib.sha256(identity.encode()).hexdigest()
    record(Attempt(
        ident=ident, at=ended, kind=kind,
        session=str(payload.get("session_id") or ""),
        task=str(payload.get("aux_task") or ""),
        model=model, provider=provider,
        outcome=("fail" if kind == "api_error" or payload.get("error_type")
                 else "streaming" if payload.get("streaming") and not final else "ok"),
        input_tokens=_tokens(usage, "prompt_tokens"),
        output_tokens=_tokens(usage, "output_tokens"),
        task_id=str(payload.get("task_id") or ""),
        turn_id=str(payload.get("turn_id") or ""),
        charged=amounts.charged, estimated=amounts.estimated,
        supplemental_estimated=amounts.supplemental_estimated,
        billing_incomplete=amounts.incomplete, final=final,
    ))


@fail_open
def post_api_request(**kwargs: Any) -> None:
    _observe("api", kwargs)


@fail_open
def api_request_error(**kwargs: Any) -> None:
    _observe("api_error", kwargs)


@fail_open
def post_auxiliary_call(**kwargs: Any) -> None:
    _observe("auxiliary", kwargs)


@fail_open
def post_auxiliary_stream_end(**kwargs: Any) -> None:
    _observe("auxiliary", kwargs)


@dataclass(frozen=True)
class Line:
    kind: str
    task: str
    provider: str
    model: str
    calls: int
    unpriced: int
    failed: int
    charged: Decimal
    estimated: Decimal
    has_charged: bool = False
    has_estimated: bool = False


def collect(start: datetime, end: datetime, source: Path | None = None) -> tuple[Line, ...]:
    """Read a half-open window by call time; never create a missing ledger."""
    if start.utcoffset() is None or end.utcoffset() is None or end <= start:
        raise ValueError("An ordered timezone-aware accounting window is required")
    source = source or path()
    try:
        source.stat()
    except FileNotFoundError:
        if source.is_symlink():
            raise OSError("Accounting ledger is a dangling symlink")
        return ()
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
        extra = ",".join(name if name in columns else default for name, default in (
            ("supplemental_estimated", "NULL"), ("billing_incomplete", "0"), ("final", "1")))
        rows = db.execute(f"""SELECT kind,task,provider,model,outcome,charged,estimated,{extra}
            FROM attempts WHERE at >= ? AND at < ? ORDER BY at,ident""",
            (start.timestamp(), end.timestamp())).fetchall()
    buckets = {}
    for kind, task, provider, model, outcome, raw_charged, raw_estimated, raw_extra, incomplete, final in rows:
        charged, estimated = _amount(raw_charged), _amount(raw_estimated)
        extra_cost = _amount(raw_extra)
        if incomplete not in (0, 1) or final not in (0, 1):
            raise ValueError("Invalid accounting completion state")
        counts = buckets.setdefault((kind, task, provider, model), [0, 0, 0, [], []])
        counts[0] += 1
        counts[2] += outcome == "fail"
        if charged is not None:
            counts[3].append(charged)
        elif estimated is not None:
            counts[4].append(estimated)
        if (charged is None and estimated is None) or incomplete or not final:
            counts[1] += 1
        if extra_cost is not None:
            counts[4].append(extra_cost)
    return tuple(Line(*key, *value[:3], costs.total(value[3]), costs.total(value[4]),
                      bool(value[3]), bool(value[4]))
                 for key, value in sorted(buckets.items()))


def render(lines: tuple[Line, ...]) -> str:
    if not lines:
        return tr("За выбранный период записанных вызовов нет.")
    out = [tr("API и модель | Роль | Вызовы | Списано поставщиком | Оценка по каталогу | Не оценено")]
    for line in lines:
        role = {"aegia_reviewer": "рецензор", "background_review": "фоновая рецензия",
                "curator": "куратор", "picture": "картинки", "strong": "сильная модель", "фоновый вызов": "фоновый вызов (роль неизвестна)"}.get(
                    line.task, line.task or ("фоновый вызов (роль неизвестна)" if line.kind == "auxiliary"
                                             else "основная модель"))
        api = f"{line.provider or tr('поставщик не указан')} / {line.model or tr('модель не указана')}"
        # A zero total in an unpriced group must not look like a receipt.
        charged_text = f"${line.charged:f}" if line.has_charged or line.charged else "—"
        estimated_text = f"${line.estimated:f}" if line.has_estimated or line.estimated else "—"
        failed = tr(" ({count} с ошибкой)", count=line.failed) if line.failed else ""
        out.append(f"{api} | {tr(role)} | {line.calls}{failed} | {charged_text} | {estimated_text} | "
                   + tr("не оценено {count}", count=line.unpriced))
    charged = costs.total(line.charged for line in lines)
    estimated = costs.total(line.estimated for line in lines)
    unknown = sum(line.unpriced for line in lines)
    calls = sum(line.calls for line in lines)
    if unknown == calls and not charged and not estimated:
        out.append(tr("Стоимость всех записанных вызовов неизвестна."))
    if unknown:
        out.append(tr("Сумма неполна. Не оценено вызовов {count}.", count=unknown))
    charged_text = f"${charged:f}" if any(line.has_charged or line.charged for line in lines) else "—"
    estimated_text = f"${estimated:f}" if any(line.has_estimated or line.estimated for line in lines) else "—"
    out.append(f"{tr('Итого')} | | {calls} | {charged_text} | {estimated_text} | {unknown}")
    return "\n".join(out)


def _period(period: str, day: date, zone) -> tuple[datetime, datetime]:
    first = day.replace(day=1) if period == "month" else day
    following = (first + timedelta(days=31)).replace(day=1) if period == "month" else day + timedelta(days=1)
    return datetime.combine(first, time(), tzinfo=zone), datetime.combine(following, time(), tzinfo=zone)


def _dollars(amount: Decimal) -> str:
    """Short enough to say aloud, and a small sum never turns into nothing."""
    if not amount:
        return "$0"
    return f"${amount:.2f}" if amount >= Decimal("0.1") else "<$0.0001" if amount < Decimal("0.0001") else f"${amount:.4f}".rstrip("0")


def brief(now: datetime | None = None) -> dict:
    """What the model may tell the owner: sums alone, by the same ledger as the report. Nothing is guessed."""
    from zoneinfo import ZoneInfo

    from . import limits

    config = limits.settings()
    zone = ZoneInfo(config.timezone)
    day = (now or datetime.now(zone)).astimezone(zone).date()
    result = {"date": day.isoformat(), "timezone": zone.key}
    for period, ceiling in (("day", config.per_day), ("month", config.per_month)):
        lines = collect(*_period(period, day, zone))
        total = costs.total(line.charged + line.estimated for line in lines)
        requests, unknown = sum(line.calls for line in lines), sum(line.unpriced for line in lines)
        roles = {}
        for line in lines:
            name = NAMES.get(line.task, line.task or ("other background calls" if line.kind == "auxiliary" else "the ordinary model"))
            roles[name] = roles.get(name, Decimal(0)) + line.charged + line.estimated
        result[period] = {
            "spent": "unknown" if unknown == requests and requests else _dollars(total), "requests": requests,
            **({"requests_without_a_known_price": unknown} if unknown else {}),
            "for_what": {name: _dollars(sum_) for name, sum_ in sorted(roles.items(), key=lambda row: -row[1]) if sum_},
            **({"ceiling": f"${ceiling.normalize():f}", "stops_there": config.on_limit == "stop"} if config.enabled and ceiling else {})}
    return result


NAMES = {"aegia_reviewer": "the second reviewer", "approval": "checking commands", "background_review": "learning after a conversation",
         "curator": "tidying skills", "picture": "pictures", "strong": "the strong model", "title_generation": "names of conversations",
         "compression": "shortening a long conversation", "vision": "looking at pictures", "voice_chat": "voice chat"}


def report(period: str, day: date | None = None, zone=None) -> str:
    from zoneinfo import ZoneInfo

    from . import limits

    zone = zone or ZoneInfo(limits.settings().timezone)
    day = day or datetime.now(zone).date()
    label = f"{day:%Y-%m}" if period == "month" else day.isoformat()
    start, end = _period(period, day, zone)
    return tr("Расходы Эгиды за {label} ({zone})", label=label, zone=zone.key) + "\n" + render(collect(start, end))
