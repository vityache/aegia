"""Write a new owner's home: settings, sign-ins, guard and spend ceiling. An existing home is never touched."""

import contextlib
from dataclasses import dataclass
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
from types import SimpleNamespace

import yaml

from ..core import capabilities, desktop, direct_plans, identity, limits
from ..core.channels import CHAT

PACKAGE = Path(__file__).resolve().parents[1]
UNFINISHED = ".setup-unfinished"
FIRST_START = ".first-start"
# How Hermes calls each access. "chatgpt" and "nous-portal" are names it keeps for itself.
ACCESS = {"openrouter": ("openrouter", "chat_completions"), "chatgpt": ("chatgpt-plan", "codex_responses"),
          "nous": ("nous-plan", "chat_completions"), "grok": ("xai-oauth", "codex_responses"),
          "minimax": ("minimax-oauth", "anthropic_messages"), "mistral": ("mistral-plan", "chat_completions"),
          "zai": ("zai", "chat_completions")}
NAMES = {"chatgpt": "ChatGPT", "nous": "Nous Portal"}
PRICED = {"openrouter", "nous"}  # every request has its own price, so the ceiling works
DIRECT = {"grok", "minimax", *direct_plans.KEYS}  # Hermes asks these by itself: it knows their ways, and their rules want it so
OPENROUTER = "https://openrouter.ai/api/v1"
TELEGRAM = "https://api.telegram.org"
PORTS = range(8788, 8888)
# Hermes switches bundled backends on by itself, so everything Aegia does not use is named as disabled.
# A question waits this long: Hermes gives 90 seconds, less than it takes to read a role through. Writing anything else frees the chat at once.
PATIENCE = 1800
OPTIONAL = {"browser", "web", "image_gen", "video_gen", "dashboard_auth", "platforms", "delegation"}
USED = {"platforms/telegram", "web/ddgs", "web/keenable", "image_gen/openrouter"}


@dataclass(frozen=True)
class Choice:
    """What the owner decided on the page: where to talk, and what Aegia thinks with."""
    model: str
    chat: bool = True
    token: str | None = None  # Telegram, when it was chosen
    owner: int = 1  # the Telegram number, or the only person of the chat in the browser
    access: str = "openrouter"
    key: str | None = None  # OpenRouter's, Mistral's or Z.ai's
    per_day: Decimal | None = None
    zdr: bool = True
    language: str = "en"
    timezone: str = "UTC"

    @property
    def channels(self):
        return [name for name, on in ((CHAT, self.chat), ("telegram", self.token)) if on]


@dataclass(frozen=True)
class Place:
    home: Path
    port: int
    chat_port: int = 0
    telegram: str = TELEGRAM
    openrouter: str = OPENROUTER
    openai: str = ""  # rehearsals only
    nous: str = ""  # rehearsals only
    direct: str = ""  # rehearsals only


def state(home):
    """"new", "unfinished" after an interrupted setup, or "ready"."""
    if (home / UNFINISHED).exists():
        return "unfinished"
    return "ready" if any((home / name).exists() for name in ("config.yaml", ".env", "state.db")) else "new"


def free_ports(count):
    found = []
    for port in PORTS:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
        found.append(port)
        if len(found) == count:
            return found
    raise OSError("no free local port")


def _disabled():
    from hermes_cli.plugins import get_bundled_plugins_dir

    root = Path(get_bundled_plugins_dir())
    found = {path.parent.relative_to(root).as_posix() for path in root.glob("*/*/plugin.yaml")}
    return sorted(name for name in found - USED if name.split("/")[0] in OPTIONAL)


def _default_plugins():
    """Hermes installs its default plugins once per home unless the home says it already happened."""
    from hermes_cli.plugin_catalog import load_catalog

    return sorted(entry.name for entry in load_catalog() if entry.default)


def _tasks(provider, model, port):
    """Every side call of Hermes uses the same access and, with a port, the ceiling, under its own name in the report."""
    from hermes_cli.config import DEFAULT_CONFIG

    names = [name for name, slot in DEFAULT_CONFIG["auxiliary"].items() if isinstance(slot, dict) and "provider" in slot]
    slots = {name: {"provider": provider, "model": model, "fallback_chain": [],
                    **({"base_url": f"http://127.0.0.1:{port}/llm/task/{name}/v1"} if port else {})}
             for name in (*names, "aegia_reviewer")}
    slots["title_generation"]["prefer_fast_model"] = False
    return slots


