"""Write a new owner's home: settings, sign-ins, guard and spend ceiling. An existing home is never touched."""

import contextlib
from dataclasses import asdict, dataclass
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

from ..core import capabilities, decisions, desktop, direct_plans, identity, limits, strong, timetable
from ..core.channels import CHAT
from ..core.plans import PLANS

PACKAGE = Path(__file__).resolve().parents[1]
UNFINISHED = ".setup-unfinished"
FIRST_START = ".first-start"
PLACE = "place.json"  # only a home made by the installer has it, and only such a home is changed or removed from the settings page
# How Hermes calls each access. "chatgpt" and "nous-portal" are names it keeps for itself.
ACCESS = {"openrouter": ("openrouter", "chat_completions"), "chatgpt": ("chatgpt-plan", "codex_responses"),
          "nous": ("nous-plan", "chat_completions"), "grok": ("xai-oauth", "codex_responses"),
          "minimax": ("minimax-oauth", "anthropic_messages"),
          **{name: (service.provider, "chat_completions") for name, service in direct_plans.KEYS.items()}}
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
    key: str | None = None  # OpenRouter's or a plan's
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

    def save(self):
        private(self.home / PLACE, json.dumps({name: value for name, value in asdict(self).items() if name != "home"}) + "\n")

    @classmethod
    def load(cls, home):
        """The place of an installed Aegia, or nothing for one put together by hand."""
        try:
            return cls(home, **json.loads((home / PLACE).read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None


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


# The side calls the owner can tell apart; the page shows every other one as "others".
HELPERS = {"guard": ("aegia_reviewer", "approval"), "pictures": ("vision",), "summary": ("compression",), "titles": ("title_generation",),
           "learning": ("background_review", "curator")}


def _helper_slots(settings):
    """Side calls that go through Aegia's own door. One the owner sent elsewhere by hand is not hers to change."""
    door = str(settings["model"].get("base_url") or "").removesuffix("/v1") + "/task/"
    mine = {name: slot for name, slot in (settings.get("auxiliary") or {}).items()
            if isinstance(slot, dict) and str(slot.get("base_url") or "").startswith(door)}
    named = {name for names in HELPERS.values() for name in names}
    groups = {**HELPERS, "others": tuple(name for name in mine if name not in named)}
    return {group: [mine[name] for name in names if name in mine] for group, names in groups.items()}


def helpers(settings):
    """The model of each group of helpers: "" for the ordinary one, None for several different ones."""
    ordinary, found = settings["model"]["default"], {}
    for group, slots in _helper_slots(settings).items():
        models = {slot.get("model") or ordinary for slot in slots}
        if models:
            found[group] = None if len(models) > 1 else "" if models == {ordinary} else models.pop()
    return found


# Hermes asks through Aegia first: what she has already asked about is not asked again. Without her its own card stays.
ONE_QUESTION = {"transport": decisions.TRANSPORT, "transport_fallback": "builtin"}


def _talk_only(access):
    return access in PLANS and PLANS[access].talk_only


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
             "cloud_pictures": True, "delivery": True, "roles": True, "self_check": True, "remember_decisions": True, **({} if router else {"plan": access}), **({"door": place.port} if direct else {})}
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
        "security": {"allow_lazy_installs": False, "approval": dict(ONE_QUESTION)},
        "tools": {"tool_search": {"enabled": False}},
        "web": {"search_backend": "ddgs", "extract_backend": "keenable"},
        "image_gen": {"provider": "openrouter", "model": "google/gemini-nano-banana-3", "openrouter": {"surface": "chat"}},
        "stt": {"provider": "local", "language": ""},
        "cron": {"proactive": False, **({"model_provider": timetable.NOBODY} if _talk_only(access) else {})},
        **({"curator": {"enabled": False}} if _talk_only(access) else {}),  # it tidies up at night, without the owner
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


def _access_known(choice, settings, local):
    """What Hermes finds in its environment about the model."""
    known = {"AEGIA_BUDGET_ADAPTER_KEY": local, **({} if choice.access in DIRECT else {"AEGIA_BUDGET_SOURCE": "adapter"})}
    if choice.access == "openrouter":
        known["OPENROUTER_BASE_URL"] = settings["model"]["base_url"]
    if service := direct_plans.KEYS.get(choice.access):
        known[service.variable] = choice.key
        if service.address:
            known[service.address] = settings["model"]["base_url"]
    return known


ACCESS_NAMES = {"AEGIA_BUDGET_SOURCE", "OPENROUTER_BASE_URL",
                *(name for service in direct_plans.KEYS.values() for name in (service.variable, service.address) if name)}


def _channel_known(choice):
    known = {}
    if choice.token:
        known.update(TELEGRAM_BOT_TOKEN=choice.token, TELEGRAM_ALLOWED_USERS=choice.owner, TELEGRAM_HOME_CHANNEL=choice.owner)
    if choice.chat:
        known.update(AEGIA_CHAT_ALLOWED_USERS=choice.owner, AEGIA_CHAT_HOME_CHANNEL=choice.owner)
    return known


CHANNEL_NAMES = {name: {f"{prefix}_{rest}" for rest in ("BOT_TOKEN", "ALLOWED_USERS", "HOME_CHANNEL")}
                 for name, prefix in (("telegram", "TELEGRAM"), (CHAT, "AEGIA_CHAT"))}


def _yaml(settings):
    return yaml.safe_dump(settings, allow_unicode=True, sort_keys=False)


def _ceiling(choice):
    if choice.access not in PRICED:
        return {"enabled": False}
    return {"enabled": True, "per_day": f"{choice.per_day.normalize():f}", "on_limit": "stop", "zdr": choice.zdr}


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
    if choice.access == "openrouter":
        private(home / ".secrets" / "openrouter.key", choice.key + "\n")
    known = _access_known(choice, settings, local) | _channel_known(choice)
    private(home / ".env", "".join(f"{name}={value}\n" for name, value in known.items()))
    private(home / "limits.yaml", "limits: " + json.dumps({"timezone": choice.timezone, **_ceiling(choice)}) + "\n")
    limits.settings(home / "limits.yaml")
    private(home / "reviewer.yaml", yaml.safe_dump(
        {"reviewer": {"enabled": True, "provider": settings["model"]["provider"], "model": choice.model}}, sort_keys=False))
    private(home / "relay-plugins.toml", "version = 1\n[plugins.policy.defaults]\nallowed = false\n")
    private(home / "SOUL.md", identity.profile_text())
    shutil.copytree(PACKAGE / "hooks" / "aegia-online", home / "hooks" / "aegia-online", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    (home / FIRST_START).touch(mode=0o600)
    place.save()
    private(home / "config.yaml", _yaml(settings))
    if choice.access == "openrouter":
        _pool(local, "openrouter")
    desktop.add_program(home)


# --- Changing what has been set up. Everything the owner or Aegia has added since stays as it is.


def read_config(home):
    return yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))


