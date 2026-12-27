"""Where the owner talks to Aegia in private: Telegram and her own page in the browser."""

CHAT = "aegia_chat"
OWN = ("telegram", CHAT)


def own(session) -> bool:
    return session.get("platform") in OWN


def toolsets() -> list | None:
    """What a conversation with the owner starts with. The channel of the current turn decides, else the first set up."""
    from gateway.session_context import get_session_env
    from hermes_cli.config import load_config_readonly

    saved = load_config_readonly().get("platform_toolsets") or {}
    current = get_session_env("HERMES_SESSION_PLATFORM", "")
    names = ((current,) if current in OWN else ()) + OWN
    return next((saved[name] for name in names if isinstance(saved.get(name), list)), None)


def chat_on() -> bool:
    from hermes_cli.config import load_config_readonly

    entry = (load_config_readonly().get("platforms") or {}).get(CHAT)
    return isinstance(entry, dict) and entry.get("enabled") is True
