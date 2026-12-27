"""Single Telegram image, owner-scoped local analysis, and bounded PNG text editing."""

import base64
from io import BytesIO
import json
import logging
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.parse import urlsplit

from .profile import home
from .words import owner_word

log = logging.getLogger(__name__)
TASK = "aegia_attachment_vision"
EDIT = re.compile(r"\b(?:передела\w*|замени\w*|исправ\w*|поменя\w*|отредакт\w*|поправ\w*|перепиш\w*|убери\w*)\b", re.I)
LOCAL = re.compile(r"\bлокальн(?:о|ой моделью)\b|\bqwen3-vl:8b\b", re.I)
LOCAL_DENIED = re.compile(
    r"\b(?:не|без)\s+(?:(?:надо|нужно|хочу|использ\w*|выбира\w*|выбират\w*|обрабатыва\w*|анализир\w*|смотр\w*|дела\w*)\s+){0,3}(?:локальн\w*|qwen3-vl:8b)\b"
    r"|\bлокальн\w*\s+(?:анализ|обработк\w*|модел\w*)\s+не\s+(?:нуж\w*|надо|использу\w*)", re.I)
IMAGE_WORD = re.compile(r"\b(?:картин\w*|изображени\w*|фото\w*|снимк\w*|скриншот\w*|надпис\w*|видно|нарисован\w*|кадр\w*)\b", re.I)
INSPECT = re.compile(r"\b(?:посмотр\w*|опиш\w*|рассмотр\w*|проверь\w*|прочита\w*|прочти|распозна\w*|что|как|сколько|видишь)\b", re.I)
READ_TEXT = re.compile(r"\b(?:прочита\w*|прочти|распозна\w*|написан\w*|надпис\w*|какой текст)\b", re.I)
# Every pair of marks people quote with, in either order: «ru», “en”, „de“, »da«, ”sv”, 「ja」.
QUOTED = re.compile(r'[«»“”„"‹›「『《〈]([^«»“”„"‹›「」『』《》〈〉\r\n]{1,160})[«»“”"‹›」』》〉]')

REPLACEMENT = re.compile(r'(?:\bна\s+|\bнапиши\s+)[«“„"]([^»”“"\r\n]{1,120})[»”“"]', re.I)
PIXEL_BOX = re.compile(r"\bобласт[ьи]\s+(\d{1,5})\s+(\d{1,5})\s+(\d{1,5})\s+(\d{1,5})\b", re.I)
NUMBER = re.compile(r"(?<![A-Za-z0-9_])\d{1,5}(?=px|[^A-Za-z0-9_]|$)")
MAX_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 16_000_000


class EditRefused(ValueError):
    pass


def asks_local(text: str) -> bool:
    return bool(LOCAL.search(text)) or owner_word("local_word") in text.casefold()


def names_box(text: str, box) -> bool:
    """Whether the owner really wrote these four numbers in a row, whatever words stand around them."""
    numbers = [int(number) for number in NUMBER.findall(text)]
    return any(numbers[at:at + 4] == list(box) for at in range(len(numbers) - 3))


def local_route(settings: dict) -> tuple[str, str] | None:
    config = settings.get("attachment_vision")
    if not isinstance(config, dict):
        return None
    model, base = config.get("model"), config.get("base_url")
    if not isinstance(base, str) or not isinstance(model, str) or not model.strip():
        return None
    try:
        parts = urlsplit(base)
        if (parts.scheme == "http" and parts.hostname in {"127.0.0.1", "::1"}
                and parts.port and not parts.username and not parts.password
                and parts.path == "/v1" and not parts.query and not parts.fragment):
            return model, base
    except ValueError:
        pass
    return None


def load_image(path: str):
    cache = home()
    file = Path(path).resolve(strict=True)
    roots = (cache / "cache/images", cache / "image_cache", cache / "cache/documents")
    if not any(file.is_relative_to(root) for root in roots) or not file.is_file():
        raise ValueError("Attachment outside image cache")
    with file.open("rb") as source:
        return decode_image(source.read(MAX_BYTES + 1))


def decode_image(raw: bytes):
    from PIL import Image

    if len(raw) > MAX_BYTES:
        raise ValueError("Attachment too large")
    with Image.open(BytesIO(raw)) as image:
        if image.width * image.height > MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
            raise ValueError("Unsupported attachment dimensions")
        return image.convert("RGBA")


async def analyze(image, prompt: str, route: tuple[str, str], *, edit: bool, timeout: int) -> str:
    from agent.auxiliary_client import async_call_llm
    from hermes_cli.config import load_config_readonly

    model, base_url = route
    task_config = (load_config_readonly().get("auxiliary") or {}).get(TASK) or {}
    if task_config.get("fallback_chain"):
        raise ValueError("Attachment analysis cannot use a provider fallback chain")
    preview = image.copy()
    preview.thumbnail((512, 512) if edit else (900, 900))
    content = BytesIO()
    preview.save(content, format="PNG")
    encoded = base64.b64encode(content.getvalue()).decode("ascii")
    started = monotonic()
    try:
        response = await async_call_llm(
            task=TASK, provider="custom", model=model, base_url=base_url, api_key="aegia-local",
            main_runtime={"provider": "custom", "model": model, "base_url": base_url, "api_key": "aegia-local"},
            timeout=timeout, max_tokens=72 if edit else 160, temperature=0,
            extra_body={"reasoning_effort": "none"},
            messages=[{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}},
            ]}],
        )
        result = response.choices[0].message.content
        if not isinstance(result, str) or not result.strip():
            raise ValueError("Empty vision response")
        return result.strip()
    finally:
        log.info("Attachment analysis task=%s model=%s elapsed=%.3fs", TASK, model, monotonic() - started)


