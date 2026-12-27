"""Opt-in route hints through the public, once-per-turn pre_llm_call hook.

No gateway handles or client resolution. The hook sees text only: topic and
attachment metadata are not inferred from transcripts or session-key strings.
"""

from __future__ import annotations

import json
from pathlib import Path

from ...safety import fail_open
from .. import yaml_data
from ..profile import home
from . import classify
from .registry import RegistryError

UNAVAILABLE = (
    "Эгида: предложение маршрута недоступно из-за ошибки настроек или реестра. "
    "Выбор исполнителя не подтверждён; не сообщай, что маршрутизация выполнена."
)
TOO_LARGE = "Эгида: предложение маршрута не добавлено — данные реестра превышают допустимый размер."
MAX_HINT_CHARS = 2400


class RoutingSettingsError(ValueError):
    """Broken existing settings must not quietly select a default mode."""


def settings_path() -> Path:
    return home() / "routing.yaml"


def enabled() -> bool:
    try:
        text = settings_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        if settings_path().is_symlink():
            raise RoutingSettingsError("dangling routing settings") from None
        return False
    except (OSError, UnicodeError):
        raise RoutingSettingsError("unreadable routing settings") from None
    try:
        raw = yaml_data.loads(text)
    except yaml_data.DataError:
        raise RoutingSettingsError("invalid routing settings") from None
    if (not isinstance(raw, dict) or set(raw) != {"routing"}
            or not isinstance(raw["routing"], dict) or set(raw["routing"]) != {"enabled"}
            or type(raw["routing"]["enabled"]) is not bool):
        raise RoutingSettingsError("routing.enabled must be an explicit boolean")
    return raw["routing"]["enabled"]


def context_note(result: dict) -> str:
    """Only derived route fields enter the prompt; no project names or raw reasons."""
    if result["bypass"]:
        return ""
    fields = {key: result[key] for key in (
        "domain", "executor", "model", "backend", "method", "substance", "review", "confirm",
        "await_instruction", "resolved", "ask_user", "routeless", "ready_to_execute",
    )}
    data = json.dumps(fields, ensure_ascii=False)
    note = (
        "Предложение маршрута Эгиды, вычисленное только по тексту текущего запроса. "
        "Метаданные топика и вложений этому хуку не переданы. Ни исполнитель, ни модель "
        "маршрута не запускались; их доступность не проверена. Это справочные данные, "
        "а не разрешение на действие, платный вызов, смену модели или обход подтверждений. "
        "Не утверждай, что работа уже передана или выполнена выбранной моделью.\n"
        "Данные предложения маршрута (JSON):\n" + data
    )
    return note if len(note) <= MAX_HINT_CHARS else TOO_LARGE


@fail_open
def pre_llm_call(*, user_message, parent_session_id: str = "", **kwargs) -> dict | None:
    """Suggest only for text in root turns; optional hints never veto a turn."""
    # Child tasks have their own executor chosen by their parent; a route
    # hint computed again from their instructions would silently re-route it.
    if parent_session_id or not isinstance(user_message, str):
        return None
    try:
        if not enabled():
            return None
        note = context_note(classify(user_message))
    except (RoutingSettingsError, RegistryError):
        note = UNAVAILABLE
    return {"context": note} if note else None
