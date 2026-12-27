"""Confirmed object aliases in a private, profile-scoped SQLite store."""

from contextlib import closing, contextmanager
import os
import re
import sqlite3
from time import time
from urllib.parse import urlsplit

from .profile import home

ALIAS = r"[\w][\w.-]{0,63}"
YOUTUBE_HOSTS = {"www.youtube.com", "youtube.com", "m.youtube.com"}
VIDEO_ID = r"[A-Za-z0-9_-]{11}"
CHANNEL = r"@[A-Za-z0-9_.-]{2,100}"
URL = r"https://[^\s<>\x22]+"
SAVE = re.compile(rf"запомни[:, ]+({ALIAS})\s*(?:=|—)\s*({URL})\s*[.!]?", re.I)


def youtube_ref(value: str) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value.rstrip(".,!"))
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.lower() not in YOUTUBE_HOSTS | {"youtu.be"}:
        return None
    path = parts.path.rstrip("/")
    if parts.netloc.lower() == "youtu.be" and re.fullmatch(rf"/{VIDEO_ID}", path):
        return "https://www.youtube.com/watch?v=" + path[1:]
    if parts.netloc.lower() not in YOUTUBE_HOSTS:
        return None
    shorts = re.fullmatch(rf"/shorts/({VIDEO_ID})", path)
    if shorts:
        return "https://www.youtube.com/shorts/" + shorts[1]
    if path == "/watch":
        match = re.search(rf"(?:^|&)v=({VIDEO_ID})(?:&|$)", parts.query)
        return "https://www.youtube.com/watch?v=" + match[1] if match else None
    match = re.fullmatch(rf"/({CHANNEL})(?:/(?:featured|videos|shorts|streams))?", path)
    return "https://www.youtube.com/" + match[1] if match else None


def video_id(ref: str) -> str | None:
    canonical = youtube_ref(ref)
    if not canonical:
        return None
    match = re.search(rf"(?:/shorts/|/watch\?v=)({VIDEO_ID})$", canonical)
    return match[1] if match else None


@contextmanager
def _store():
    folder = home() / "plugin-data" / "aegia"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = folder / "bindings.sqlite3"
    fd = os.open(file, os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0) | os.O_RDWR, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(file, timeout=3)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS bindings (owner TEXT, alias TEXT, url TEXT,"
                   " PRIMARY KEY(owner, alias))")
        db.execute("CREATE TABLE IF NOT EXISTS pending (owner TEXT PRIMARY KEY, alias TEXT, expires REAL)")
        yield db


def remember(owner: str, alias: str, url: str) -> None:
    ref = youtube_ref(url)
    if not ref or not re.fullmatch(ALIAS, alias):
        raise ValueError("Invalid reference")
    with _store() as db:
        db.execute("INSERT OR REPLACE INTO bindings VALUES (?, ?, ?)", (owner, alias.casefold(), ref))
        db.execute("DELETE FROM pending WHERE owner = ?", (owner,))


def resolve(owner: str, alias: str) -> str | None:
    with _store() as db:
        row = db.execute("SELECT url FROM bindings WHERE owner = ? AND alias = ?",
                         (owner, alias.casefold())).fetchone()
    return row[0] if row else None


def mentioned(owner: str, text: str) -> set[str]:
    words = {word.casefold().rstrip(".") for word in re.findall(ALIAS, text)}
    with _store() as db:
        rows = db.execute("SELECT alias, url FROM bindings WHERE owner = ?", (owner,))
        return {url for alias, url in rows if alias in words}


def ask(owner: str, alias: str) -> None:
    with _store() as db:
        db.execute("INSERT OR REPLACE INTO pending VALUES (?, ?, ?)", (owner, alias.casefold(), time() + 1800))


def confirm_pending(owner: str, url: str, *, alias: str | None = None) -> bool:
    ref = youtube_ref(url)
    if not ref:
        return False
    with _store() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT alias FROM pending WHERE owner = ? AND expires > ?", (owner, time())).fetchone()
        if not row or alias is not None and row[0] != alias.casefold():
            return False
        db.execute("INSERT OR REPLACE INTO bindings VALUES (?, ?, ?)", (owner, row[0], ref))
        db.execute("DELETE FROM pending WHERE owner = ?", (owner,))
    return True
