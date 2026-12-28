"""Native tool gate, gateway bridge, Telegram card and answer queue; no network."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from test_mandatory_approval import requires_p1
from test_tool_gate import hermes_gate


@requires_p1
@pytest.mark.parametrize("answer", ["once", "deny", "always", "stranger", "timeout"])
def test_sg_telegram_roundtrip_uses_fresh_one_operation_consent(hermes_gate, monkeypatch, tmp_path, answer):
    import model_tools
    from gateway.config import PlatformConfig
    from gateway.run_turn_runner import TurnRunner
    from plugins.platforms.telegram.adapter import TelegramAdapter
    from tools import approval, approval_context
    from tools.registry import registry

    session = "agent:main:telegram:dm:12345"
    (tmp_path / "hermes-home/config.yaml").write_text("approvals:\n  mode: 'off'\n")
    monkeypatch.setenv("HERMES_GATEWAY_SESSION", "1")
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "telegram")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "12345")
    monkeypatch.delenv("HERMES_CRON_SESSION", raising=False)
    monkeypatch.delenv("HERMES_SINGLE_QUERY", raising=False)
    monkeypatch.setattr(approval, "_yolo_active", lambda: True)
    monkeypatch.setattr(approval, "is_approved", lambda *a: True)
    monkeypatch.setattr(approval_context, "_get_approval_timeout", lambda: 0 if answer == "timeout" else 5)
    reached, cards, callback_errors = [], [], []
    monkeypatch.setattr(registry, "dispatch", lambda name, args, **kw: (
        reached.append(dict(args)) or '{"error":"synthetic missing directory"}'))

    def no_persistence(*args, **kwargs):
        pytest.fail("mandatory consent tried to persist a grant")

    monkeypatch.setattr(approval, "_persist_choice", no_persistence)
    adapter = TelegramAdapter(PlatformConfig(enabled=True, token="synthetic-token"))
    adapter._bot = AsyncMock()
    adapter._app = MagicMock()
    loop = asyncio.new_event_loop()

    async def tap(data, user_id):
        query = SimpleNamespace(
            data=data, from_user=SimpleNamespace(id=user_id, first_name="Test owner"),
            message=SimpleNamespace(chat_id=12345, chat=SimpleNamespace(type="private"),
                                    message_thread_id=None),
            answer=AsyncMock(), edit_message_text=AsyncMock(),
        )
        await adapter._handle_callback_query(SimpleNamespace(callback_query=query), None)
        return query

    async def answer_card(buttons):
        try:
            if answer == "stranger":
                refused = await tap(buttons[0].callback_data, 99999)
                assert refused.answer.await_count == 1
                refused.edit_message_text.assert_not_awaited()
                assert not reached
            choice = "deny" if answer == "stranger" else answer
            data = buttons[0].callback_data.replace("ea:once:", f"ea:{choice}:")
            await tap(data, 12345)
        except BaseException as exc:
            callback_errors.append(exc)
            approval.resolve_gateway_approval(session, "deny")

    async def send_message(**payload):
        cards.append(payload)
        return SimpleNamespace(message_id=42)

    adapter._bot.send_message.side_effect = send_message
    turn = object.__new__(TurnRunner)
    turn._approval_owner = None
    turn._ctx = SimpleNamespace(
        _status_adapter=adapter, _status_chat_id="12345", _status_thread_metadata={},
        session_key=session, source=SimpleNamespace(platform="telegram", chat_id="12345"),
    )
    def schedule(coro, label):
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        if label == "send_exec_approval scheduling error" and answer != "timeout":
            def delivered(completed):
                if completed.result().success:
                    buttons = [b for row in cards[-1]["reply_markup"].inline_keyboard for b in row]
                    asyncio.run_coroutine_threadsafe(answer_card(buttons), loop)
            future.add_done_callback(delivered)
        return future

    turn._schedule = schedule
    turn._close_native_stream_boundary = lambda why: None
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    approval.register_gateway_notify(session, turn._approval_notify_sync)
    token = approval_context.set_current_session_key(session)
    try:
        for attempt in range(2):
            result = json.loads(model_tools.handle_function_call(
                "terminal", {"command": "rmdir /tmp/aegia-synthetic/never-created"},
                session_id="sg-telegram-session", task_id="sg-telegram-task"))
            assert not callback_errors
            assert len(cards) == attempt + 1
            card = cards[-1]
            buttons = [button for row in card["reply_markup"].inline_keyboard for button in row]
            assert [button.callback_data.split(":")[1] for button in buttons] == ["once", "deny"]
            assert "П2" in card["text"] and "never-created" in card["text"]
            assert card["chat_id"] == 12345
            assert len(reached) == (attempt + 1 if answer == "once" else 0), result
            assert "error" in result
            if answer == "once":
                assert result["error"] == "synthetic missing directory"
            else:
                assert result["error"] != "synthetic missing directory"
    finally:
        approval_context.reset_current_session_key(token)
        approval.unregister_gateway_notify(session)
        approval.clear_session(session)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loop).result(timeout=5)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        assert not thread.is_alive()
        loop.close()
