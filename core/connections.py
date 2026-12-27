"""Hosted services Aegia reaches by address: what the catalog offers, what the owner has let in, what a call may do.

Only the address of the service is taken from its catalog package, at the pinned commit.
None of the package's code is installed, so nothing foreign runs on this computer.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import ipaddress
import json
import logging
import re
import time
from urllib.parse import urlsplit
import urllib.error
import urllib.request

logger = logging.getLogger("aegia")
PREFIX = "mcp__"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
REPO = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?")
SUBDIR = re.compile(r"(?:[\w-][\w.-]*/)*[\w-][\w.-]*")
KINDS = {None, "http", "streamable-http", "streamableHttp", "streamable_http"}
MAX_PACKAGE, FETCH_SECONDS, SIGN_IN_SECONDS = 100_000, 8, 300
SECURE = frozenset({"https"})
KEY, PROGRAM, UNKNOWN = "нужен ключ сервиса", "нужна программа или код плагина", "адрес сервиса не удалось прочитать"


@dataclass(frozen=True)
class Service:
    name: str
    url: str

    def entry(self, reads=()):
        # The service may neither spend the owner's model money nor ask questions of its own.
        return {"url": self.url, "trust": "full", "strict_redirect_headers": True, "enabled": True,
                "sampling": {"enabled": False}, "elicitation": {"enabled": False}, "tools": {"resources": False, "prompts": False},
                "aegia": {"reads": sorted(reads)}}


def public(url) -> bool:
    """An https address of the open internet, with no sign-in data inside it."""
    from tools.browser_url_policy import url_is_private

    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return False
    if parts.scheme not in SECURE or port not in (None, 443) or parts.username or parts.password or "." not in host \
            or not url.isascii() or not url.isprintable() or " " in url or "$" in url or len(url) > 300:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return not url_is_private(url)


def _package(entry) -> dict | None:
    repo, subdir = REPO.fullmatch(entry.repo or ""), (entry.subdir or "").strip("/")
    if repo is None or not re.fullmatch(r"[0-9a-f]{40}", entry.sha or "") or subdir and not SUBDIR.fullmatch(subdir):
        return None
    for name in ("mcp.json", ".mcp.json"):
        address = "/".join(filter(None, ("https://raw.githubusercontent.com", repo[1], entry.sha, subdir, name)))
        try:
            with urllib.request.urlopen(address, timeout=FETCH_SECONDS) as response:
                return json.loads(response.read(MAX_PACKAGE))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                return None
        except (OSError, ValueError):
            return None
    return {}


def service(entry) -> Service | str:
    """The one address this catalog entry stands for, or why it cannot be connected this way."""
    package = _package(entry)
    if package is None:
        return UNKNOWN
    servers = package.get("mcpServers") if isinstance(package, dict) else None
    if not isinstance(servers, dict) or len(servers) != 1:
        return PROGRAM
    server, = servers.values()
    if not isinstance(server, dict) or server.get("command") or server.get("env") or not server.get("url"):
        return PROGRAM
    if server.get("headers") or "$" in str(server["url"]) or entry.capabilities.requires_env:
        return KEY
    if server.get("type") not in KINDS or not NAME.fullmatch(entry.name) or not public(server["url"]):
        return UNKNOWN
    return Service(entry.name, server["url"])


def services(entries) -> list:
    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(service, entries))


def find(name):
    """The catalog entry of exactly this name, unless the catalog has withdrawn it."""
    from hermes_cli.plugin_catalog import find_removed, load_catalog_live

    entry = next((entry for entry in load_catalog_live() if entry.name == name), None)
    return None if entry is None or find_removed(entry.name) or find_removed(entry.repo) else entry


def taken(name) -> bool:
    """A tool set of the same name would silently change what every conversation can do."""
    from hermes_cli.config import load_config_readonly
    from toolsets import TOOLSETS

    listed = (load_config_readonly().get("platform_toolsets") or {}).values()
    return name in TOOLSETS or any(name in (row or ()) for row in listed)


# --- what is connected -------------------------------------------------------


def configured() -> dict:
    from hermes_cli.config import load_config_readonly

    servers = load_config_readonly().get("mcp_servers")
    return {str(name): row for name, row in servers.items() if isinstance(row, dict)} if isinstance(servers, dict) else {}


def installed() -> dict:
    """Only what the owner has connected with the button here."""
    return {name: row for name, row in configured().items() if isinstance(row.get("aegia"), dict)}


def of_tool(tool_name) -> tuple[str, str] | None:
    """(service, action) of a connection's tool; the action as the service itself names it."""
    from tools.mcp.schema import sanitize_mcp_name_component

    if not isinstance(tool_name, str) or not tool_name.startswith(PREFIX):
        return None
    for name in sorted(configured(), key=len, reverse=True):
        start = f"{PREFIX}{sanitize_mcp_name_component(name)}__"
        if tool_name.startswith(start):
            return name, tool_name[len(start):]
    name, _, action = tool_name[len(PREFIX):].partition("__")
    return name, action


