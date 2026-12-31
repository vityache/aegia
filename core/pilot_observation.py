"""Read one matched browser page or one exact application window."""

import base64
from io import BytesIO
import json
import logging
import re
from time import monotonic
from urllib.parse import urlsplit

from . import pilot_bindings, pilot_media
from .words import tr


log = logging.getLogger(__name__)


class Unavailable(RuntimeError):
    pass


class AmbiguousWindow(Unavailable):
    pass


def _count(text: str) -> str | None:
    match = re.fullmatch(r"([0-9][0-9\s.,]*(?:[KMB]|\s*(?:тыс\.?|млн|млрд))?)"
                         r"(?:\s+(?:views?|просмотр\w*))?", text.strip(), re.I)
    return match[1].strip() if match else None


def _browser_target(url: str, video, ref: str) -> str | None:
    parts = urlsplit(url)
    identifier = pilot_bindings.video_id(url)
    if parts.scheme != "https":
        return None
    if parts.netloc == "studio.youtube.com" and video.channel_id:
        if parts.path.rstrip("/") in {f"/channel/{video.channel_id}/videos/{tab}"
                                      for tab in ("upload", "short", "shorts")}:
            return "youtube_studio_cdp"
    if identifier and identifier == pilot_bindings.video_id(video.url):
        return "youtube_tab_cdp"
    if not identifier and pilot_bindings.youtube_ref(url) == ref:
        return "youtube_tab_cdp"
    return None


_READ_TAB = r"""(scope, identifier, title, handle) => {
    const normalize = s => s.replace(/\s+/g, ' ').trim();
    const text = el => normalize(el?.innerText || el?.textContent || '');
    const pointsToVideo = a => {
        if (!a?.href) return false;
        const u = new URL(a.href);
        return (u.origin === 'https://www.youtube.com' || u.origin === 'https://studio.youtube.com'
                || u.origin === location.origin) &&
               (u.pathname === '/shorts/' + identifier ||
                u.pathname === '/video/' + identifier + '/edit' ||
                u.pathname === '/watch' && u.searchParams.get('v') === identifier);
    };
    if (location.origin !== scope.origin || location.pathname !== scope.path ||
        location.search !== scope.search) return null;
    if (location.hostname === 'studio.youtube.com') {
        const rows = [...document.querySelectorAll('ytcp-video-row, [role="row"], tr')];
        const matches = rows.filter(row => [...row.querySelectorAll('a[href]')].some(pointsToVideo));
        const values = new Set(matches.map(row => {
            const cell = row.querySelector('#views, .tablecell-views, [data-column="views"]');
            if (cell) return text(cell);
            const table = row.closest('table, [role="table"], [role="grid"]');
            const head = Array.from(table?.querySelectorAll('[role="columnheader"], th') || []);
            const index = head.findIndex(col => /^(views|просмотры)$/i.test(text(col)));
            const cells = row.querySelectorAll('[role="cell"], [role="gridcell"], td');
            return index >= 0 ? text(cells[index]) : '';
        }).filter(Boolean));
        return values.size === 1 ? {title, views: [...values][0]} : null;
    }
    const meta = key => document.querySelector('meta[itemprop="' + key + '"]')?.content;
    if (location.pathname === '/watch' || location.pathname === '/shorts/' + identifier) {
        const player = window.ytInitialPlayerResponse?.videoDetails;
        if (player?.videoId === identifier)
            return {title: player.title || title, views: player.viewCount || meta('interactionCount')};
        if (meta('videoId') === identifier)
            return {title: meta('name') || title, views: meta('interactionCount')};
        return null;
    }
    if (!location.pathname.toLowerCase().startsWith(handle.toLowerCase())) return null;
    const rows = [...document.querySelectorAll('ytd-rich-item-renderer, ytd-grid-video-renderer')];
    const views = new Set(rows.filter(row => [...row.querySelectorAll('a[href]')].some(pointsToVideo))
        .flatMap(row => [...row.querySelectorAll('#metadata-line span, .yt-content-metadata-view-model__metadata-text,'
                                              + '.shortsLockupViewModelHostMetadataSubhead span')].map(text))
        .filter(s => /views?|просмотр/i.test(s)));
    return views.size === 1 ? {title, views: [...views][0]} : null;
}"""


def _cdp_views(video, ref: str) -> dict | None:
    from browser.session_cdp import get_cdp_override_raw
    from tools.browser_cdp_tool import browser_cdp

    if not get_cdp_override_raw():
        return None

    def cdp(method, params=None, target_id=None):
        started = monotonic()
        try:
            response = json.loads(browser_cdp(method, params, target_id=target_id, timeout=3))
        finally:
            log.info("Pilot source=Hermes-CDP method=%s calls=1 elapsed=%.3fs", method, monotonic() - started)
        if not response.get("success"):
            raise Unavailable("browser CDP")
        return response["result"]

    matches = [(target, source) for target in cdp("Target.getTargets").get("targetInfos", [])
               if target.get("type") == "page" and (source := _browser_target(target.get("url", ""), video, ref))]
    studio = [(target, source) for target, source in matches if source == "youtube_studio_cdp"]
    matches = studio or matches
    if len(matches) != 1:
        return None
    target, source = matches[0]
    path = urlsplit(target["url"])
    scope = {"origin": f"{path.scheme}://{path.netloc}", "path": path.path,
             "search": f"?{path.query}" if path.query else ""}
    args = (scope, pilot_bindings.video_id(video.url), video.title, urlsplit(ref).path)
    expression = f"({_READ_TAB})(...{json.dumps(args)})"
    result = cdp("Runtime.evaluate", {"expression": expression, "returnByValue": True},
                 target_id=target["targetId"])
    value = result.get("result", {}).get("value")
    if not isinstance(value, dict):
        return None
    count, title = _count(str(value.get("views", ""))), value.get("title")
    if count and isinstance(title, str) and title.strip():
        return {"title": title, "views": count, "url": video.url, "source": source}
    return None


