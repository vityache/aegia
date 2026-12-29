"""Profile-owned task reservations, with explicit membership and attempt IDs.

This gates explicit callers and the optional P4 consumer on the isolated stand.
Stock Hermes provider clients do not use it yet. Never infer a task from an opaque
session key, create budgets from tool arguments, or refund unfinished calls.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import re
import sqlite3
from typing import Any

from . import costs
from .profile import home

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}")


class BudgetError(ValueError):
    """Constant machine-readable reason; no private identifiers or money text."""


class BudgetDenied(BudgetError):
    """The physical attempt must not start."""


class ProviderAttemptFailed(RuntimeError):
    """Provider failure without its potentially sensitive exception text."""


def path() -> Path:
    return home() / "plugin-data" / "aegia" / "task-budgets.sqlite3"


def _ident(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise BudgetError("invalid_identity")
    return value


def _money(value: Decimal, *, positive: bool = False) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0 or (positive and value == 0):
        raise BudgetError("invalid_amount")
    return value


def _stored(value: str) -> Decimal:
    try:
        return _money(Decimal(value))
    except (ValueError, ArithmeticError, TypeError):
        raise BudgetError("invalid_ledger_amount") from None


@dataclass(frozen=True)
class Balance:
    root: str
    limit: Decimal
    charged: Decimal
    held: Decimal
    attempts: int
    in_flight: int
    unknown: int
    overrun: bool
    closed: bool

    @property
    def committed(self) -> Decimal:
        return costs.total((self.charged, self.held))

    @property
    def remaining(self) -> Decimal | None:
        if self.unknown or self.overrun or self.closed or self.committed > self.limit:
            return None
        return costs.difference(self.limit, self.committed)


class Ledger:
    @property
    def owner(self) -> Path:
        return self._settings_path.parent

    def __init__(self, source: Path | None = None):
        # Bind the owner's profile now. An explicitly passed ledger keeps
        # that owner even if a child runs under a different profile scope.
        self.path = source if source is not None else path()
        self._settings_path = home() / "limits.yaml"

    @contextmanager
    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS tasks (root TEXT PRIMARY KEY, "
                           "cap TEXT NOT NULL, closed INTEGER NOT NULL CHECK(closed IN (0,1)))")
                db.execute("CREATE TABLE IF NOT EXISTS members (member TEXT PRIMARY KEY, "
                           "root TEXT NOT NULL REFERENCES tasks(root))")
                db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, "
                           "root TEXT NOT NULL REFERENCES tasks(root), member TEXT NOT NULL REFERENCES members(member), "
                           "role TEXT NOT NULL, reserved TEXT NOT NULL, actual TEXT, "
                           "status TEXT NOT NULL CHECK(status IN ('reserved','actual','unknown','overrun')))")
                db.execute("CREATE INDEX IF NOT EXISTS attempts_root ON attempts(root)")
                columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
                if "admitted_at" not in columns:
                    # Existing attempts have no trustworthy timestamp. Calendar
                    # gates treat nonzero legacy spending as unknown coverage.
                    db.execute("ALTER TABLE attempts ADD COLUMN admitted_at TEXT")
                db.execute("CREATE TABLE IF NOT EXISTS calendar_policy "
                           "(id INTEGER PRIMARY KEY CHECK(id=1), timezone TEXT NOT NULL)")
                db.execute("CREATE TABLE IF NOT EXISTS adapter_attempts "
                           "(id TEXT PRIMARY KEY REFERENCES attempts(id), contract TEXT NOT NULL, "
                           "reported INTEGER NOT NULL DEFAULT 0 CHECK(reported IN (0,1)), "
                           "generation TEXT, refused INTEGER NOT NULL DEFAULT 0, model TEXT)")
                columns = {row[1] for row in db.execute("PRAGMA table_info(adapter_attempts)")}
                if "generation" not in columns:
                    db.execute("ALTER TABLE adapter_attempts ADD COLUMN generation TEXT")
                if "refused" not in columns:
                    db.execute("ALTER TABLE adapter_attempts ADD COLUMN refused INTEGER NOT NULL DEFAULT 0")
                if "model" not in columns:
                    db.execute("ALTER TABLE adapter_attempts ADD COLUMN model TEXT")
                yield db
        finally:
            db.close()

    @staticmethod
    def _root(db, member: str) -> str:
        row = db.execute("SELECT root FROM members WHERE member=?", (member,)).fetchone()
        if row is None:
            raise BudgetDenied("task_unbound")
        return row[0]

    @staticmethod
    def _usage(rows):
        """Validate persisted money and states before either kind of admission."""
        charged, held = [], []
        for reserved, actual, status in rows:
            reservation = _stored(reserved)
            if status in {"reserved", "unknown"} and actual is None:
                held.append(reservation)
            elif status in {"actual", "overrun"} and actual is not None:
                invoice = _stored(actual)
                if (status == "overrun") != (invoice > reservation):
                    raise BudgetError("invalid_ledger_status")
                charged.append(invoice)
            else:
                raise BudgetError("invalid_ledger_status")
        return costs.total(charged), costs.total(held)

    @staticmethod
    def _balance(db, root: str) -> Balance:
        task = db.execute("SELECT cap,closed FROM tasks WHERE root=?", (root,)).fetchone()
        if task is None:
            raise BudgetError("task_missing")
        cap = _stored(task[0])
        _money(cap, positive=True)
        rows = db.execute("SELECT reserved,actual,status FROM attempts WHERE root=?", (root,)).fetchall()
        charged, held = Ledger._usage(rows)
        if task[1] not in (0, 1):
            raise BudgetError("invalid_task_status")
        return Balance(root, cap, charged, held, len(rows),
                       sum(status == "reserved" for _, _, status in rows),
                       sum(status == "unknown" for _, _, status in rows),
                       any(status == "overrun" for _, _, status in rows), bool(task[1]))

    def start(self, root: str, limit: Decimal | None = None) -> Balance:
        """Trusted orchestration only. Existing tasks cannot gain a fresh cap."""
        _ident(root)
        if limit is None:
            from .limits import settings
            config = settings(self._settings_path)
            if not config.enabled or config.per_task is None or config.on_limit != "stop":
                raise BudgetDenied("task_budget_not_configured")
            limit = config.per_task
        _money(limit, positive=True)
        with self._write() as db:
            task = db.execute("SELECT cap,closed FROM tasks WHERE root=?", (root,)).fetchone()
            if task is not None:
                if _stored(task[0]) != limit or task[1]:
                    raise BudgetError("task_cannot_restart_or_change_cap")
                return self._balance(db, root)
            if db.execute("SELECT 1 FROM members WHERE member=?", (root,)).fetchone():
                raise BudgetError("member_cannot_become_root")
            db.execute("INSERT INTO tasks VALUES (?, ?, 0)", (root, str(limit)))
            db.execute("INSERT INTO members VALUES (?, ?)", (root, root))
            return self._balance(db, root)

    def attach(self, parent: str, child: str) -> str:
        """Nested children inherit the same root; no implicit or cross-task rebinding."""
        _ident(parent), _ident(child)
        with self._write() as db:
            root = self._root(db, parent)
            if self._balance(db, root).closed:
                raise BudgetDenied("task_closed")
            existing = db.execute("SELECT root FROM members WHERE member=?", (child,)).fetchone()
            if existing:
                if existing[0] != root:
                    raise BudgetError("member_already_bound")
                return root
            db.execute("INSERT INTO members VALUES (?, ?)", (child, root))
            return root

    def reserve(self, member: str, attempt: str, upper: Decimal | None, *, role: str = "main",
                calendar_required: bool = False,
                adapter_contract: str | None = None, model: str | None = None) -> str:
        _ident(member), _ident(attempt), _ident(role)
        if upper is None:
            raise BudgetDenied("price_unknown")
        _money(upper)
        with self._write() as db:
            root = self._root(db, member)
            balance = self._balance(db, root)
            if balance.closed:
                raise BudgetDenied("task_closed")
            if balance.remaining is None:
                raise BudgetDenied("remaining_unknown")
            if db.execute("SELECT 1 FROM attempts WHERE id=?", (attempt,)).fetchone():
                raise BudgetDenied("attempt_already_admitted")
            if not calendar_required and upper > balance.remaining:
                raise BudgetDenied("task_limit")
            from . import calendar_budget, limits
            config = limits.settings(self._settings_path)
            if calendar_required and not calendar_budget.enabled(config):
                raise BudgetDenied("calendar_policy_required")
            now = datetime.now(timezone.utc)
            calendar_budget.admit(db, config, now, upper, role)
            if upper > balance.remaining:
                raise BudgetDenied("task_limit")
            db.execute("INSERT INTO attempts (id,root,member,role,reserved,actual,status,admitted_at) "
                       "VALUES (?, ?, ?, ?, ?, NULL, 'reserved', ?)",
                       (attempt, root, member, role, str(upper), now.isoformat()))
            if adapter_contract is not None:
                from .openrouter_route import CONTRACTS
                if adapter_contract not in CONTRACTS or not calendar_required:
                    raise BudgetDenied("invalid_adapter_contract")
                db.execute("INSERT INTO adapter_attempts (id,contract,model) VALUES (?,?,?)",
                           (attempt, adapter_contract, model))
            return root

    def settle(self, member: str, attempt: str, charged: Decimal | None, *,
               invalidate_adapter_contract: bool = False) -> Balance:
        _ident(member), _ident(attempt)
        if charged is not None:
            _money(charged)
        with self._write() as db:
            root = self._root(db, member)
            row = db.execute("SELECT member,reserved,actual,status FROM attempts WHERE id=? AND root=?",
                             (attempt, root)).fetchone()
            if row is None or row[0] != member:
                raise BudgetError("attempt_not_owned")
            self._balance(db, root)  # Validate persisted amounts before changing anything.
            _, reserved, actual, status = row
            if status in {"actual", "overrun"}:
                if charged is None or _stored(actual) != charged:
                    raise BudgetError("conflicting_invoice")
                return self._balance(db, root)
            state = "unknown" if charged is None else "overrun" if charged > _stored(reserved) else "actual"
            db.execute("UPDATE attempts SET actual=?,status=? WHERE id=?",
                       (None if charged is None else str(charged), state, attempt))
            db.execute("UPDATE adapter_attempts SET reported=0, contract=CASE WHEN ? "
                       "THEN 'conflicting-receipt' ELSE contract END WHERE id=?",
                       (invalidate_adapter_contract, attempt))
            return self._balance(db, root)

    def note_generation(self, attempt: str, generation: str, *, refused: bool = False) -> None:
        """Remember the provider's receipt number, so an interrupted answer can still be priced."""
        _ident(attempt), _ident(generation)
        with self._write() as db:
            db.execute("UPDATE adapter_attempts SET generation=?,refused=? WHERE id=?",
                       (generation, int(refused), attempt))

    def unpriced(self) -> list[tuple[str, str, str, bool, datetime]]:
        """Finished attempts without a charge whose receipt can still be requested."""
        with self._write() as db:
            rows = db.execute(
                "SELECT a.member,a.id,p.generation,p.refused,a.admitted_at FROM attempts a "
                "JOIN adapter_attempts p ON p.id=a.id WHERE a.status='unknown' "
                "AND p.generation IS NOT NULL AND p.contract<>'conflicting-receipt'").fetchall()
        return [(member, ident, generation, bool(refused), datetime.fromisoformat(at))
                for member, ident, generation, refused, at in rows]

    def cancel_unstarted(self, member: str, attempt: str) -> Balance:
        """Trusted proof of no transport handoff, including before a late reserve.

        A zero-expense tombstone uses the existing schema so every writer sees
        the ID as consumed. Dispatched/unknown or positive invoices never refund.
        """
        _ident(member), _ident(attempt)
        with self._write() as db:
            root = self._root(db, member)
            self._balance(db, root)
            row = db.execute("SELECT root,member,status,actual FROM attempts WHERE id=?", (attempt,)).fetchone()
            if row is None:
                db.execute("INSERT INTO attempts (id,root,member,role,reserved,actual,status) "
                           "VALUES (?, ?, ?, 'cancelled', '0', '0', 'actual')",
                           (attempt, root, member))
            elif row[:2] != (root, member):
                raise BudgetError("attempt_not_owned")
            elif row[2] == "reserved":
                db.execute("UPDATE attempts SET actual='0',status='actual' WHERE id=?", (attempt,))
            elif row[2] != "actual" or _stored(row[3]) != 0:
                raise BudgetError("cannot_cancel_dispatched_attempt")
            return self._balance(db, root)

    def close(self, member: str) -> Balance:
        _ident(member)
        with self._write() as db:
            root = self._root(db, member)
            if member != root:
                raise BudgetError("only_root_can_close")
            db.execute("UPDATE tasks SET closed=1 WHERE root=?", (root,))
            return self._balance(db, root)

    def inspect(self, member: str) -> Balance | None:
        """Read-only; missing coverage never becomes a fresh available budget."""
        _ident(member)
        try:
            self.path.stat()
        except FileNotFoundError:
            if self.path.is_symlink():
                raise BudgetError("ledger_dangling_link") from None
            return None
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            with db:
                # Both SELECTs see the same snapshot while another process settles.
                db.execute("BEGIN")
                known = db.execute("SELECT root FROM members WHERE member=?", (member,)).fetchone()
                return None if known is None else self._balance(db, known[0])
        finally:
            db.close()

    def periods(self):
        """Read calendar reservations across all tasks, without migration or writes.

        None means missing ledger coverage; an empty tuple means no strict
        calendar ceilings are configured. This is not the spend event journal.
        """
        from . import calendar_budget, limits
        config = limits.settings(self._settings_path)
        if not calendar_budget.enabled(config):
            return ()
        try:
            self.path.stat()
        except FileNotFoundError:
            if self.path.is_symlink():
                raise BudgetError("ledger_dangling_link") from None
            return None
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            with db:
                db.execute("BEGIN")
                return calendar_budget.collect(db, config, datetime.now(timezone.utc))
        finally:
            db.close()

    def run_attempt(self, member: str, attempt: str, upper: Decimal | None, *, call: Callable[[], Any],
                    invoice: Callable[[Any], Decimal | None], role: str = "main") -> Any:
        """One explicitly supplied physical attempt; no discovery, retry or fallback.

        Deliver an already bought answer even if its invoice is unavailable;
        the UNKNOWN state prevents any new attempt on this task. The invoice
        callback must supply a credible amount (including BYOK), not an estimate.
        """
        self.reserve(member, attempt, upper, role=role)
        try:
            response = call()
        except BaseException as exc:
            self.settle(member, attempt, None)
            if not isinstance(exc, Exception):
                raise
            raise ProviderAttemptFailed("provider_attempt_failed") from None
        try:
            charged = invoice(response)
            if charged is not None:
                _money(charged)
        except Exception:
            charged = None
        self.settle(member, attempt, charged)
        return response
