"""Plans whose rules admit Hermes and forbid middlemen. Hermes asks these services by itself; Aegia only opens the door.

One word to the model before the installation ends: a key or a sign-in may be good and the plan still missing.
"""

import asyncio
from dataclasses import dataclass
import logging
import re
import uuid

from aiohttp import ClientError, ClientSession, ClientTimeout

log = logging.getLogger(__name__)
MINIMAX = ("MiniMax-M4", "MiniMax-M3.1-Flash", "DeepSeek-Flash")  # what the plan includes; the list of Hermes is longer


class Refused(Exception):
    """"key", "no_plan" or "unreachable"."""


@dataclass(frozen=True)
class Service:
    name: str
    base: str
    variable: str  # where Hermes looks for the key
    address: str | None = None  # where Hermes looks for another address
    provider: str = ""  # its name in Hermes
    known: tuple = ()  # its own models by its guide, when it has no list


KEYS = {"mistral": Service("Mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", provider="mistral-plan"),
        # Z.ai has a second address, where the same key spends the wallet and not the plan.
        "zai": Service("Z.ai", "https://api.z.ai/api/coding/paas/v4", "GLM_API_KEY", "GLM_BASE_URL", "zai"),
        "opencode": Service("OpenCode Go", "https://opencode.ai/zen/go/v1", "OPENCODE_GO_API_KEY", "OPENCODE_GO_BASE_URL", "opencode-go"),
        "qwen": Service("Qwen", "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1", "ALIBABA_TOKEN_PLAN_API_KEY",
                        "ALIBABA_TOKEN_PLAN_BASE_URL", "alibaba-token-plan", known=("auto", "qwen4-max", "qwen3.8-flash")),
        "deepseek": Service("DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "deepseek")}


def _version(name):
    return [int(part) for part in re.findall(r"\d+", name)]


def _mistral(rows):
    """The current general models, by the names Mistral itself moves to the newest one."""
    rows = [row for row in rows if (row.get("capabilities") or {}).get("completion_chat")
            and row["capabilities"].get("function_calling") and not row.get("deprecation")]
    names = {name for row in rows for name in (row["id"], *(row.get("aliases") or ()))}
    latest = sorted(name for name in names if re.fullmatch(r"mistral-(large|medium|small)-latest", name))
    return latest or sorted(name for name in names if name.startswith("mistral-"))


def _zai(rows):
    names = [row["id"] for row in rows if re.fullmatch(r"glm-\d+(\.\d+)?(-flash)?", row["id"])]
    return sorted(names, key=lambda name: (_version(name) + [0], "flash" not in name), reverse=True)[:4]


def _newest(rows, shape, most=4):
    """Models of one family, the newest first; within a version the light one, which plans recommend for every day."""
    names = [row["id"] for row in rows if re.fullmatch(shape, row["id"])]
    return sorted(names, key=lambda name: (_version(name) + [0], "flash" in name), reverse=True)[:most]


def _opencode(rows):
    """Hermes speaks to most of them in one way, and only those are offered. The newest of each family."""
    from hermes_cli.models import opencode_model_api_mode

    rows = [row for row in rows if opencode_model_api_mode("opencode-go", row["id"]) == "chat_completions"]
    families = (r"kimi-k\d+(\.\d+)?", r"deepseek-(flash|v\d+(\.\d+)?-flash)", r"glm-\d+(\.\d+)?", r"deepseek-v\d+(\.\d+)?-pro", r"mimo-v\d+(\.\d+)?(-pro)?")
    return [name for shape in families for name in _newest(rows, shape, 1)]


def _qwen(rows):
    own = [row["id"] for row in rows if row["id"] == "auto"]
    return own + _newest(rows, r"qwen\d+(\.\d+)?-(max|plus|flash)")


def _deepseek(rows):
    return sorted((row["id"] for row in rows if re.fullmatch(r"deepseek-(flash|v\d+(\.\d+)?-pro)", row["id"])), key=lambda name: "flash" not in name)


CHOSEN = {"mistral": _mistral, "zai": _zai, "opencode": _opencode, "qwen": _qwen, "deepseek": _deepseek}


def shown(name):
    """grok-4.7 is read as Grok 4.7."""
    words = name.removesuffix("-latest").split("-")
    names = {"glm": "GLM", "deepseek": "DeepSeek", "mimo": "MiMo"}
    return " ".join(names.get(word) or word[:1].upper() + word[1:] for word in words)


async def _ask(address, headers, body=None):
    async with ClientSession(timeout=ClientTimeout(total=60), trust_env=True) as client:
        async with client.request("POST" if body else "GET", address, headers=headers, json=body, allow_redirects=False) as answer:
            try:
                return answer.status, await answer.json(content_type=None)
            except ValueError:
                return answer.status, None


def _admitted(status, answer):
    """Being busy or out of today's share is no refusal: the plan is there."""
    said = str(answer)
    if status in (401, 402, 403) or "'1113'" in said or "(1008)" in said:  # both mean an empty wallet, that is no plan
        raise Refused("no_plan")
    if status not in (200, 429):
        raise Refused("unreachable")


def _as_hermes(service):
    """The plans admit programs by name, and it is Hermes who will ask. Its own words about itself are sent, never others."""
    from providers import get_provider_profile

    profile = get_provider_profile(KEYS[service].provider)
    return dict((profile and profile.default_headers) or {})


def _headers(service, key):
    # Go wants to know which conversation it is.
    talk = {"x-opencode-session": f"aegia-{uuid.uuid4().hex}"} if service == "opencode" else {}
    return {**_as_hermes(service), **talk, "Authorization": f"Bearer {key}"}


def _others(service, rows, names):
    """The rest of the service's list, for those who know what they want. Whether such a model talks is seen when it is chosen."""
    from hermes_cli.models import opencode_model_api_mode

    fits = {"mistral": lambda row: (row.get("capabilities") or {}).get("completion_chat") is True and not row.get("deprecation"),
            "opencode": lambda row: opencode_model_api_mode("opencode-go", row["id"]) == "chat_completions"}.get(service, lambda row: True)
    known = {name for row in rows if row["id"] in names or set(row.get("aliases") or ()) & set(names) for name in (row["id"], *(row.get("aliases") or ()))}
    return sorted({row["id"] for row in rows if fits(row)} - known - set(names))


async def _word(service, headers, model, base):
    _admitted(*await _ask(base + "/chat/completions", headers, {
        "model": model, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 16}))


async def with_key(service, key, base=None):
    """(the plan's models, the first one having answered; the rest of its list)."""
    known, base = KEYS[service], base or KEYS[service].base
    headers = _headers(service, key)
    try:
        status, listed = await _ask(base + "/models", headers)
        if status == 403 and re.search("entitlement|subscription", str(listed), re.I):
            raise Refused("no_plan")
        if status in (401, 403):
            raise Refused("key")
        rows = listed["data"] if status == 200 else []
        names = CHOSEN[service](rows) if status == 200 else list(known.known) if status in (404, 405) else []
        if not names:
            raise Refused("unreachable")
        await _word(service, headers, names[0], base)
        return names, _others(service, rows, names)
    except (ClientError, TimeoutError, LookupError, TypeError, AttributeError, UnicodeError) as exc:
        log.warning("%s was not reached: %s", known.name, type(exc).__name__)
        raise Refused("unreachable") from None


async def answers(service, key, model, base=None):
    """Does a model outside our choice talk at all? One word tells."""
    try:
        await _word(service, _headers(service, key), model, base or KEYS[service].base)
        return True
    except (Refused, ClientError, TimeoutError, UnicodeError) as exc:
        log.warning("%s: the chosen model did not answer: %s", KEYS[service].name, type(exc).__name__)
        return False


async def minimax():
    """The same after a sign-in, which Hermes keeps."""
    from hermes_cli.auth import resolve_minimax_oauth_runtime_credentials
    from hermes_cli.models import provider_model_ids

    try:
        known = await asyncio.to_thread(resolve_minimax_oauth_runtime_credentials)
        there = await asyncio.to_thread(provider_model_ids, "minimax-oauth")
        names = [name for name in MINIMAX if name in there] or there[:1]
        _admitted(*await _ask(known["base_url"] + "/v1/messages", {
            "Authorization": f"Bearer {known['api_key']}", "anthropic-version": "2023-06-01"}, {
            "model": names[0], "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 16}))
    except Refused:
        raise
    except Exception as exc:  # Hermes raises its own errors here, and none of them says more to the owner
        log.warning("MiniMax was not reached: %s", type(exc).__name__)
        raise Refused("unreachable") from None
    return names, []