def config(choice, place):
    from hermes_cli.config import DEFAULT_CONFIG

    base, access = f"http://127.0.0.1:{place.port}/llm/v1", choice.access
    provider, wire = ACCESS[access]
    direct, router = access in DIRECT, access == "openrouter"
    route = {"base_url": base, "key_env": "AEGIA_BUDGET_ADAPTER_KEY",
             **({"name": NAMES[access], "api_mode": wire} if access in NAMES else {})}
    known = direct_plans.KEYS.get(access)
    address = place.direct or known.base if known else None
    if access == "mistral":  # the only one Hermes has no name for
        route = {"name": "Mistral", "base_url": address, "key_env": known.variable, "api_mode": wire}
    telegram = {"enabled": True, "gateway_restart_notification": True}
    if place.telegram != TELEGRAM:
        telegram["extra"] = {"base_url": place.telegram + "/bot", "base_file_url": place.telegram + "/file/bot"}
    platforms = {"telegram": telegram, CHAT: {"enabled": True, "gateway_restart_notification": False,
                                              "extra": {"port": place.chat_port, "owner": str(choice.owner)}}}
    pilot = {"owners": [choice.owner], "agent_tools": True, "calendar_transport": True, "owner_decides": True,
             "cloud_pictures": True, "delivery": True, "roles": True, **({} if router else {"plan": access}), **({"door": place.port} if direct else {})}
    tools = [name for name in capabilities.EVERYDAY if router or name != "image_gen"]
    return {
        "_config_version": DEFAULT_CONFIG["_config_version"],
        "model": {"provider": provider, "default": choice.model, "api_mode": wire, **({"base_url": address or base} if address or not direct else {})},
        "providers": {} if direct and access != "mistral" else {provider: route},
        "fallback_providers": [],
        "auxiliary": {**({"openrouter_model": choice.model} if router else {}),
                      **_tasks(provider, choice.model, None if direct else place.port)},
        "delegation": {"fallback_providers": []},
        "auth": {"adopt_external_logins": False},
        "platforms": {name: platforms[name] for name in choice.channels},
        "platform_toolsets": {name: [*tools, "aegia_pilot"] for name in choice.channels},
        "plugins": {"enabled": ["aegia"], "disabled": _disabled(), "entries": {"aegia": {"settings": {"pilot": pilot}}}},
        "_default_plugins_installed": _default_plugins(),
        "approvals": {"mode": "smart", "timeout": PATIENCE},
        "agent": {"clarify_timeout": PATIENCE},
        "security": {"allow_lazy_installs": False},
        "tools": {"tool_search": {"enabled": False}},
        "web": {"search_backend": "ddgs", "extract_backend": "keenable"},
        "image_gen": {"provider": "openrouter", "model": "google/gemini-nano-banana-3", "openrouter": {"surface": "chat"}},
        "stt": {"provider": "local", "language": ""},
        "cron": {"proactive": False},
        "onboarding": {"profile_build": "off"},
        # "Working, iteration 6, aegia_role" tells the owner nothing the page or Telegram does not show already.
        "display": {"language": choice.language, "long_running_notifications": False},
        "timezone": choice.timezone,
    }


def private(path, text):
    """The file is never readable by others, not even while it is being written."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = path.with_name(path.name + ".new")
    fresh.unlink(missing_ok=True)
    with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        out.write(text)
    os.replace(fresh, path)


def _pool(key, provider):
    """Some side calls look for the key in Hermes' own store and not in the environment."""
    from hermes_cli import auth_commands

    pool = auth_commands.load_pool(provider)
    if not any(entry.access_token == key for entry in pool.entries()):
        with contextlib.redirect_stdout(io.StringIO()):  # it reports to a terminal nobody asked
            auth_commands._add_api_key_credential(SimpleNamespace(api_key=key, label="aegia"), provider, pool)


def write(choice, place):
    home = place.home
    if state(home) == "ready":
        raise FileExistsError(home)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    (home / UNFINISHED).touch(mode=0o600)
    settings = config(choice, place)
    key = home / ".secrets" / "adapter.key"
    local = key.read_text().strip() if key.exists() else secrets.token_urlsafe(32)
    private(key, local + "\n")
    known = {"AEGIA_BUDGET_ADAPTER_KEY": local, **({} if choice.access in DIRECT else {"AEGIA_BUDGET_SOURCE": "adapter"})}
    ceiling = {"enabled": False, "timezone": choice.timezone}
    if choice.access == "openrouter":
        private(home / ".secrets" / "openrouter.key", choice.key + "\n")
        known["OPENROUTER_BASE_URL"] = settings["model"]["base_url"]
    if service := direct_plans.KEYS.get(choice.access):
        known[service.variable] = choice.key
        if service.address:
            known[service.address] = settings["model"]["base_url"]
    if choice.access in PRICED:
        ceiling.update(enabled=True, per_day=f"{choice.per_day.normalize():f}", on_limit="stop", zdr=choice.zdr)
    if choice.token:
        known.update(TELEGRAM_BOT_TOKEN=choice.token, TELEGRAM_ALLOWED_USERS=choice.owner, TELEGRAM_HOME_CHANNEL=choice.owner)
    if choice.chat:
        known.update(AEGIA_CHAT_ALLOWED_USERS=choice.owner, AEGIA_CHAT_HOME_CHANNEL=choice.owner)
    private(home / ".env", "".join(f"{name}={value}\n" for name, value in known.items()))
    private(home / "limits.yaml", "limits: " + json.dumps(ceiling) + "\n")
    limits.settings(home / "limits.yaml")
    private(home / "reviewer.yaml", yaml.safe_dump(
        {"reviewer": {"enabled": True, "provider": settings["model"]["provider"], "model": choice.model}}, sort_keys=False))
    private(home / "relay-plugins.toml", "version = 1\n[plugins.policy.defaults]\nallowed = false\n")
    private(home / "SOUL.md", identity.profile_text())
    shutil.copytree(PACKAGE / "hooks" / "aegia-online", home / "hooks" / "aegia-online", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    (home / FIRST_START).touch(mode=0o600)
    private(home / "config.yaml", yaml.safe_dump(settings, allow_unicode=True, sort_keys=False))
    if choice.access == "openrouter":
        _pool(local, "openrouter")
    if choice.chat:
        desktop.add_program(home)


def finished(home):
    (home / UNFINISHED).unlink(missing_ok=True)
