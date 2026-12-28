"""Model tool calls via the pinned gateway and the Telegram transport stand."""

import json
import os
from pathlib import Path
import time

from PIL import Image, ImageChops, ImageDraw, ImageFont
import pytest

from aegia_plugin.core.pilot_agent_tools import TOOLS
from test_pilot_routes import FONT, prepare, telegram
from test_stand import stand

CANARY = "КАЛЕНДАРЬ"
OCR_MODELS = "AEGIA_TEST_OCR_MODELS"


def prepare_agent(home, env):
    prepare(home, env)
    env["AEGIA_STAND_AGENT_TOOLS"] = "1"
    path = home / "config.yaml"
    profile = json.loads(path.read_text())
    settings = profile["plugins"]["entries"]["aegia"]["settings"]["pilot"]
    models = Path(os.environ[OCR_MODELS])
    settings.update(agent_tools=True, auto_local_image=True,
                    image_ocr={name: str(models / f"{name}.onnx") for name in ("det", "rec")})
    profile["platform_toolsets"]["telegram"].append("aegia_pilot")
    profile["tools"]["tool_search"] = {"enabled": "off"}
    path.write_text(json.dumps(profile))


def model_choice(name=None, **args):
    choices = ([{"name": name, "args": args}, {"text": "Стенд получил результат."}]
               if name else [{"text": "Уточнение от обычного агента."}])
    stand.call(stand.PORT, "/ctl/model-choices", choices)


def run_tool_turn(home, gateway, label, request, *, kind="message", file=None, expected=None,
                  document=False, reply_to=None):
    state = stand.call(stand.PORT, "/ctl/state")
    started = time.monotonic()
    event, _ = telegram(gateway, label, request, kind=kind, file=file, expected=expected,
                        document=document, reply_to=reply_to, timeout=40)
    stand.wait_idle(home, 40, gateway)
    events = stand.call(stand.PORT, f"/ctl/events?since={state['seq']}")
    calls = [e for e in events if e["dir"] == "model_evidence"]
    for call in calls:
        assert set(TOOLS) <= set(call["tools"])
        body = json.dumps(call["messages"], ensure_ascii=False)
        assert "data:image" not in body and '"image_url"' not in body
        assert "/image_cache/" not in body and "/cache/images/" not in body
        assert "/plugin-data/aegia/media/" not in body
    chosen = [name for call in calls for name in call["chosen"]]
    result = [message["content"] for call in calls[-1:] for message in call["messages"]
              if message["role"] == "tool"]
    print(f"{label} finished={time.monotonic() - started:.2f} model_requests={len(calls)} selected={chosen}")
    return event, events, calls, chosen, result


def make_local_image(path, label=CANARY, location=(271, 131)):
    image = Image.new("RGB", (580, 280), "#8ca2ab")
    x, y = location
    draw = ImageDraw.Draw(image)
    draw.rectangle((x - 20, y - 10, x + 250, y + 58), fill="#eeeeee")
    draw.text((x, y), label, fill="#171717", font=ImageFont.truetype(FONT, 34))
    image.save(path)