def catch_up(home):
    """What an older version of Aegia did not write when she was set up. A choice already made here stays."""
    now = read_config(home)
    security = now["security"] = now.get("security") or {}
    if "approval" not in security:
        security["approval"] = dict(ONE_QUESTION)
        private(home / "config.yaml", _yaml(now))


def read_env(home):
    lines = (home / ".env").read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.lstrip().startswith("#"))


def _change_env(home, gone, known):
    lines = (home / ".env").read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if line.split("=", 1)[0].strip() not in {*gone, *known}]
    private(home / ".env", "".join(line + "\n" for line in [*kept, *(f"{name}={value}" for name, value in known.items())]))


def _pilot(settings):
    return settings["plugins"]["entries"]["aegia"]["settings"]["pilot"]


def _timetable(now, new, home, access):
    """The owner's own service for tasks stays: the rules of the plan do not touch it."""
    talk_only, cron = _talk_only(access), now.setdefault("cron", {})
    if talk_only and not cron.get("model_provider"):
        cron["model_provider"] = timetable.NOBODY
        if "curator" not in now:
            now["curator"] = dict(new["curator"])
        timetable.rest(home, ACCESS[access][0])
    elif not talk_only and cron.get("model_provider") == timetable.NOBODY:
        del cron["model_provider"]
        if now.get("curator") == {"enabled": False}:
            del now["curator"]
        timetable.wake(home)


def _allow(home, models):
    """The owner has just picked these, so their own list of allowed models lets them through."""
    from ..core import yaml_data

    block = yaml_data.loads((home / "limits.yaml").read_text(encoding="utf-8"))["limits"]
    if block.get("models") and (fresh := [model for model in dict.fromkeys(models) if model not in block["models"]]):
        block["models"] = [*block["models"], *fresh]
        private(home / "limits.yaml", "limits: " + json.dumps(block, default=str) + "\n")


def _reviewer(home, provider, model):
    reviewer = yaml.safe_load((home / "reviewer.yaml").read_text(encoding="utf-8"))
    reviewer["reviewer"].update(provider=provider, model=model)
    private(home / "reviewer.yaml", yaml.safe_dump(reviewer, sort_keys=False))


