"""Small Linux AT-SPI reader. It runs under the system Python with its GI bindings."""

import json
import re
import sys
from urllib.parse import parse_qs, urljoin, urlsplit
import warnings


def children(node):
    for index in range(min(node.get_child_count(), 120)):
        child = node.get_child_at_index(index)
        if child is not None:
            yield child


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
    if node.get_role_name() == "link":
        link = node.get_hyperlink()
        if link:
            return link.get_uri(0) or ""
    return ""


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
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    Atspi.init()
    root = Atspi.get_desktop(0)
    found = set()
    for app in children(root):
        if (app.get_name() or "").casefold() not in {"google chrome", "chrome", "chromium", "chromium browser"}:
            continue
        for doc in descendants(app, 550, stop_at_document=True):
            if (doc.get_role_name() != "document web"
                    or not doc.get_state_set().contains(Atspi.StateType.SHOWING)):
                continue
            url = doc.get_document_attributes().get("URI", "")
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


if __name__ == "__main__":
    warnings.filterwarnings("ignore", category=DeprecationWarning, module="__main__")
    print(json.dumps(read(*json.load(sys.stdin))))
