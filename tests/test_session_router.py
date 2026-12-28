"""The first message picks a conversation's toolsets, through native Telegram on a review checkout."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from aegia_plugin.core.pilot_agent_tools import TOOLS
from test_pilot_agent_tools import CANARY, OCR_MODELS, make_local_image, model_choice, prepare_agent
from test_stand import stand

REVIEW = os.environ.get("AEGIA_HERMES_REVIEW_CHECKOUT", "")
SUPPORTED = bool(REVIEW and (Path(REVIEW) / "gateway/session_toolsets.py").is_file())
TEXT = "Объясни простыми словами, почему лёд плавает на воде."
PHOTO = "Перенеси в чат то, что напечатано на этой фотографии."
PLAIN = "Уточнение от обычного агента"
EVERYDAY = set(TOOLS) | {"terminal", "read_file", "write_file"}


def sequence():
    return stand.call(stand.PORT, "/ctl/state")["seq"]


def wait_text(gateway, since, *wanted):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        for event in stand.call(stand.PORT, f"/ctl/events?since={since}"):
            if event["dir"] == "out" and any(word in (event.get("text") or "").casefold() for word in wanted):
                return event
        assert gateway.poll() is None
        time.sleep(.05)
    pytest.fail(f"No reply with {wanted}")


def reset(home, gateway):
    since = sequence()
    stand.call(stand.PORT, "/ctl/message", {"text": "/new"})
    reply = wait_text(gateway, since, "подтвердите", "сесси", "сеанс")
    if "подтвердите" in reply["text"].casefold():
        stand.call(stand.PORT, "/ctl/message", {"text": "/always"})
        wait_text(gateway, reply["seq"], "сесси", "сеанс")
    stand.wait_idle(home, 30, gateway)


def turn(home, gateway, request, output, photo=None):
    """The tool names of every model request this turn made."""
    since = sequence()
    if photo:
        stand.call(stand.PORT, "/ctl/photo", {"path": str(photo), "caption": request})
    else:
        stand.call(stand.PORT, "/ctl/message", {"text": request})
    wait_text(gateway, since, output.casefold())
    stand.wait_idle(home, 35, gateway)
    calls = [e for e in stand.call(stand.PORT, f"/ctl/events?since={since}") if e["dir"] == "model_evidence"]
    assert calls
    print("TOOLSETS", request[:28], [(len(c["tools"]), c["request_bytes"]) for c in calls], flush=True)
    assert len({tuple(c["tools"]) for c in calls}) == 1
    return set(calls[0]["tools"])


def stored(home):
    with sqlite3.connect(home / "state.db") as db:
        return [json.loads(row[0]) for row in db.execute(
            "SELECT json_extract(model_config, '$.session_toolsets') FROM sessions "
            "WHERE json_extract(model_config, '$.session_toolsets') IS NOT NULL")]


@contextmanager
def restarted(home, gateway, env, log):
    stand.wait_idle(home, 30, gateway)
    stand.stop(gateway)
    with log.open("w") as output:
        child = subprocess.Popen([sys.executable, str(stand.HERE / "run_gateway.py")], env=env, cwd=home,
                                 stdout=output, stderr=subprocess.STDOUT)
        try:
            yield child
        finally:
            stand.stop(child)


@pytest.mark.skipif(not SUPPORTED or not os.environ.get(OCR_MODELS), reason="Review checkout and local OCR models")
def test_first_message_fixes_the_toolsets_of_a_conversation(tmp_path):
    photo = tmp_path / "synthetic-attachment.png"
    make_local_image(photo)
    env = {}

    def configure(home, effective_env):
        nonlocal env
        prepare_agent(home, effective_env)
        env = effective_env

    def exercise(home, gateway):
        model_choice()
        assert EVERYDAY <= turn(home, gateway, TEXT, PLAIN)
        assert stored(home) == []
        # The conversation began with every tool: a photo later on does not take them away.
        model_choice("aegia_image_read", source="attachment", mode="text")
        assert EVERYDAY <= turn(home, gateway, PHOTO, CANARY, photo)
        assert stored(home) == []

        reset(home, gateway)
        model_choice("aegia_image_read", source="attachment", mode="text")
        assert turn(home, gateway, PHOTO, CANARY, photo) == set(TOOLS)
        assert stored(home) == [["aegia_pilot"]]
        model_choice()
        assert turn(home, gateway, TEXT, PLAIN) == set(TOOLS)

        with restarted(home, gateway, env, tmp_path / "gateway-restarted.log") as fresh:
            model_choice()
            assert turn(home, fresh, TEXT, PLAIN) == set(TOOLS)
            reset(home, fresh)
            model_choice()
            assert EVERYDAY <= turn(home, fresh, TEXT, PLAIN)
            assert stored(home) == [["aegia_pilot"]]

    stand.run(tmp_path / "stand", messages=[], configure=configure, exercise=exercise)
