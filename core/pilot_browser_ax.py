"""Small Linux AT-SPI reader. It runs under the system Python with its GI bindings.

It speaks D-Bus to the browser alone. libatspi is not used on purpose: on first sight of any
program it asks for its whole cache (Cache.GetItems), GNOME Shell included, and on 28.12.2026
the shell crashed on that request and closed the owner's session.
"""

import json
import os
import re
import sys
from urllib.parse import parse_qs, urljoin, urlsplit


A11Y = "org.a11y.atspi."
ROOT = "/org/a11y/atspi/accessible/root"
SHOWING = 1 << 25  # ATSPI_STATE_SHOWING
BROWSERS = {"chrome", "chromium", "chromium-browser", "google-chrome"}


class Bus:
    def __init__(self):
        from gi.repository import Gio, GLib

        self.gio, self.glib = Gio, GLib
        session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        address = session.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", None, None,
                                    Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
        flags = Gio.DBusConnectionFlags
        self.link = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)

    def call(self, name, path, interface, method, signature=None, *args):
        values = self.glib.Variant(signature, args) if signature else None
        return self.link.call_sync(name, path, interface, method, values, None, self.gio.DBusCallFlags.NONE, 2000, None).unpack()

    def programs(self):
        """Who owns each program is asked of the bus itself, so the others are never spoken to."""
        for name, path in self.call(A11Y + "Registry", ROOT, A11Y + "Accessible", "GetChildren")[0]:
            pid = self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                            "GetConnectionUnixProcessID", "(s)", name)[0]
            try:
                program = os.path.basename(os.readlink(f"/proc/{pid}/exe"))
            except OSError:
                continue
            yield program, pid, Node(self, name, path)


class Node:
    def __init__(self, bus, name, path):
        self.bus, self.name, self.path = bus, name, path

    def ask(self, interface, method, signature=None, *args):
        return self.bus.call(self.name, self.path, A11Y + interface, method, signature, *args)[0]

    def property(self, interface, name):
        return self.bus.call(self.name, self.path, "org.freedesktop.DBus.Properties", "Get", "(ss)", A11Y + interface, name)[0]

    def get_children(self):
        return [Node(self.bus, *child) for child in self.ask("Accessible", "GetChildren")]

    def get_role_name(self):
        return self.ask("Accessible", "GetRoleName")

    def get_name(self):
        return self.property("Accessible", "Name")

    def get_parent(self):
        name, path = self.property("Accessible", "Parent")
        return Node(self.bus, name, path) if name and not path.endswith("/null") else None

    def showing(self):
        return bool(self.ask("Accessible", "GetState")[0] & SHOWING)

    def get_uri(self):
        try:
            return self.ask("Hyperlink", "GetURI", "(i)", 0)
        except self.bus.glib.Error:
            return ""

    def get_text(self):
        return self.ask("Text", "GetText", "(ii)", 0, -1)

    def get_url(self):
        return self.ask("Document", "GetAttributeValue", "(s)", "URI")


def children(node):
    yield from node.get_children()[:120]


def descendants(node, max_nodes=1200, *, stop_at_document=False):
    stack = [(node, 0)]
    while stack and max_nodes > 0:
        item, depth = stack.pop()
        max_nodes -= 1
        yield item
        if depth < 36 and not (stop_at_document and item.get_role_name() == "document web"):
            stack.extend((child, depth + 1) for child in reversed(list(children(item))))


def video_link(url, identifier):
    parts = urlsplit(url)
    return parts.scheme == "https" and (
        parts.hostname in {"www.youtube.com", "youtube.com", "m.youtube.com"}
        and (parts.path == f"/shorts/{identifier}"
             or parts.path == "/watch" and parse_qs(parts.query).get("v") == [identifier])
        or parts.hostname == "studio.youtube.com" and parts.path == f"/video/{identifier}/edit"
    )


def node_link(node):
    return node.get_uri() if node.get_role_name() == "link" else ""


