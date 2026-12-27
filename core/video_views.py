"""One YouTube view count, for the Russian shortcut and for the model's tool alike."""

import asyncio
import logging
from time import monotonic

from . import pilot_bindings as bindings, pilot_observation as observation, pilot_youtube as youtube

log = logging.getLogger(__name__)
TOOL = "aegia_video_views"
DESCRIPTION = (
    "Число просмотров одного ролика YouTube: последнего на канале, ролика с точным названием или ролика по ссылке. "
    "Вызывай на просьбу о просмотрах на любом языке, это быстрее и точнее поиска и страниц сайта. "
    "Ответ владельцу напиши сам: ролик, число, источник, ссылка.")
PROPERTIES = {
    "target": {"type": "string", "maxLength": 300,
               "description": "Ссылка на канал или ролик, @имя канала или название, под которым владелец сохранил канал."},
    "title": {"type": "string", "maxLength": 160, "description": "Точное название ролика. Без него берётся последний ролик канала."},
    "place": {"type": "string", "enum": ["public", "browser"],
              "description": "browser — только если владелец просит посмотреть в его открытом браузере или Студии. Иначе public."},
}


def _trace(tool, started, calls=0):
    log.info("Pilot handler=video_views tool=%s model=none calls=%d elapsed=%.3fs", tool, calls, monotonic() - started)


def reference(owner: str, target) -> str | None:
    if not isinstance(target, str) or not (target := target.strip(" «»\"'")):
        return None
    if ref := bindings.youtube_ref(target if "://" in target else "https://" + target):
        return ref
    return bindings.youtube_ref("https://www.youtube.com/" + target) if target.startswith("@") else bindings.resolve(owner, target)


async def read(ref: str, title: str | None, browser: bool, settings: dict) -> dict | str:
    """The count with its source, or the name of the message that says why there is none."""
    started = monotonic()
    if browser and settings.get("browser_read") is not True:
        return "browser_unavailable"
    try:
        video = await asyncio.wait_for(asyncio.to_thread(youtube.select, ref, title, started + 13), timeout=14)
    except (youtube.Unavailable, OSError, ValueError, TimeoutError, youtube.ElementTree.ParseError):
        _trace("YouTube.public_select", started)
        return "public_unavailable"
    if not video:
        return "public_missing"
    _trace("YouTube.public_select", started, calls=0 if bindings.video_id(ref) else 2)
    started = monotonic()
    try:
        if browser:
            value = await asyncio.wait_for(asyncio.to_thread(observation.video_views, video, ref), timeout=10)
        else:
            value = await asyncio.wait_for(asyncio.to_thread(youtube.public_views, video, started + 7), timeout=8)
    except (observation.Unavailable, youtube.Unavailable, OSError, ValueError, TimeoutError):
        value = None
    _trace(value["source"] if value else "unavailable", started, calls=int(not browser and video.feed_views == ""))
    return value or ("missing_views" if browser else "public_unavailable")
