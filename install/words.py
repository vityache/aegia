"""Words of the installation. Everything else Aegia says is translated later, when she has a model."""

from functools import cache
from pathlib import Path

import yaml

ENGLISH = "en"


@cache
def _table():
    return yaml.safe_load(Path(__file__).with_name("words.yaml").read_text(encoding="utf-8"))


def written():
    return sorted(next(iter(_table().values())))


def speaker(lang):
    lang = lang if lang in written() else ENGLISH

    def say(key, **values):
        text = _table()[key][lang]
        return text.format(**values) if values else text
    return say


def page(lang):
    """Words the page fills in itself keep their {placeholders}."""
    lang = lang if lang in written() else ENGLISH
    return {key: texts[lang] for key, texts in _table().items() if key.startswith("page_")}


@cache
def languages():
    """Every language Hermes speaks: Aegia translates her own words into the ones she lacks."""
    from agent.i18n import language_options

    return [(item["id"], item["endonym"]) for item in language_options()]


def preferred(header):
    """The first browser language Aegia can speak at all."""
    known = {name for name, _ in languages()}
    for part in (header or "").split(","):
        tag = part.split(";")[0].strip().lower()
        if tag in ("zh-tw", "zh-hk", "zh-mo") or tag.startswith("zh-hant"):
            tag = "zh-hant"
        for name in (tag, tag.split("-")[0]):
            if name in known:
                return name
    return ENGLISH
