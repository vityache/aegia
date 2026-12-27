"""The conversation as the page shows it. Hermes keeps its own history; this one holds cards, files and edits."""

from contextlib import closing
import json
import mimetypes
import os
from pathlib import Path
import shutil
import sqlite3
import time
from uuid import uuid4

from ..core.profile import home

FIELDS = ("id", "seq", "at", "mine", "text", "file", "name", "kind", "reply", "card", "gone")
INLINE = {"image/png", "image/jpeg", "image/gif", "image/webp"}


def folder():
    return home() / "plugin-data" / "aegia" / "chat"


def kind_of(name, voice=False):
    mime = mimetypes.guess_type(name)[0] or ""
    if voice or mime.startswith("audio/"):
        return "sound"
    if mime in INLINE:
        return "picture"
    return "video" if mime.startswith("video/") else "file"


class Journal:
    """Also written by a scheduled job while the page's own process only reads: SQLite settles that."""

    def __init__(self, root=None):
        self.root = Path(root or folder())
        self.files = self.root / "files"
        self.files.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self.path = self.root / "chat.sqlite3"
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, seq INTEGER NOT NULL,
                at REAL NOT NULL, mine INTEGER NOT NULL, text TEXT NOT NULL, file TEXT, name TEXT, kind TEXT,
                reply INTEGER, card TEXT, gone INTEGER NOT NULL DEFAULT 0)""")
            db.execute("CREATE INDEX IF NOT EXISTS changed ON messages(seq)")

    def _db(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        return _Transaction(db)

    def keep(self, path, name=None):
        """A copy of its own: the sender may delete the file as soon as it is delivered."""
        path = Path(path)
        name = Path(name or path.name).name or "file"
        stored = uuid4().hex + Path(name).suffix.lower()[:12]
        shutil.copyfile(path, self.files / stored)
        (self.files / stored).chmod(0o600)
        return stored, name

    def add(self, text, *, mine=False, file=None, name=None, kind=None, reply=None, card=None):
        with self._db() as db:
            return db.execute(
                "INSERT INTO messages(seq,at,mine,text,file,name,kind,reply,card) "
                "VALUES((SELECT COALESCE(MAX(seq),0)+1 FROM messages),?,?,?,?,?,?,?,?)",
                (time.time(), mine, text, file, name, kind, reply, json.dumps(card, ensure_ascii=False) if card else None)).lastrowid

    def change(self, ident, *, text=None, card=None, gone=False):
        """card=None takes the buttons away: a message with an outcome has nothing left to press."""
        with self._db() as db:
            return db.execute(
                "UPDATE messages SET seq=(SELECT MAX(seq)+1 FROM messages), text=COALESCE(?,text), card=?, gone=? WHERE id=?",
                (text, json.dumps(card, ensure_ascii=False) if card else None, gone, ident)).rowcount == 1

    def close_cards(self, note):
        """After a restart nobody waits for an answer to the old cards."""
        with self._db() as db:
            for row in db.execute("SELECT id,text FROM messages WHERE card IS NOT NULL").fetchall():
                db.execute("UPDATE messages SET seq=(SELECT MAX(seq)+1 FROM messages), card=NULL, text=? WHERE id=?",
                           (f"{row['text']}\n\n{note}", row["id"]))

    def get(self, ident):
        with self._db() as db:
            row = db.execute("SELECT * FROM messages WHERE id=? AND gone=0", (ident,)).fetchone()
            return dict(row) if row else None

    def last(self, limit=100, before=None):
        with self._db() as db:
            rows = db.execute("SELECT * FROM messages WHERE gone=0 AND id<? ORDER BY id DESC LIMIT ?",
                              (before or 1 << 62, limit)).fetchall()
            return [_shown(row) for row in reversed(rows)]

    def since(self, seq):
        with self._db() as db:
            return [_shown(row) for row in db.execute("SELECT * FROM messages WHERE seq>? ORDER BY seq LIMIT 500", (seq,))]

    def seq(self):
        with self._db() as db:
            return db.execute("SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]


class _Transaction:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.db.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, failed, *_rest):
        with closing(self.db):
            self.db.execute("ROLLBACK" if failed else "COMMIT")


def _shown(row):
    value = {name: row[name] for name in FIELDS if row[name] is not None}
    if "card" in value:
        value["card"] = json.loads(value["card"])
    return value
