"""Aegia profile identity with a non-destructive upgrade of the stock persona."""

from pathlib import Path
import re

STOCK_IDENTITY = "You are Hermes Agent, built by Nous Research. "
TEMPLATE = Path(__file__).with_name("templates") / "SOUL.md"
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}")


def profile_text(existing: str = "") -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    if existing.startswith(template):
        return existing
    # Upgrade only the exact bundled prefix. Leave owner-written paragraphs intact.
    intro, _, body = template.split("\n\n", 2)
    previous = f"{intro}\n\n{body}"
    if existing.startswith(previous):
        return template + existing[len(previous):]
    remaining = existing.removeprefix(STOCK_IDENTITY)
    return f"{template}\n{remaining}" if remaining else template


def session_identity(session):
    from .channels import own

    if not own(session):
        return ""
    model, provider = session.get("model", ""), session.get("provider", "")
    if not MODEL_ID.fullmatch(model) or not MODEL_ID.fullmatch(provider):
        return ""
    return (f"Модель Эгиды в этой сессии — {model}, провайдер — {provider}. "
            "На вопрос о модели называй эти данные. Исполнитель поручения определяется отдельно.")
