"""Owner selection and durable action claims, without prompts or dialog history."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import sqlite3
from time import time
from uuid import uuid4


@dataclass(frozen=True)
class Binding:
    project: str
    dialog: str | None
    active: bool
    revision: str
    executor: str
    target: str | None


class Store:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def write(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS binding (owner TEXT PRIMARY KEY, project TEXT, "
                       "thread TEXT, mode INTEGER NOT NULL, revision TEXT NOT NULL, "
                       "executor TEXT NOT NULL, target TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS actions (owner TEXT, update_id TEXT, verb TEXT, "
                       "thread TEXT, turn TEXT, state TEXT NOT NULL, executor TEXT NOT NULL, "
                       "PRIMARY KEY(owner, update_id))")
            db.execute("CREATE TABLE IF NOT EXISTS deferred (owner TEXT PRIMARY KEY, update_id TEXT NOT NULL, "
                       "instruction TEXT NOT NULL, executor TEXT, project TEXT, dialog TEXT, expires REAL NOT NULL)")
            for table in ("binding", "actions"):
                columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                if "executor" not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN executor TEXT NOT NULL DEFAULT 'codex-desktop'")
                if table == "binding" and "target" not in columns:
                    db.execute("ALTER TABLE binding ADD COLUMN target TEXT")
            yield db

    @staticmethod
    def _binding(db, owner):
        row = db.execute("SELECT project,thread,mode,revision,executor,target FROM binding WHERE owner=?",
                         (owner,)).fetchone()
        return Binding(*row) if row else None

    def binding(self, owner):
        with self.write() as db:
            return self._binding(db, owner)

    def choose(self, owner, executor, target, project, dialog, active, expected):
        with self.write() as db:
            if self._binding(db, owner) != expected:
                return False
            db.execute("INSERT OR REPLACE INTO binding (owner,project,thread,mode,revision,executor,target) "
                       "VALUES (?,?,?,?,?,?,?)", (owner, project, dialog, active, uuid4().hex, executor, target))
            return True

    def claim(self, owner, update, verb, binding, turn):
        with self.write() as db:
            if db.execute("SELECT 1 FROM actions WHERE owner=? AND update_id=?", (owner, update)).fetchone():
                return "repeat"
            if self._binding(db, owner) != binding:
                return "stale"
            dialog = None if verb == "new" else binding.dialog
            if db.execute("SELECT 1 FROM actions WHERE owner=? AND executor=? AND thread IS ? "
                          "AND state IN ('sending','uncertain')", (owner, binding.executor, dialog)).fetchone():
                return "uncertain"
            db.execute("INSERT INTO actions (owner,update_id,verb,thread,turn,state,executor) "
                       "VALUES (?,?,?,?,?,'sending',?)", (owner, update, verb, dialog, turn, binding.executor))
            return None

    def attempted(self, owner, update):
        with self.write() as db:
            return db.execute("SELECT 1 FROM actions WHERE owner=? AND update_id=?", (owner, update)).fetchone() is not None

    def awaiting_result(self, owner, update):
        with self.write() as db:
            return db.execute("SELECT 1 FROM actions WHERE owner=? AND update_id=? "
                              "AND state IN ('accepted','reported')", (owner, update)).fetchone() is not None

    def defer(self, owner, update, instruction, executor, project, dialog):
        if not instruction or len(instruction.encode()) > 8000:
            return
        with self.write() as db:
            db.execute("INSERT OR REPLACE INTO deferred VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (owner, update, instruction, executor, project, dialog, time() + 1800))

    def deferred(self, owner, binding):
        with self.write() as db:
            row = db.execute("SELECT update_id,instruction,executor,project,dialog FROM deferred "
                             "WHERE owner=? AND expires>?", (owner, time())).fetchone()
            if row:
                update, instruction, executor, project, dialog = row
                if all(requested is None or requested == chosen for requested, chosen in
                       ((executor, binding.executor), (project, binding.project), (dialog, binding.dialog))):
                    return update, instruction
            return None

    def clear_deferred(self, owner, update):
        with self.write() as db:
            db.execute("DELETE FROM deferred WHERE owner=? AND update_id=?", (owner, update))

    def finish(self, owner, update, state, *, dialog=None, turn=None):
        with self.write() as db:
            db.execute("UPDATE actions SET state=?,thread=COALESCE(?,thread),turn=COALESCE(?,turn) "
                       "WHERE owner=? AND update_id=? AND state='sending'", (state, dialog, turn, owner, update))

    def pending(self, owner, binding):
        with self.write() as db:
            return db.execute("SELECT update_id,turn FROM actions WHERE owner=? AND executor=? AND thread=? "
                              "AND verb='start' AND state='accepted' AND turn IS NOT NULL",
                              (owner, binding.executor, binding.dialog)).fetchall()

    def claim_result(self, owner, binding, update, turn):
        # A lost Telegram acknowledgement must not cause another send.
        with self.write() as db:
            return bool(db.execute("UPDATE actions SET state='reported' WHERE owner=? AND update_id=? "
                                   "AND executor=? AND thread=? AND turn=? AND state='accepted'",
                                   (owner, update, binding.executor, binding.dialog, turn)).rowcount)
