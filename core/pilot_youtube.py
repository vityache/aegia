"""Read publication order and view counts from YouTube without account cookies."""

from dataclasses import dataclass
from datetime import datetime
import json
import re
from time import monotonic
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

from . import pilot_bindings as bindings

HOST = "https://www.youtube.com"
CHANNEL_ID = r"UC[A-Za-z0-9_-]{22}"
MAX_PAGE = 6 * 1024 * 1024


class Unavailable(RuntimeError):
    pass


class PublicRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(HOST + "/"):
            raise Unavailable("YouTube redirected outside the public source")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class Video:
    url: str
    title: str = ""
    channel_id: str = ""
    feed_views: str = ""


def _get(url: str, deadline: float) -> str:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("public lookup deadline")
    req = Request(url, headers={"User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                                               "Chrome/131.0.0.0 Safari/537.36"), "Accept-Language": "en-US,en;q=0.8", "Cookie": "SOCS=CAI"})
    with build_opener(PublicRedirects()).open(req, timeout=min(6, remaining)) as response:
        raw = response.read(MAX_PAGE + 1)
    if len(raw) > MAX_PAGE:
        raise Unavailable("public response too large")
    return raw.decode("utf-8")


def _entries(feed: str, channel_id: str) -> list:
    rows = []
    for entry in ElementTree.fromstring(feed).findall("{*}entry"):
        vid = entry.findtext("{*}videoId", "")
        if entry.findtext("{*}channelId") != channel_id or not re.fullmatch(bindings.VIDEO_ID, vid):
            continue
        published = datetime.fromisoformat(entry.findtext("{*}published", ""))
        if published.tzinfo is None:
            raise Unavailable("public feed has no timezone")
        link = entry.find("{*}link")
        url = bindings.youtube_ref(link.get("href", "")) if link is not None else None
        if not url or bindings.video_id(url) != vid:
            url = HOST + "/watch?v=" + vid
        stats = entry.find(".//{*}statistics")
        count = stats.get("views", "") if stats is not None else ""
        rows.append((published, Video(url, entry.findtext("{*}title", ""), channel_id, count)))
    return rows


def select(ref: str, title: str | None, deadline: float) -> Video | None:
    if bindings.video_id(ref):
        return Video(ref)
    if bindings.youtube_ref(ref) != ref:
        raise Unavailable("unknown public channel")
    channel = _get(ref, deadline)
    match = re.search(r'"channelMetadataRenderer":\{.{0,2200}?"externalId":"(' + CHANNEL_ID + r')"',
                      channel, re.S)
    if not match:
        raise Unavailable("public channel ID missing")
    channel_id = match[1]
    feed = _get(HOST + "/feeds/videos.xml?channel_id=" + channel_id, deadline)
    rows = _entries(feed, channel_id)
    if title:
        rows = [row for row in rows if row[1].title.casefold() == title.casefold()]
        return rows[0][1] if len(rows) == 1 else None
    newest = sorted(rows, key=lambda row: row[0], reverse=True)
    if not newest or len(newest) > 1 and newest[0][0] == newest[1][0]:
        return None
    return newest[0][1]


def public_views(video: Video, deadline: float) -> dict | None:
    if video.title and video.feed_views.isascii() and video.feed_views.isdecimal():
        return {"title": video.title, "views": video.feed_views, "url": video.url, "source": "youtube_feed"}
    identifier = bindings.video_id(video.url)
    page = _get(video.url, deadline)
    _, marker, raw = page.partition("var ytInitialPlayerResponse = ")
    value = json.JSONDecoder().raw_decode(raw)[0] if marker else {}
    details = value.get("videoDetails", {})
    title, count = details.get("title"), details.get("viewCount")
    if (details.get("videoId") != identifier or video.channel_id and details.get("channelId") != video.channel_id
            or not isinstance(title, str) or not title.strip()
            or not isinstance(count, str) or not count.isascii() or not count.isdecimal()):
        return None
    return {"title": title, "views": count, "url": video.url, "source": "youtube_public"}