def _accessibility_views(video, ref: str) -> dict | None:
    import os
    from pathlib import Path
    import subprocess
    import sys

    if sys.platform != "linux" or not os.environ.get("DBUS_SESSION_BUS_ADDRESS") or not video.title:
        return None
    helper = Path(__file__).with_name("pilot_browser_ax.py")
    handle = urlsplit(ref).path if not pilot_bindings.video_id(ref) else ""
    payload = (video.channel_id, handle, pilot_bindings.video_id(video.url), video.title)
    started = monotonic()
    try:
        result = subprocess.run(["/usr/bin/python3", str(helper)], input=json.dumps(payload),
                                capture_output=True, text=True, timeout=5, check=True)
        result = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    finally:
        log.info("Pilot source=AT-SPI calls=1 elapsed=%.3fs", monotonic() - started)
    if isinstance(result, dict) and (count := _count(result.get("views", ""))):
        return {**result, "views": count, "url": video.url}
    return None


def video_views(video, ref: str) -> dict | None:
    try:
        value = _cdp_views(video, ref)
    except Unavailable:
        value = None
    return value or _accessibility_views(video, ref)


def matching(rows, app: str, project: str | None = None) -> list[dict]:
    """The windows meant by a program or a title: the exact name first, a part of it only when nothing is exact."""
    def about(row):
        title = str(row.get("title", ""))
        return not project or bool(re.search(rf"(?<!\w){re.escape(project)}(?!\w)", title, re.I))

    def names(row):
        program = str(row.get("app_name", "")).casefold()
        return {program, program.rsplit(".", 1)[-1], str(row.get("title", "")).casefold()}

    asked = app.casefold()
    rows = [row for row in rows if about(row)]
    return [row for row in rows if asked in names(row)] or [row for row in rows if any(asked in name for name in names(row))]


def window(app: str, screenshot: bool, project: str | None = None) -> dict | tuple[str, bytes] | None:
    from importlib.util import find_spec
    import os

    # Starting the stock backend may acquire the driver. This read path only uses a configured driver.
    if not os.environ.get("HERMES_CUA_DRIVER_CMD") or not find_spec("mcp"):
        raise Unavailable("desktop")
    from tools.computer_use.cua_backend import CuaDriverBackend

    from . import desktop

    desktop.find_screen()

    def matches_project(title: str) -> bool:
        return not project or bool(re.search(rf"(?<!\w){re.escape(project)}(?!\w)", title, re.I))

    driver = CuaDriverBackend()
    try:
        driver.start()
        matches = matching([row for row in driver.list_windows() if not row.get("off_screen")], app, project)
        if len(matches) > 1:
            raise AmbiguousWindow
        if not matches:
            return None
        row = matches[0]
        if not all(type(row.get(key)) is int and row[key] > 0 for key in ("pid", "window_id")):
            return None
        capture = driver.capture(mode="vision" if screenshot else "ax", app=row.get("app_name") or app,
                                 pid=row["pid"], window_id=row["window_id"])
        title = capture.window_title or row.get("title") or app
        title = " ".join(title.split())[:180]
        if not matches_project(title) or (row.get("title") and title != " ".join(row["title"].split())[:180]):
            return None
        if screenshot:
            if not capture.png_b64:
                raise Unavailable("desktop")
            return title, base64.b64decode(capture.png_b64, validate=True)
        for element in capture.elements:
            label = getattr(element, "label", "").strip()
            role = str(getattr(element, "role", "")).casefold().removeprefix("ax")
            if role in {"status", "progressbar", "progress bar", "alert"} and re.fullmatch(
                    r"(?:thinking|working|running|processing|loading|думает|работает|выполняется|загрузка)"
                    r"(?:[.… ]*)", label, re.I):
                return {"title": title, "activity": label}
            if role in {"button", "push button"} and re.fullmatch(
                    r"(?:stop generating|stop response|остановить генерацию|остановить ответ)", label, re.I):
                return {"title": title, "activity": tr("доступна кнопка остановки текущего ответа")}
        return {"title": title, "activity": None}
    finally:
        driver.stop()


def screenshot_file(data: bytes):
    from PIL import Image

    with Image.open(BytesIO(data)) as image:
        if image.format != "PNG" or image.width * image.height > pilot_media.MAX_PIXELS:
            raise ValueError("Invalid screenshot")
        image.verify()
    return pilot_media.save_png_bytes(data)
