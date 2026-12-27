"""Find a unique printed label with an explicitly provisioned local OCR engine."""

from collections import Counter
from functools import lru_cache
from pathlib import Path
import re
from threading import Lock
from time import monotonic

from .pilot_media import EditRefused

_lock = Lock()
COUNTS = re.compile(r"[\W_]+", re.UNICODE)


def normalize(text: str) -> str:
    return COUNTS.sub(" ", text.casefold().replace("ё", "е")).strip()


@lru_cache(maxsize=2)
def _engine(det: str, rec: str):
    from rapidocr import EngineType, LangRec, ModelType, OCRVersion, RapidOCR

    return RapidOCR(params={
        "Global.use_cls": False, "Global.text_score": 0.55,
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Det.model_path": det,
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Rec.lang_type": LangRec.CYRILLIC, "Rec.ocr_version": OCRVersion.PPOCRV5,
        "Rec.model_type": ModelType.MOBILE, "Rec.model_path": rec,
        "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    })


def local_models(config: dict) -> tuple[str, str] | None:
    if not isinstance(config, dict):
        return None
    paths = (config.get("det"), config.get("rec"))
    if not all(isinstance(p, str) and Path(p).is_absolute() and Path(p).is_file() for p in paths):
        return None
    return paths


def lines(image, models: tuple[str, str]) -> list[tuple[str, tuple[int, ...]]]:
    from math import ceil, floor
    from PIL import Image

    # Text fragments can be split when glyphs are small. Upsample without changing the saved image.
    preview = image.convert("RGB")
    if preview.width < 1200 and preview.height < 1200:
        scale = min(2, 1200 / max(preview.size))
        preview = preview.resize(tuple(round(d * scale) for d in preview.size), Image.Resampling.LANCZOS)
    preview.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
    ratios = (image.width / preview.width, image.height / preview.height)
    with _lock:
        result = _engine(*models)(preview, use_cls=False)
    if result.boxes is None or result.txts is None:
        return []
    entries = []
    for polygon, text in zip(result.boxes, result.txts):
        xs, ys = zip(*polygon)
        entries.append((text, (floor(min(xs) * ratios[0]), floor(min(ys) * ratios[1]),
                               ceil(max(xs) * ratios[0]), ceil(max(ys) * ratios[1]))))
    return sorted(entries, key=lambda entry: (entry[1][1], entry[1][0]))


def _equivalent_label(candidate: str, target: str) -> bool:
    if candidate == target:
        return True
    # Short function words can disappear in small printed text, and a user may quote
    # a long caption from memory. All words with at least two characters must match.
    words = target.split()
    if len(words) < 6:
        return False
    expected = Counter(words)
    observed = Counter(candidate.split())
    difference = list((expected - observed).elements()) + list((observed - expected).elements())
    return len(difference) <= 1 and all(len(word) == 1 for word in difference)


def find_region(image, phrase: str, config: dict, timeout: float) -> tuple[int, ...]:
    models = local_models(config)
    if not models:
        raise EditRefused("local OCR models unavailable")
    started = monotonic()
    target = normalize(phrase)
    entries = lines(image, models)
    if monotonic() - started > timeout:
        raise EditRefused("local OCR over deadline")
    if not target:
        raise EditRefused("empty source label")
    matches = set()
    for i, (text, box) in enumerate(entries):
        candidate = normalize(text)
        for next_text, next_box in [(None, None), *entries[i+1:i+4]]:
            if next_box is None:
                combined = box
            else:
                x, y, right, bottom = box
                left, top, r, b = next_box
                height = max(bottom - y, b - top)
                # Join only neighbors on one text line or consecutive lines of one caption.
                same_line = abs((y + bottom) - (top + b)) <= height and -height <= left - right <= height
                next_line = -height // 3 <= top - bottom <= height // 2 and max(x, left) < min(right, r)
                if not (same_line or next_line):
                    continue
                combined = min(x, left), min(y, top), max(right, r), max(bottom, b)
            if _equivalent_label(candidate + (" " + normalize(next_text) if next_text else ""), target):
                matches.add(combined)
    if len(matches) != 1:
        raise EditRefused("source label missing or ambiguous in local OCR")
    x, y, right, bottom = matches.pop()
    pad = max(3, (bottom - y) // 9)
    box = max(0, x - pad), max(0, y - pad), min(image.width, right + pad), min(image.height, bottom + pad)
    for text, (left, top, r, b) in entries:
        if left >= x and top >= y and r <= right and b <= bottom:
            continue
        if max(box[0], left) < min(box[2], r) and max(box[1], top) < min(box[3], b):
            raise EditRefused("neighboring text overlaps the edit rectangle")
    return box
