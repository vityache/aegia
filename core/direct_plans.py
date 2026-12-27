"""Plans whose rules admit Hermes and forbid middlemen. Hermes asks these services by itself; Aegia only opens the door.

One word to the model before the installation ends: a key or a sign-in may be good and the plan still missing.
"""

import asyncio
from dataclasses import dataclass
import logging
import re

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


KEYS = {"mistral": Service("Mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
        # Z.ai has a second address, where the same key spends the wallet and not the plan.
        "zai": Service("Z.ai", "https://api.z.ai/api/coding/paas/v4", "GLM_API_KEY", "GLM_BASE_URL")}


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


def shown(name):
    """grok-4.7 is read as Grok 4.7."""
    words = name.removesuffix("-latest").split("-")
    return " ".join("GLM" if word == "glm" else word[:1].upper() + word[1:] for word in words)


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


async def with_key(service, key, base=None):
    """The plan's models, the first one having answered."""
    base, headers = base or KEYS[service].base, {"Authorization": f"Bearer {key}"}
    try:
        status, listed = await _ask(base + "/models", headers)
        if status in (401, 403):
            raise Refused("key")
        names = {"mistral": _mistral, "zai": _zai}[service](listed["data"]) if status == 200 else []
        if not names:
            raise Refused("unreachable")
        _admitted(*await _ask(base + "/chat/completions", headers, {
            "model": names[0], "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1}))
    except (ClientError, TimeoutError, LookupError, TypeError, AttributeError, UnicodeError) as exc:
        log.warning("%s was not reached: %s", KEYS[service].name, type(exc).__name__)
        raise Refused("unreachable") from None
    return names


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
    return names
