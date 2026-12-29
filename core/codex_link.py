"""Put words into the open dialog of Codex Desktop by the program's own link, without a single key.

A locked screen takes every key for itself, so typing there would land in the password box. The link
only fills the field: what stands in it is read back, and sending stays the button's work.
"""

from collections import Counter
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from urllib.parse import quote
from uuid import UUID


def _plain(text) -> str:
    return " ".join(str(text or "").split())


def program(window) -> Path | None:
    """The very program that owns the window, if it is Codex Desktop."""
    try:
        path = Path(os.readlink(f"/proc/{window['pid']}/exe"))
    except OSError:
        return None
    return path if path.name == "ChatGPT" and (path.parent / "resources/app.asar").is_file() else None


def dialogs() -> dict:
    """Titles and numbers of the dialogs Codex itself lists; a title that two of them share is left out."""
    base = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sqlite/codex.db"
    try:
        with closing(sqlite3.connect(f"file:{quote(str(base))}?mode=ro", uri=True, timeout=2)) as store:
            rows = store.execute("SELECT display_title, thread_id FROM local_thread_catalog WHERE missing_candidate = 0").fetchall()
        rows = [(_plain(title), str(UUID(number))) for title, number in rows]
    except (sqlite3.Error, ValueError):
        return {}
    known = Counter(title for title, _ in rows)
    return {title: number for title, number in rows if title and known[title] == 1}


def _places(seen) -> Counter:
    """How many separate places of the window show each line."""
    found, above = Counter(), []
    for node in seen.nodes:
        while above and above[-1][0] >= node.depth:
            above.pop()
        name = _plain(node.text if node.text is not None else (seen.elements.get(node.index) or {}).get("label"))
        if name and name not in (row[1] for row in above):
            found[name] += 1
        above.append((node.depth, name))
    return found


def opened(window, seen) -> tuple | None:
    """(title, number) of the dialog in front. The list beside it shows every title once, the open one stands above the talk as well."""
    if program(window) is None:
        return None
    known = dialogs()
    title = re.sub(r" - ChatGPT$", "", _plain(seen.document))
    if title in known:
        return title, known[title]
    places = _places(seen)
    twice = [title for title in known if places[title] > 1]
    return (twice[0], known[twice[0]]) if len(twice) == 1 else None


def put(window, number, text) -> bool:
    path = program(window)
    if path is None:
        return False
    try:
        # The second start hands the link over to the running program and leaves.
        return subprocess.run([str(path), f"codex://threads/{number}?prompt={quote(text, safe='')}"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
