"""Redraw the owner's own picture in the cloud after an explicit button.

Drawing from words is the stock ``image_generate`` tool. This module covers what
it cannot: the attachment is hidden from the model, and its bytes leave the
computer only after the owner has seen where they go.
"""

import asyncio
import base64
from io import BytesIO
import json
import logging
from math import log as ln
from pathlib import Path
import urllib.error
import urllib.request

from . import meaning, owner_button, picture_route
from . import pilot_media as media

log = logging.getLogger(__name__)
TOOL = "aegia_picture_redraw"
LOOKING_TOOL = "vision_analyze"
STOCK_TOOL = "image_generate"
MAX_SIDE = 1536
SECONDS = 170


class Declined(Exception):
    """The adapter's own words about why nothing was drawn."""


def generated(reference) -> bool:
    """Only a picture that already came from the generator may be sent again silently."""
    from .profile import home
    try:
        root = (home() / "cache/generated/images").resolve()
        path = Path(reference).expanduser().resolve(strict=True)
    except (OSError, TypeError, ValueError):
        return False
    return path.is_file() and path.is_relative_to(root)


def guard(tool_name, args):
    """Keep the stock tools from carrying the owner's pictures out of the computer without a word."""
    if tool_name == LOOKING_TOOL and isinstance(args, dict):
        source = str(args.get("image_url") or "").strip()
        if not source or source.lower().startswith(("https://", "http://")) or generated(source):
            return None
        return {"action": "block", "message": (
            "Файл с картинкой с этого компьютера сам в облако не уходит. Попроси владельца прислать её сообщением; "
            "текст на ней можно прочитать программой здесь же, на компьютере.")}
    if tool_name != STOCK_TOOL or not isinstance(args, dict):
        return None
    extra = args.get("reference_image_urls") or []
    sources = [args.get("image_url"), *(extra if isinstance(extra, list) else [extra])]
    if all(generated(source) for source in sources if source):
        return None
    return {"action": "block", "message": (
        "Этот инструмент правит только картинки, которые сам и нарисовал. Чтобы переделать изображение владельца, "
        "попроси прислать его сообщением или ответить на него: отправку подтвердит кнопка.")}


def encode(image):
    """The visible pixels alone: metadata such as place and camera stays here."""
    picture = image.convert("RGB")
    picture.thumbnail((MAX_SIDE, MAX_SIDE))
    out = BytesIO()
    picture.save(out, format="JPEG", quality=92)
    ratio = min(picture_route.RATIOS, key=lambda name: abs(
        ln(picture.width / picture.height) - ln(int(name.split(":")[0]) / int(name.split(":")[1]))))
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii"), ratio


def draw(prompt, source, ratio):
    """One request through the budget adapter: (path, charged)."""
    from agent.image_gen_provider import save_b64_image
    from hermes_cli.runtime_provider import resolve_runtime_provider

    runtime = resolve_runtime_provider(requested="openrouter")
    body = {"model": picture_route.MODEL, "image_config": {"aspect_ratio": ratio}, "messages": [
        {"role": "user", "content": [{"type": "text", "text": prompt},
                                     {"type": "image_url", "image_url": {"url": source}}]}]}
    request = urllib.request.Request(
        runtime["base_url"].rstrip("/") + "/chat/completions", json.dumps(body).encode(),
        {"Authorization": "Bearer " + runtime["api_key"], "Content-Type": "application/json"})
    # The adapter is local; a system proxy must not see the picture.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=SECONDS) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            message = json.load(exc)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = ""
        raise Declined(str(message)[:400]) from None
    try:
        url = payload["choices"][0]["message"]["images"][0]["image_url"]["url"]
        header, data = url.split(",", 1)
    except (KeyError, IndexError, TypeError, ValueError):
        raise Declined("Модель ответила без картинки. Возможно, она отказалась выполнять такую правку.") from None
    extension = "jpg" if "jpeg" in header else "png"
    cost = (payload.get("usage") or {}).get("cost")
    return save_b64_image(data, prefix="aegia_redraw", extension=extension), cost


def redraw(tools, args, access, key, settings, session):
    """Runs on the tool's worker thread: fetch, ask, draw, deliver."""
    from plugins.platforms.telegram.telegram_media_fetch import fetch_telegram_file, local_root

    from .pilot_agent_tools import LITERAL_REFERENCE, bounded, resolve_literal

    ingress = access.ingress
    source, wish = args.get("source"), args.get("instruction")
    if ingress.forwarded or media.LOCAL.search(access.words) or media.LOCAL_DENIED.search(access.words):
        return tools.result("refused", "picture_local_only")
    if source not in ("attachment", "reply") or source not in ingress.sources:
        return tools.result("clarify", ingress.unavailable or "current_image_needed")
    if not bounded(wish, 1500):
        return tools.result("clarify", "image_request_needed")
    if meaning.CLOUD in meaning.forbidden(access):
        return tools.result("refused", "picture_local_only")
    wish = LITERAL_REFERENCE.sub(lambda match: resolve_literal(match[0], ingress.literals) or match[0], wish)
    _, payload = asyncio.run_coroutine_threadsafe(asyncio.wait_for(fetch_telegram_file(
        ingress.sources[source], "pilot owner image", local_root(ingress.adapter)), timeout=15),
        ingress.loop).result(timeout=20)
    data, ratio = encode(media.decode_image(payload))
    say = lambda name, **values: tools.say(name, **values)["reply"]  # noqa: E731
    answer = owner_button.confirm(ingress, session, key[0], say("picture_question", wish=wish if len(wish) <= 700 else wish[:700] + "…"),
                                  say("picture_yes"), say("picture_no"))
    if answer is not True:
        return tools.result("refused", "picture_unanswered" if answer is None else "picture_refused")
    try:
        path, cost = draw(wish, data, ratio)
    except Declined as exc:
        return {"status": "unavailable", "message": str(exc) or say("picture_failed")}
    price = f"{cost:.3f}".replace(".", ",") if isinstance(cost, (int, float)) else "?"
    sent = asyncio.run_coroutine_threadsafe(ingress.adapter.send_image_file(
        key[0], str(path), caption=say("picture_done", cost=price), reply_to=key[2]), ingress.loop).result(timeout=60)
    return tools.result("delivered", "picture_sent") if sent.success else tools.result("delivery_failed")
