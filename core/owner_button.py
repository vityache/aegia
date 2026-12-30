"""A question only the owner of the current turn can answer, never the model."""

import asyncio
import logging
from uuid import uuid4

from agent.i18n import t

from .words import means

log = logging.getLogger(__name__)
SEND_SECONDS = 20
ALWAYS, SHOW = "always", "show"
_open = {}  # the two buttons of every card now waiting, by its id


def tell(ingress, chat: str, text: str) -> bool:
    """A plain message to the owner of this turn, sent by the tool and not by the model."""
    if ingress.adapter is None:
        return False
    try:
        sent = asyncio.run_coroutine_threadsafe(ingress.adapter.send(chat_id=chat, content=text), ingress.loop)
        return bool(sent.result(timeout=SEND_SECONDS).success)
    except Exception as exc:
        log.warning("Owner message failed type=%s", type(exc).__name__)
        return False


def typed(session: str, text: str) -> str | None:
    """The button meant by a plain yes or no in any language.

    Hermes takes only a number or the button's own words; for it any other word is a new
    message that withdraws the card.
    """
    from approval import clarify_gateway

    card = clarify_gateway.get_pending_for_session(session, include_choice_prompts=True)
    buttons = _open.get(card.clarify_id) if card else None
    if buttons is None:
        return None
    return buttons[0] if means("yes", text) else buttons[1] if means("no", text) else None


def confirm(ingress, session: str, chat: str, question: str, yes: str, no: str, always: str = "", show: str = "") -> bool | str | None:
    """True or False by the owner's choice, None when nobody answered. ALWAYS and SHOW for the buttons of that name.

    Runs on the tool's worker thread. The card is Hermes' own clarify prompt, so
    it is bound to this turn's sender, and /stop withdraws it.
    """
    from approval import clarify_gateway

    adapter = ingress.adapter
    if adapter is None or not session:
        return None
    ident = uuid4().hex[:10]
    extra = {label: name for name, label in ((ALWAYS, always), (SHOW, show)) if label and label not in (yes, no)}
    choices = [yes, *extra, no]
    clarify_gateway.register(ident, session, question, choices)
    _open[ident] = yes, no
    try:
        return _answer(ingress, session, chat, question, choices, ident, extra)
    finally:
        _open.pop(ident, None)


def _answer(ingress, session, chat, question, choices, ident, extra):
    from approval import clarify_gateway

    adapter, yes, no = ingress.adapter, choices[0], choices[-1]
    try:
        card = asyncio.run_coroutine_threadsafe(adapter.send_clarify(
            chat_id=chat, question=question, choices=choices, clarify_id=ident, session_key=session), ingress.loop)
        sent = bool(card.result(timeout=SEND_SECONDS).success)
    except Exception as exc:
        log.warning("Owner card failed type=%s", type(exc).__name__)
        sent = False
    if not sent:
        clarify_gateway.resolve_gateway_clarify(ident, no)
    answer = clarify_gateway.wait_for_response(ident, clarify_gateway.get_clarify_timeout())
    if not sent:
        return None
    if answer is None and callable(getattr(type(adapter), "retire_clarify_card", None)):
        asyncio.run_coroutine_threadsafe(
            adapter.retire_clarify_card(ident, t("aegia.button.expired")), ingress.loop)
    if answer is None or answer in (no, clarify_gateway.CANCELLED, clarify_gateway.SKIPPED):
        return False if answer == no else None
    if answer in extra:
        return extra[answer]
    # A typed "yes" is as good as the button; any other words are not a consent.
    return answer == yes or means("yes", answer)
