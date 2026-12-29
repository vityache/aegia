"""A deletion said in ordinary words, above the exact command on the card.

Written by code from the command and the disk, never by a model: a wrong summary
would be worse than none. Anything but a bare ``rm`` of things that are there gets no
words, and the card shows the command alone as before.
"""

import os
from pathlib import Path
import re
import shlex

from .words import tr

MOST_NAMES, MOST_FILES = 5, 1000
_SHELL = re.compile(r"[;&|<>$`*?\[\]{}()#!\n\r]")
_OPTIONS = {"-r", "-R", "-f", "-rf", "-fr", "-Rf", "-fR", "--recursive", "--force", "-d", "--dir", "-v", "--verbose"}


def _targets(command):
    # A quoted ~ is a file of that name, and .. after a link leads elsewhere than it reads.
    if _SHELL.search(command) or "~" in command and re.search(r"['\"\\]", command) or ".." in command:
        return []
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    if not words or words[0] not in ("rm", "/bin/rm", "/usr/bin/rm"):
        return []
    names, options = [], True
    for word in words[1:]:
        if options and word == "--":
            options = False
        elif options and word.startswith("-"):
            if word not in _OPTIONS:
                return []
        else:
            names.append(word)
    return names


def _files(path):
    """How many files are inside, or None when there are too many to count or a part cannot be read."""
    unread, count = [], 0
    for _root, folders, files in os.walk(path, onerror=unread.append):
        count += len(files) + sum(os.path.islink(os.path.join(_root, name)) for name in folders)
        if count > MOST_FILES or unread:
            return None
    return None if unread else count


def deletion(command, folder=""):
    names = _targets(command) if isinstance(command, str) else []
    if not 0 < len(names) <= MOST_NAMES:
        return ""
    lines = []
    for name in names:
        # Git Bash on Windows writes C:\\ as /c/.
        if os.name == "nt" and (drive := re.match(r"/([a-zA-Z])/", name)):
            name = f"{drive[1]}:/{name[3:]}"
        path = Path(os.path.expanduser(name))
        if not path.is_absolute():
            if not os.path.isabs(folder):
                return ""
            path = Path(folder) / path
        path = Path(os.path.normpath(path))
        if not str(path).isprintable() or path.is_symlink() or not path.name:
            return ""
        home = Path.home()
        place = str(path.parent.relative_to(home) if path.parent != home and path.is_relative_to(home) else path.parent)
        if path.is_dir():
            count = _files(path)
            lines.append(tr("Удалить папку «{name}» и всё, что в ней. Файлов внутри: {count}. Папка лежит здесь: {place}",
                            name=path.name, count=count, place=place) if count is not None else
                         tr("Удалить папку «{name}» и всё, что в ней. Папка лежит здесь: {place}", name=path.name, place=place))
        elif path.is_file():
            lines.append(tr("Удалить файл «{name}». Файл лежит здесь: {place}", name=path.name, place=place))
        else:
            return ""
    return "\n".join(lines)