async def analyze_local(image, prompt: str, route: tuple[str, str], timeout: float, *, ollama: bool = False) -> str:
    """One loopback-only call with no proxy, redirect, provider fallback or retry."""
    import httpx

    model, base_url = route
    preview = image.convert("RGB")
    max_side = 448 if ollama else 640
    preview.thumbnail((max_side, max_side))
    content = BytesIO()
    preview.save(content, format="JPEG", quality=86)
    encoded = base64.b64encode(content.getvalue()).decode("ascii")
    if ollama:
        url = base_url.removesuffix("/v1") + "/api/chat"
        payload = {
            "model": model, "think": False, "stream": False,
            "options": {"num_ctx": 4096, "num_predict": 512, "temperature": 0},
            "messages": [{"role": "user", "content": prompt + " /no_think", "images": [encoded]}],
        }
    else:
        url = base_url + "/chat/completions"
        payload = {
            "model": model, "max_tokens": 112, "temperature": 0, "reasoning_effort": "none",
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}},
            ]}],
        }
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client:
        response = await client.post(url, json=payload)
        response.raise_for_status()
        data = response.json()
    result = data["message"]["content"] if ollama else data["choices"][0]["message"]["content"]
    if not isinstance(result, str) or not result.strip():
        raise ValueError("Empty local vision response")
    return result.strip()


def model_box(image, reply: str) -> tuple[int, ...]:
    match = re.search(r"\{[^{}]{1,500}\}", reply)
    try:
        region = json.loads(match[0]).get("box") if match else None
    except (ValueError, AttributeError):
        raise EditRefused("invalid edit rectangle response") from None
    if (not isinstance(region, list) or len(region) != 4
            or any(type(n) is not int or not 0 <= n <= 1000 for n in region)):
        raise EditRefused("no edit rectangle")
    return tuple(round(n * size / 1000) for n, size in zip(region, image.size * 2))


def edit_region(image, box: tuple[int, ...], replacement: str, font_path: str):
    from collections import Counter
    from statistics import median_low

    from PIL import ImageDraw, ImageFont

    x0, y0, x1, y1 = box
    width, height = x1 - x0, y1 - y0
    if (not (0 <= x0 < x1 <= image.width and 0 <= y0 < y1 <= image.height)
            or min(width, height) < 10 or width * height > image.width * image.height // 3):
        raise EditRefused("unsafe edit rectangle")
    patch = image.crop((x0, y0, x1, y1))
    # Fill only single-color backgrounds. The perimeter gives independent evidence of the fill color.
    border = [*patch.crop((0, 0, width, 1)).get_flattened_data(),
              *patch.crop((0, height - 1, width, height)).get_flattened_data(),
              *patch.crop((0, 0, 1, height)).get_flattened_data(),
              *patch.crop((width - 1, 0, width, height)).get_flattened_data()]
    bg = tuple(median_low(channel) for channel in zip(*border))
    count = sum(p[3] == 255 and max(abs(a - b) for a, b in zip(p[:3], bg[:3])) <= 10 for p in border)
    if count < len(border) * .85 or bg[3] != 255:
        raise EditRefused("text area has no strongly supported flat background")
    foreground = Counter(p for p in patch.get_flattened_data()
                         if p[3] == 255 and max(abs(a - b) for a, b in zip(p[:3], bg[:3])) >= 60)
    if not foreground:
        raise EditRefused("no visible lettering in the edit region")
    fg = foreground.most_common(1)[0][0]
    draw = ImageDraw.Draw(patch)
    for size in range(min(height - 2, 156), 8, -1):
        font = ImageFont.truetype(font_path, size)
        left, top, right, bottom = draw.textbbox((0, 0), replacement, font=font)
        if right - left <= width - 4 and bottom - top <= height - 4:
            break
    else:
        raise EditRefused("replacement text does not fit")
    draw.rectangle((0, 0, width, height), fill=bg)
    draw.text(((width - right + left) // 2 - left, (height - bottom + top) // 2 - top),
              replacement, font=font, fill=fg)
    image.paste(patch, (x0, y0))
    return image


def save_png(image) -> Path:
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return save_png_bytes(buffer.getvalue())


def save_png_bytes(data: bytes) -> Path:
    folder = home() / "plugin-data" / "aegia" / "media"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=folder, suffix=".png", prefix="aegia-", delete=False) as file:
        file.write(data)
    return Path(file.name)


def document(path: Path) -> str:
    return f'[[as_document]]\nMEDIA:"{path}"'