def change_extras(place, model, share, picked):
    """The strong model ("" for none), its share of the ceiling, and the models of the helpers named in ``picked`` ("" for the ordinary one)."""
    home, now = place.home, read_config(place.home)
    now = strong.choose(now, model, share) if model else strong.forget(now)
    ordinary = now["model"]["default"]
    for group, slots in _helper_slots(now).items():
        if group in picked:
            for slot in slots:
                slot["model"] = picked[group] or ordinary
    _allow(home, [name for name in picked.values() if name])
    _reviewer(home, now["model"]["provider"], now["auxiliary"]["aegia_reviewer"]["model"])
    private(home / "config.yaml", _yaml(now))


def change_model(choice, place, keep=True):
    """Another service, another model or another ceiling. With ``keep`` the strong model and the helpers' own models stay while the service does."""
    from ..core import yaml_data

    home, now, new = place.home, read_config(place.home), config(choice, place)
    router = choice.access == "openrouter"
    keep = keep and router and now["model"].get("provider") == new["model"]["provider"]
    own = {name: slot["model"] for name, slot in (now.get("auxiliary") or {}).items()
           if isinstance(slot, dict) and slot.get("model") not in (None, now["model"]["default"])} if keep else {}
    chosen = strong.settings(now) if keep else None
    if chosen is None or chosen.model == choice.model:
        now = strong.forget(now)
    now["model"] = new["model"]
    now["providers"] = {**{name: route for name, route in (now.get("providers") or {}).items()
                           if name not in [known for known, _ in ACCESS.values()]}, **new["providers"]}
    before = {name: slot for name, slot in (now.get("auxiliary") or {}).items() if name != "openrouter_model"}
    now["auxiliary"] = {**before, **{name: {**slot, "model": own[name]} if name in own else slot for name, slot in new["auxiliary"].items()}}
    pilot = _pilot(now)
    for name in ("plan", "door"):
        pilot.pop(name, None)
    pilot.update({name: value for name, value in _pilot(new).items() if name in ("plan", "door")})
    for tools in now["platform_toolsets"].values():
        if router and "image_gen" not in tools:
            tools.append("image_gen")
        elif not router and "image_gen" in tools:
            tools.remove("image_gen")
    _timetable(now, new, home, choice.access)
    if router:
        private(home / ".secrets" / "openrouter.key", choice.key + "\n")
    _change_env(home, ACCESS_NAMES, _access_known(choice, new, (home / ".secrets/adapter.key").read_text().strip()))
    block = yaml_data.loads((home / "limits.yaml").read_text(encoding="utf-8"))["limits"]
    if router and block.get("models") and choice.model not in block["models"]:
        block["models"] = [*block["models"], choice.model]  # the owner has just allowed it
    private(home / "limits.yaml", "limits: " + json.dumps(block | _ceiling(choice), default=str) + "\n")
    limits.settings(home / "limits.yaml")
    _reviewer(home, new["model"]["provider"], now["auxiliary"]["aegia_reviewer"]["model"])
    private(home / "config.yaml", _yaml(now))
    if router:
        _pool((home / ".secrets/adapter.key").read_text().strip(), "openrouter")
    _forget_picked_models(home)


def _forget_picked_models(home):
    """A model picked in a conversation belongs to the service of that day."""
    from gateway.config import load_gateway_config
    from gateway.session import SessionStore

    settings = load_gateway_config()
    store = SessionStore(settings.sessions_dir, settings)
    for entry in store.list_sessions():
        if entry.model_override:
            store.set_model_override(entry.session_key, None)


def add_channel(name, place, *, token=None, owner=None):
    """One more place to talk. In the chat the owner stays who they were, so the conversation there goes on."""
    home, now = place.home, read_config(place.home)
    pilot = _pilot(now)
    choice = Choice(model="", chat=name == CHAT, token=token, owner=owner or pilot["owners"][0])
    new = config(choice, place)
    now["platforms"][name] = new["platforms"][name]
    now["platform_toolsets"][name] = list(next(iter(now["platform_toolsets"].values())))
    pilot["owners"] = list(dict.fromkeys([*pilot["owners"], choice.owner]))
    _change_env(home, CHANNEL_NAMES[name], _channel_known(choice))
    private(home / "config.yaml", _yaml(now))


def drop_channel(name, place):
    now = read_config(place.home)
    if list(now["platforms"]) == [name]:
        raise ValueError("the last channel")
    for part in ("platforms", "platform_toolsets"):
        now[part].pop(name, None)
    _change_env(place.home, CHANNEL_NAMES[name], {})
    private(place.home / "config.yaml", _yaml(now))


def finished(home):
    (home / UNFINISHED).unlink(missing_ok=True)
