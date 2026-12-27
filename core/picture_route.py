"""The one paid picture model, priced and bounded like the text route."""

from dataclasses import dataclass
from decimal import Decimal

MODEL = "google/gemini-nano-banana-3"
TAG = "google-vertex/global"
CONTRACT = "openrouter-zdr-picture-single-v1"
CONTEXT = 131_072
OUTPUT = 4096
ROLE = "picture"
# Dollars per million tokens. A 1K picture takes about 1120 output tokens.
RATES = {"prompt": Decimal("1.5"), "completion": Decimal("7.5"), "image_output": Decimal("30")}
# Listed by the endpoint, yet never requested: a picture request carries no tools.
UNUSED = frozenset({"web_search"})
FREE = frozenset({"request", "discount"})
RATIOS = frozenset({"1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"})
MAX_SOURCES = 3
DISABLED_PLUGINS = ("web", "file-parser", "response-healing", "pareto-router", "context-compression")


def bound():
    return (CONTEXT * RATES["prompt"] + OUTPUT * max(RATES["completion"], RATES["image_output"])) / 1_000_000


def _content(content):
    if isinstance(content, str) and content.strip():
        return [{"type": "text", "text": content}]
    if not isinstance(content, list) or not content:
        raise ValueError("picture_prompt_required")
    parts, sources = [], 0
    for part in content:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind == "text" and isinstance(part.get("text"), str):
            parts.append({"type": "text", "text": part["text"]})
            continue
        url = part["image_url"].get("url") if kind == "image_url" and isinstance(part.get("image_url"), dict) else None
        # Only bytes chosen here. A link would let the provider fetch something unseen.
        if not isinstance(url, str) or not url.startswith("data:image/"):
            raise ValueError("only_inline_pictures_supported")
        sources += 1
        parts.append({"type": "image_url", "image_url": {"url": url}})
    if sources > MAX_SOURCES or not any(part["type"] == "text" and part["text"].strip() for part in parts):
        raise ValueError("picture_prompt_required")
    return parts


@dataclass(frozen=True)
class Route:
    tag: str
    provider: str

    def prepare(self, body):
        """Return the exact outbound JSON and the maximum USD charge, or refuse it."""
        messages = body.get("messages")
        if (body.get("model") != MODEL or not isinstance(messages, list) or len(messages) != 1
                or not isinstance(messages[0], dict) or messages[0].get("role") != "user"
                or type(body.get("n", 1)) is not int or body.get("n", 1) != 1
                or body.get("stream") or body.get("tools") or body.get("plugins")):
            raise ValueError("unpriced_picture_request")
        outbound = {
            "model": MODEL, "modalities": ["image", "text"], "max_tokens": OUTPUT,
            "messages": [{"role": "user", "content": _content(messages[0].get("content"))}],
            "provider": {"only": [self.tag], "order": [self.tag], "allow_fallbacks": False,
                         "zdr": True, "data_collection": "deny",
                         "max_price": {"prompt": str(RATES["prompt"]), "completion": str(RATES["completion"]),
                                       "request": "0"}},
            "plugins": [{"id": slug, "enabled": False} for slug in DISABLED_PLUGINS],
        }
        config = body.get("image_config")
        ratio = config.get("aspect_ratio") if isinstance(config, dict) else None
        if ratio in RATIOS:
            outbound["image_config"] = {"aspect_ratio": ratio}
        return outbound, bound()


def select(endpoints, account_models, zdr):
    """The pinned endpoint, only while its published terms fit the bound."""
    if not any(row.get("id") == MODEL for row in account_models):
        return None
    if not any(row.get("model_id") == MODEL and row.get("tag") == TAG for row in zdr):
        return None
    entries = [entry for entry in endpoints if entry.get("tag") == TAG]
    if len(entries) != 1:
        return None
    entry = entries[0]
    pricing, name, context = entry.get("pricing"), entry.get("provider_name"), entry.get("context_length")
    if (entry.get("model_id") != MODEL or type(entry.get("status")) is not int or entry["status"] != 0
            or type(context) is not int or not 0 < context <= CONTEXT
            or "max_tokens" not in (entry.get("supported_parameters") or ())
            or not isinstance(name, str) or not name.strip() or not isinstance(pricing, dict)):
        return None
    try:
        prices = {key: Decimal(str(rate)) for key, rate in pricing.items() if key not in UNUSED}
    except (ArithmeticError, ValueError):
        return None
    if not RATES.keys() <= prices.keys():
        return None
    for key, rate in prices.items():
        ceiling = RATES[key] / 1_000_000 if key in RATES else Decimal(0) if key in FREE else None
        if ceiling is None or not rate.is_finite() or not 0 <= rate <= ceiling:
            return None
    return Route(TAG, name)
