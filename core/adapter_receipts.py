"""Replay the adapter's monetary receipt into the spend view after a crash."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from . import openrouter_route, picture_route, spend, task_budget

MISSING = object()
# A receipt for an interrupted answer appears within seconds. A request refused
# before processing never gets one, and only then does its absence mean "free".
REFUSAL_GRACE = timedelta(seconds=60)
FRESH = timedelta(minutes=2)


def reconcile(ledger: task_budget.Ledger, *, recover: bool = False) -> None:
    # This runs only in the single budget adapter process. The admission ledger
    # commits first and remains authoritative if writing the spend view fails.
    known = ",".join("?" * len(openrouter_route.CONTRACTS))
    with ledger._write() as db:
        if recover:
            # Nobody can be asked about these later, so the whole hold counts as spent.
            db.execute("UPDATE attempts SET status='actual',actual=reserved WHERE status='reserved' AND id IN "
                       "(SELECT id FROM adapter_attempts WHERE contract=?)", (openrouter_route.NOUS,))
            db.execute("UPDATE attempts SET status='unknown' WHERE status='reserved' AND id IN "
                       f"(SELECT id FROM adapter_attempts WHERE contract IN ({known}))", openrouter_route.CONTRACTS)
        rows = db.execute(
            "SELECT a.id,a.role,a.actual,a.admitted_at,p.contract,p.model FROM attempts a JOIN adapter_attempts p ON a.id=p.id "
            f"WHERE p.contract IN ({known}, 'conflicting-receipt') AND p.reported=0 AND a.status<>'reserved'",
            openrouter_route.CONTRACTS,
        ).fetchall()
        for attempt, role, actual, admitted_at, contract, model in rows:
            spend.record(spend.Attempt(
                ident=attempt, at=datetime.fromisoformat(admitted_at).timestamp(),
                kind="api" if role == "main" else "auxiliary",
                task="" if role in {"main", "auxiliary"} else role,
                model=model or (picture_route.MODEL if role == picture_route.ROLE else openrouter_route.LEGACY.get(
                    contract, "openrouter")), provider="nous" if contract == openrouter_route.NOUS else "openrouter",
                charged=None if actual is None else Decimal(actual), billing_incomplete=actual is None,
            ), adapter_receipt=True)
            db.execute("UPDATE adapter_attempts SET reported=1 WHERE id=?", (attempt,))


def amount(payload, generation):
    """The charge stated by the provider for exactly this generation, or None."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or data.get("id") != generation or data.get("is_byok") is not False:
        return None
    charged = data.get("total_cost")
    if type(charged) not in (int, Decimal):
        return None
    charged = Decimal(charged)
    return charged if charged.is_finite() and charged >= 0 else None


async def collect(ledger: task_budget.Ledger, lookup, *, include_old: bool = True) -> int:
    """Settle interrupted attempts by receipt. Anything still unproven stays held."""
    now = datetime.now(timezone.utc)
    settled = 0
    for member, attempt, generation, refused, admitted in ledger.unpriced():
        age = now - admitted
        if not include_old and age > FRESH:
            continue
        charged = await lookup(generation)
        if charged is MISSING:
            if not refused or age < REFUSAL_GRACE:
                continue
            charged = Decimal(0)
        if charged is None:
            continue
        ledger.settle(member, attempt, charged)
        settled += 1
    if settled:
        reconcile(ledger)
    return settled