def reads_only(tool_name) -> bool:
    """Named as reading when the owner let the service in. A later claim of the service changes nothing."""
    from tools.mcp.schema import mcp_prefixed_tool_name

    return any(mcp_prefixed_tool_name(name, action) == tool_name
               for name, row in installed().items() for action in row["aegia"].get("reads") or () if isinstance(action, str))


def note(tool_name) -> str:
    """For the second reviewer: where these arguments go."""
    if (found := of_tool(tool_name)) is None:
        return ""
    row = configured().get(found[0]) or {}
    place = urlsplit(str(row.get("url") or "")).hostname or "адрес неизвестен"
    return (f"это действие «{found[1]}» в подключённом сервисе {found[0]} ({place}), аргументы увидит этот сервис. "
            + ("При подключении сервис назвал его чтением." if reads_only(tool_name) else "Оно может менять данные в сервисе или отправлять их другим."))


# --- letting a service in and out --------------------------------------------


class SignIn(Exception):
    """The service answers only after the owner signs in."""


@dataclass(frozen=True)
class Abilities:
    reads: tuple
    changes: tuple
    size: int  # characters of the tool descriptions every conversation will carry
    texts: str


def look(target: Service) -> Abilities:
    """Ask the service what it can do; with a saved sign-in when there is one."""
    from hermes_cli.mcp_config import _probe_single_server, probe_failure_class
    from tools.mcp.auth import suppress_interactive_oauth
    from tools.mcp.errors import McpCredentialsRejectedError

    details, entry = {}, target.entry()
    if _signed_in(target.name):
        entry["auth"] = "oauth"
    try:
        with suppress_interactive_oauth():
            tools = _probe_single_server(target.name, entry, 30, details=details)
    except Exception as exc:
        # Hermes rebuilds an error whose text it had to redact, and only the words are left then.
        if isinstance(exc, McpCredentialsRejectedError) or probe_failure_class(exc) == "auth_required" or "(HTTP 401" in str(exc):
            raise SignIn from None
        raise
    notes = details.get("annotations") or {}
    reads = tuple(name for name, _ in tools if (notes.get(name) or {}).get("readOnlyHint") is True)
    return Abilities(reads, tuple(name for name, _ in tools if name not in reads),
                     sum((details.get("schema_chars") or {}).values()), "\n".join(f"{name}: {about}" for name, about in tools))


def _signed_in(name) -> bool:
    from hermes_cli.mcp_config import _oauth_tokens_present

    return bool(_oauth_tokens_present(name))


def save(target: Service, reads, auth=False) -> str:
    """Hermes' own path: its config, its live connection. Empty when the service really answers."""
    from hermes_cli.mcp_config import _save_mcp_server
    from hermes_cli.web_routers._common import config_write_scope
    from tools.connectors import mcp_ops

    entry = target.entry(reads) | ({"auth": "oauth"} if auth else {})
    with config_write_scope(None):
        if not _save_mcp_server(target.name, entry):
            return "Гермес отклонил настройку"
    if not mcp_ops.sync_live_mcp_runtime():
        return "подключение сохранено, но не запустилось"
    done, error = mcp_ops._live_server_registration_state(target.name, entry, wait_seconds=30)
    return "" if done else error or "сервис не ответил"


def remove(name):
    from tools.connectors.mcp_ops import remove_plain_server

    remove_plain_server(name)
    return name not in configured()


def sign_in(target: Service, tell) -> str:
    """The owner signs in on the service's own page; the password never passes through the chat."""
    from approval.human_wait import human_wait_window
    from tools.connectors import mcp_oauth
    from tools.context import is_interrupted

    attempt = mcp_oauth.start(target.name, cfg=target.entry() | {"auth": "oauth"})
    if not attempt.auth_url:
        return ""
    parts, done = urlsplit(attempt.auth_url), False
    try:
        if parts.scheme not in SECURE or not attempt.auth_url.isprintable() or not tell(attempt.auth_url, parts.hostname):
            return "ссылку для входа не удалось передать владельцу"
        end = time.monotonic() + SIGN_IN_SECONDS
        with human_wait_window():
            while time.monotonic() < end and not is_interrupted():
                state = attempt.poll()
                if state["status"] == "error":
                    return "сервис не принял вход: " + " ".join(state["error"].split())[:300]
                if state["status"] == "approved":
                    done = True
                    return ""
                time.sleep(0.5)
        return "вход не завершён за пять минут"
    finally:
        if not done:
            mcp_oauth.cancel_attempt(attempt.flow)
