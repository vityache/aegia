"""``python -m aegia_plugin.chat``: open the chat. This is what the entry in the applications menu starts.

Without a chat, or when Aegia does not answer, the same icon opens her settings: there she is started again or taken back a version.
"""

import os
from pathlib import Path
import subprocess
import sys

import yaml

from ..core import desktop
from . import address


def main():
    command = [sys.executable, "-X", "utf8", "-m", "aegia_plugin.install"]
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".aegia")
    try:
        port = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))["platforms"]["aegia_chat"]["extra"]["port"]
        url = address(int(port), (home / ".secrets/chat.key").read_text().strip())
    except (OSError, LookupError, TypeError, ValueError) as exc:
        if (home / "place.json").exists():
            os.execv(sys.executable, command) if sys.platform != "win32" else subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW)
            return 0
        text = "Aegia is not answering. Try again in a minute."
        print(text, type(exc).__name__, file=sys.stderr or sys.stdout)
        desktop.tell("Aegia", text)
        return 1
    return 0 if desktop.show(url) else 1


sys.exit(main())