def studio_count(doc, url, identifier):
    values = set()
    for table in (node for node in descendants(doc) if node.get_role_name() in {"table", "tree table"}):
        rows = [node for node in descendants(table, 800) if node.get_role_name() in {"table row", "row"}]
        headers = [nodes for row in rows
                   if (nodes := list(children(row))) and any(c.get_role_name() == "column header" for c in nodes)]
        for row in rows:
            cells = list(children(row))
            if not any(video_link(urljoin(url, node_link(n)), identifier)
                       for n in descendants(row, 100) if node_link(n)):
                continue
            for header in headers:
                indices = [i for i, cell in enumerate(header)
                           if re.match(r"^(?:views|просмотры)\b", cell.get_name() or "", re.I)]
                if len(indices) != 1 or len(header) != len(cells):
                    continue
                cell = cells[indices[0]]
                for node in descendants(cell, 20):
                    label = (node.get_name() or "").strip()
                    if re.fullmatch(r"[0-9][0-9 ,\.\u00a0\u202f]*", label):
                        values.add(label)
    return values.pop() if len(values) == 1 else None


def public_count(doc, url, identifier):
    # The metric on a channel tab must be in the same card as the exact video link.
    views = re.compile(r"[0-9][0-9\s,.]*(?:[KMB]|\s*(?:тыс\.?|млн|млрд))?\s+(?:views?|просмотр\w*)", re.I)
    values = set()
    for link in descendants(doc):
        href = node_link(link)
        if not href or not video_link(urljoin(url, href), identifier):
            continue
        row = link
        for _ in range(5):
            row = row.get_parent()
            if row is None or row.get_role_name() in {"document web", "main", "landmark"}:
                break
            nodes = list(descendants(row, 55))
            other = any(video_link(urljoin(url, item), identifier) is False and
                        urlsplit(urljoin(url, item)).path.startswith(("/watch", "/shorts/"))
                        for n in nodes if (item := node_link(n)))
            if other or len(nodes) == 55:
                break
            for node in nodes:
                label = (node.get_name() or "").strip()
                if views.fullmatch(label):
                    values.add(label)
            if values:
                break
    return values.pop() if len(values) == 1 else None


def read(channel_id, handle, identifier, title):
    found = set()
    for program, _pid, app in Bus().programs():
        if program not in BROWSERS:
            continue
        for doc in descendants(app, 550, stop_at_document=True):
            if (doc.get_role_name() != "document web"
                    or not doc.showing()):
                continue
            url = doc.get_url()
            parts = urlsplit(url)
            if parts.scheme != "https":
                continue
            if (channel_id and parts.netloc == "studio.youtube.com"
                    and parts.path.rstrip("/") in {f"/channel/{channel_id}/videos/{tab}"
                                                    for tab in ("upload", "short", "shorts")}):
                metric = studio_count(doc, url, identifier)
                if metric:
                    found.add((title, metric, "youtube_studio_ax"))
            elif (parts.netloc in {"www.youtube.com", "youtube.com", "m.youtube.com"}
                  and (video_link(url, identifier) or handle and
                       parts.path.rstrip("/").casefold() in
                       {handle.casefold(), handle.casefold() + "/videos", handle.casefold() + "/shorts"})):
                metric = public_count(doc, url, identifier)
                if metric:
                    found.add((title, metric, "youtube_tab_ax"))
    studio = {row for row in found if row[2] == "youtube_studio_ax"}
    found = studio or found
    if len(found) == 1:
        title, count, source = found.pop()
        return {"title": title, "views": count, "source": source}
    return None


def written(pid, name):
    """What stands in the fields of this name: a plain form field keeps its words out of the tree of the window."""
    found = []
    for _program, owner, app in Bus().programs():
        level = [app] if owner == pid else []
        for _ in range(90):
            level = [child for node in level for child in node.get_children()]
            for node in level:
                if node.get_role_name() in {"entry", "text"} and " ".join(node.get_name().split()) == name:
                    found.append(node.get_text())
    return found


if __name__ == "__main__":
    asked = json.load(sys.stdin)
    print(json.dumps(written(**asked) if isinstance(asked, dict) else read(*asked)))
