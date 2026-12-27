"""Talking to Aegia on a page in the browser, without any messenger."""

import json
import socket
import sys
import urllib.request


def address(port, key, timeout=5):
    """A link that opens the chat once. The key itself never stands in an address or a command line."""
    spare = "" if _named() else "?spare"
    request = urllib.request.Request(f"http://127.0.0.1:{port}/ticket{spare}", method="POST", headers={"Authorization": f"Bearer {key}"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as answer:
        return json.load(answer)["url"]


def _named():
    """Whether the browser will find the chat by its name. Safari asks the system; the other browsers know the answer themselves."""
    if sys.platform != "darwin":
        return True
    try:
        return socket.gethostbyname("aegia.localhost") == "127.0.0.1"
    except OSError:
        return False