@pytest.mark.skipif(not os.environ.get(OCR_MODELS), reason="Provisioned local OCR models")
def test_agent_tools_route_privately_through_telegram(tmp_path):
    source = tmp_path / "source-private-fixture.png"
    make_local_image(source)

    def exercise(home, gateway):
        model_choice("aegia_image_read", source="attachment", mode="text")
        text, events, calls, chosen, results = run_tool_turn(
            home, gateway, "agent-ocr-caption", "Перепиши всё, что здесь напечатано.",
            kind="photo", file=source, expected=CANARY)
        assert chosen == ["aegia_image_read"]
        assert any('"delivered"' in receipt for receipt in results)
        assert CANARY not in json.dumps(calls, ensure_ascii=False)
        image_id = next(e["message_id"] for e in events if e["dir"] == "in")

        model_choice()
        _, _, calls, chosen, _ = run_tool_turn(
            home, gateway, "agent-reply-to-ocr", "Как была выполнена эта операция?",
            reply_to=text["message_id"], expected="Уточнение от обычного агента")
        assert not chosen and CANARY not in json.dumps(calls, ensure_ascii=False)

        model_choice("aegia_image_replace_text", source="reply", old_text="ФРАГМЕНТ_1", new_text="ФРАГМЕНТ_2")
        event, _, calls, chosen, results = run_tool_turn(
            home, gateway, "agent-replace-reply", "Пусть вместо слова «КАЛЕНДАРЬ» будет «РАСПИСАНИЕ».",
            reply_to=image_id, document=True)
        assert chosen == ["aegia_image_replace_text"]
        assert any('"delivered"' in receipt for receipt in results)
        assert CANARY not in json.dumps(calls, ensure_ascii=False)
        png = Path(event["file"])
        saved = list((home / "plugin-data/aegia/media").glob("*.png"))
        assert len(saved) == 1 and png.read_bytes() == saved[0].read_bytes()
        with Image.open(png) as changed, Image.open(source) as original:
            assert changed.size == original.size and changed.format == "PNG"
            box = ImageChops.difference(changed.convert("RGB"), original.convert("RGB")).getbbox()
            assert box and 250 <= box[0] < box[2] <= 522 and 120 <= box[1] < box[3] <= 190

        for label, request in (("agent-contrast", "Сделай контраст чуть сильнее."),
                               ("agent-add", "Добавь внизу подпись.")):
            model_choice()
            _, events, calls, chosen, _ = run_tool_turn(
                home, gateway, label, request, kind="photo", file=source,
                expected="Уточнение от обычного агента")
            assert len(calls) == 1 and not chosen
            assert CANARY not in json.dumps(calls, ensure_ascii=False)
            assert not any(e.get("method") == "sendDocument" for e in events)

        model_choice("terminal", command="printf WRONG_PRIVATE_ROUTE")
        _, _, _, chosen, results = run_tool_turn(
            home, gateway, "agent-block-generic-tool", "Проверь, читается ли подпись.",
            reply_to=image_id, expected="Стенд получил результат")
        assert chosen == ["terminal"]
        assert any("частного вложения" in receipt and "WRONG_PRIVATE_ROUTE" not in receipt for receipt in results)

        _, events, calls, chosen, _ = run_tool_turn(
            home, gateway, "agent-refusal", "Посмотри фото, но не обрабатывай локально.",
            kind="photo", file=source, expected="Локальную обработку не запускаю")
        assert not calls and not chosen and not any(e.get("method") == "sendDocument" for e in events)

        state = stand.call(stand.PORT, "/ctl/state")
        forwarded = stand.call(stand.PORT, "/ctl/photo", {
            "path": str(source), "caption": "Прочитай надпись.", "forwarded": True,
        })
        stand.wait_reply(stand.PORT, state["seq"], 20, gateway, "своим вложением")
        _, _, calls, _, _ = run_tool_turn(
            home, gateway, "agent-foreign-reply", "Тогда всё же прочти текст.",
            reply_to=forwarded["message_id"], expected="своим вложением")
        assert not calls

        _, _, calls, _, _ = run_tool_turn(
            home, gateway, "agent-youtube-fast", "Сколько просмотров у последнего видео https://www.youtube.com/@standChannel",
            expected="482")
        assert not calls
        _, _, calls, _, _ = run_tool_turn(
            home, gateway, "agent-browser-status-after-youtube", "Посмотри, что сейчас делает Chrome.",
            expected="Проверка стенда завершена")
        assert len(calls) == 1
        _, _, calls, _, _ = run_tool_turn(
            home, gateway, "agent-pixel-shortcut", "Замени надпись в области 255 123 520 187 на «ПЛАН».",
            kind="document", file=source, document=True)
        assert not calls

    stand.run(tmp_path / "stand", messages=[], configure=prepare_agent, exercise=exercise)


def configure_desktop(env):
    for name in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"):
        if name in os.environ:
            env[name] = os.environ[name]
    env["HERMES_CUA_DRIVER_CMD"] = os.environ["AEGIA_TEST_CUA_DRIVER"]


@pytest.fixture
def observation_windows():
    import subprocess

    assert os.environ.get("DISPLAY") and os.environ.get("AEGIA_TEST_CUA_DRIVER")
    windows = []
    try:
        # Distinct geometry and fill identify the exact target in the delivered file.
        for title, color, size in (("Plan North", "#ff0000", "280x100+10+10"),
                                    ("Plan South", "#00ff00", "320x210+5+5")):
            windows.append(subprocess.Popen(
                ["xmessage", "-title", title, "-geometry", size, "-background", color, "Synthetic content"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            time.sleep(.3)
        yield
    finally:
        for process in reversed(windows):
            stand.stop(process)


@pytest.mark.skipif(not all(os.environ.get(k) for k in (OCR_MODELS, "AEGIA_TEST_CUA_DRIVER")),
                    reason="Provisioned local OCR and isolated cua-driver display")
def test_agent_tools_observe_only_the_requested_window(tmp_path, observation_windows):
    def configure(home, env):
        prepare_agent(home, env)
        configure_desktop(env)

    def exercise(home, gateway):
        # xmessage publishes no words, so she must say so and not invent them.
        model_choice("aegia_window", operation="read", window="Xmessage", project="South")
        _, status_events, _, chosen, results = run_tool_turn(
            home, gateway, "agent-window-read", "Что написано в окне Xmessage с планом South?",
            expected="Стенд получил результат")
        assert chosen == ["aegia_window"] and any('"read"' in receipt and "не отдаёт текст" in receipt for receipt in results)
        status_id = next(e["message_id"] for e in status_events if e["dir"] == "in")

        model_choice("aegia_window_screenshot", window="Xmessage", project="South")
        shot, _, _, chosen, results = run_tool_turn(
            home, gateway, "agent-window-screenshot", "Покажи мне картинкой это же окно.",
            reply_to=status_id, document=True)
        assert chosen == ["aegia_window_screenshot"] and any('"delivered"' in receipt for receipt in results)
        with Image.open(shot["file"]) as image:
            assert image.format == "PNG" and image.size == (320, 210)
            assert (255, 0, 0) not in set(image.convert("RGB").get_flattened_data())

        model_choice("aegia_window_screenshot", window="Xmessage")
        _, events, _, chosen, results = run_tool_turn(
            home, gateway, "agent-window-ambiguous", "Сделай снимок окна Xmessage.",
            expected="Стенд получил результат")
        assert chosen == ["aegia_window_screenshot"] and any('"clarify"' in receipt for receipt in results)
        assert not any(e.get("method") == "sendDocument" for e in events)

    stand.run(tmp_path / "stand", messages=[], configure=configure, exercise=exercise)
