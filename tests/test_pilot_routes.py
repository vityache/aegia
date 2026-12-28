"""Telegram ingress, native source selection and unmodified file delivery."""

import json
import os
from pathlib import Path
import re
import time

from PIL import Image, ImageChops, ImageDraw, ImageFont
import pytest

from aegia_plugin.core import identity, pilot_bindings, pilot_media, pilot_ocr
from test_stand import stand

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
REGION = (84, 71, 310, 125)


def prepare(home, env, *, local_model="stand-vision", local_port=stand.PORT, browser=True):
    settings = {"owners": [stand.OWNER], "browser_read": browser, "image_font": FONT,
                "windows": {"fixture": "Isolated fixture"},
                "attachment_vision": {"model": local_model, "base_url": f"http://127.0.0.1:{local_port}/v1"}}
    path = home / "config.yaml"
    config = json.loads(path.read_text())
    if local_model == "qwen3-vl:8b":
        settings["image_timeout"] = 80
        config["plugins"]["hook_callback_timeout"] = 90
    config["plugins"]["entries"] = {"aegia": {"settings": {"pilot": settings}}}
    if browser:
        env["AEGIA_STAND_YOUTUBE"] = "1"
        config["browser"] = {"cdp_url": f"ws://127.0.0.1:{stand.PORT}/stand-cdp"}
    config["display"] = {"language": "ru"}
    config["fallback_providers"] = []
    config["auxiliary"] = {"title_generation": {"enabled": False}}
    path.write_text(json.dumps(config))
    (home / "SOUL.md").write_text(identity.profile_text("Сохранённая настройка."))
    assert "Сохранённая настройка." in (home / "SOUL.md").read_text()


def telegram(gateway, label, request, *, kind="message", file=None, expected=None, document=False, timeout=35,
             reply_to=None, allow_document=False):
    since = stand.call(stand.PORT, "/ctl/state")["seq"]
    payload = {"text": request} if kind == "message" else {"path": str(file), "caption": request}
    if reply_to is not None:
        payload["reply_to"] = reply_to
    start = time.monotonic()
    stand.call(stand.PORT, f"/ctl/{kind}", payload)
    deadline = start + timeout
    while time.monotonic() < deadline:
        events = stand.call(stand.PORT, f"/ctl/events?since={since}")
        for event in events:
            if event["dir"] != "out":
                continue
            if ((document or allow_document) and event["method"] == "sendDocument") or (
                    not document and (text := event.get("text")) and
                    (expected(text) if callable(expected) else expected in text)):
                elapsed = time.monotonic() - start
                print(f"{label} elapsed={elapsed:.2f} "
                      f"models={[(e['model'], e['stream']) for e in events if e['dir'] == 'model']} "
                      f"source_calls={[e['method'] for e in events if e['dir'] == 'browser']}")
                return event, events
        if gateway.poll() is not None:
            pytest.fail("Gateway stopped")
        time.sleep(.05)
    pytest.fail(f"{label}: expected Telegram delivery not observed")


def synthetic_image(path):
    image = Image.new("RGB", (400, 200), "#284461")
    draw = ImageDraw.Draw(image)
    draw.rectangle((50, 55, 350, 145), fill="#eeeeee")
    draw.text((107, 78), "СТАРАЯ", fill="#171717", font=ImageFont.truetype(FONT, 39))
    image.save(path)


def assert_document(home, event, source):
    saved = list((home / "plugin-data/aegia/media").glob("*.png"))
    assert len(saved) == 1
    delivered = Path(event["file"])
    assert delivered.suffix == ".png"
    assert delivered.read_bytes() == saved[0].read_bytes()
    with Image.open(delivered) as rendered, Image.open(source) as original:
        assert rendered.format == "PNG" and rendered.size == original.size
        bounds = ImageChops.difference(rendered.convert("RGB"), original.convert("RGB")).getbbox()
        assert bounds is not None
        return bounds


def test_pilot_routes_on_native_telegram(tmp_path):
    source = tmp_path / "input.png"
    synthetic_image(source)

    def exercise(home, gateway):
        telegram(gateway, "new-session", "Как тебя зовут?", expected="Эгида")
        question = "Сколько просмотров у последнего видео на канале учебный_канал?"
        _, events = telegram(gateway, "unknown-alias", question, expected="Какой именно канал?")
        assert not any(e["dir"] in {"model", "browser"} for e in events)
        telegram(gateway, "confirmed-alias", "https://www.youtube.com/@standChannel",
                 expected="Привязку сохранила")
        for label, request in (("remembered-alias", question),
                               ("known-alias", "Посмотри, сколько там просмотров в последнем видео учебный_канал")):
            reply, events = telegram(gateway, label, request, expected="482")
            assert "Стендовое видео" in reply["text"] and "/shorts/abcdefghijk" in reply["text"]
            assert "публичная лента" in reply["text"]
            assert not any(e["dir"] in {"model", "browser"} for e in events)
        question_event = next(e for e in events if e["dir"] == "in")
        reply, events = telegram(gateway, "chrome-follow-up",
                                 "Там браузер chrome на ноутбуке открыт с нужным каналом ютуба, посмотри там. "
                                 "И ты не Гермес, ты Эгида.", expected="654")
        assert "YouTube Studio" in reply["text"] and not any(e["dir"] == "model" for e in events)
        assert [e["target"] for e in events if e["method"] == "Target.attachToTarget"] == ["desired"]
        reply, events = telegram(gateway, "unrelated-word-views",
                                 "Объясни, от чего зависит число просмотров у видео.",
                                 expected="Проверка стенда завершена")
        assert [e["model"] for e in events if e["dir"] == "model"] == ["stand-model"]
        reply, events = telegram(gateway, "explicit-reply-after-unrelated-turn",
                                 "Глянь этот счётчик во вкладке Chrome.", reply_to=question_event["message_id"],
                                 expected="654")
        assert "YouTube Studio" in reply["text"] and not any(e["dir"] == "model" for e in events)
        _, events = telegram(gateway, "explicit-browser-action", "Открой Chrome и закрой эту вкладку.",
                             expected="Проверка стенда завершена")
        assert [e["model"] for e in events if e["dir"] == "model"] == ["stand-model"]
        _, events = telegram(gateway, "known-channel-unspecified-video",
                             "Сколько просмотров у видео на канале учебный_канал?", expected="Какое видео")
        assert not any(e["dir"] in {"browser", "model"} for e in events)
        telegram(gateway, "edit-opt-in", "Замени надпись на «НОВАЯ»", kind="document",
                 file=source, expected="явная команда")
        _, events = telegram(gateway, "view", "Что видно на картинке? Посмотри локально.",
                             kind="photo", file=source, expected="видна надпись")
        assert [e["model"] for e in events if e["dir"] == "model"] == ["stand-vision"]
        result, events = telegram(gateway, "image-edit", "Локально замени надпись на «НОВАЯ».",
                                   kind="document", file=source, document=True)
        assert [e["model"] for e in events if e["dir"] == "model"] == ["stand-vision"]
        bounds = assert_document(home, result, source)
        assert all((REGION[0] <= bounds[0], REGION[1] <= bounds[1],
                    bounds[2] <= REGION[2], bounds[3] <= REGION[3]))
        with Image.open(result["file"]) as edited:
            # Expected pixels use an independently rendered literal, including the Cyrillic glyphs.
            expected = Image.new("RGBA", (226, 54), "#eeeeee")
            draw = ImageDraw.Draw(expected)
            font = ImageFont.truetype(FONT, 52)
            left, top, right, bottom = draw.textbbox((0, 0), "НОВАЯ", font=font)
            draw.text(((226 - right + left) // 2 - left, (54 - bottom + top) // 2 - top),
                      "НОВАЯ", font=font, fill="#171717")
            assert ImageChops.difference(edited.crop(REGION).convert("RGB"), expected.convert("RGB")).getbbox() is None
        _, events = telegram(gateway, "local-denied", "Посмотри изображение, но не обрабатывай локально.",
                             kind="photo", file=source, expected="Локальную обработку не запускаю")
        assert not any(e["dir"] == "model" for e in events)
        telegram(gateway, "desktop-unavailable", "Что сейчас делает fixture?",
                 expected="Не удалось получить состояние указанного окна")

    result = stand.run(tmp_path / "stand", messages=[], configure=prepare, exercise=exercise)
    assert result["reaped"] and result["temporary_home_removed"]


def test_pilot_alias_persists_per_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(pilot_bindings, "home", lambda: tmp_path)
    pilot_bindings.ask("alice", "Project_A")
    assert not pilot_bindings.confirm_pending("bob", "https://www.youtube.com/@standOther")
    assert pilot_bindings.confirm_pending("alice", "https://www.youtube.com/@standChannel")
    pilot_bindings.remember("bob", "project_a", "https://www.youtube.com/@standOther")
    assert pilot_bindings.resolve("alice", "PROJECT_A").endswith("@standChannel")
    assert pilot_bindings.resolve("bob", "project_a").endswith("@standOther")
    assert (tmp_path / "plugin-data/aegia/bindings.sqlite3").stat().st_mode & 0o777 == 0o600


def configure_ocr(home, env):
    prepare(home, env, browser=False)
    path = home / "config.yaml"
    data = json.loads(path.read_text())
    settings = data["plugins"]["entries"]["aegia"]["settings"]["pilot"]
    models = Path(os.environ["AEGIA_TEST_OCR_MODELS"])
    settings.update(auto_local_image=True, image_ocr={k: str(models / f"{k}.onnx") for k in ("det", "rec")})
    path.write_text(json.dumps(data))
    return settings["image_ocr"]


def verify_ocr_result(home, result, source, request, models, independent_box, gateway_log):
    actual = assert_document(home, result, source)
    assert independent_box[0] <= actual[0] and independent_box[1] <= actual[1]
    assert actual[2] <= independent_box[2] and actual[3] <= independent_box[3]
    original = Image.open(source).convert("RGBA")
    phrase = next(pilot_media.QUOTED.finditer(request))[1]
    box = pilot_ocr.find_region(original, phrase, models, 8)
    literal = pilot_media.REPLACEMENT.search(request)[1]
    x, y, right, bottom = box
    width, height = right - x, bottom - y
    from collections import Counter
    from statistics import median_low

    patch = original.crop(box)
    frame = [patch.getpixel((col, row)) for row in range(height) for col in range(width)
             if row in (0, height-1) or col in (0, width-1)]
    fill = tuple(median_low(c) for c in zip(*frame))
    ink = Counter(pixel for pixel in patch.get_flattened_data()
                  if max(abs(a - b) for a, b in zip(pixel[:3], fill[:3])) >= 60).most_common(1)[0][0]
    expected = Image.new("RGBA", (width, height), fill)
    draw = ImageDraw.Draw(expected)
    for size in range(min(height - 2, 156), 8, -1):
        font = ImageFont.truetype(FONT, size)
        left, top, right, bottom = draw.textbbox((0, 0), literal, font=font)
        if right - left <= width - 4 and bottom - top <= height - 4:
            break
    draw.text(((width - (right - left)) // 2 - left, (height - (bottom - top)) // 2 - top),
              literal, fill=ink, font=font)
    with Image.open(result["file"]) as edited:
        assert edited.crop(box).tobytes() == expected.tobytes()
        expected_image = original.copy()
        expected_image.paste(edited.crop(box), box[:2])
        assert edited.tobytes() == expected_image.tobytes()
    for line in gateway_log.read_text(errors="replace").splitlines():
        if "Pilot handler=image_edit" in line:
            print(line.split("Pilot handler=", 1)[1])


@pytest.mark.skipif(not (os.environ.get("AEGIA_PRIVATE_IMAGE_REPLAY") and os.environ.get("AEGIA_TEST_OCR_MODELS")),
                    reason="Opt-in private replay and provisioned local OCR models")
def test_pilot_private_ocr_image_replay(tmp_path):
    input_dir = Path(os.environ["AEGIA_PRIVATE_IMAGE_REPLAY"])
    statement = json.loads((input_dir / "request.json").read_text())
    source = input_dir / "original.jpg"
    quotes = list(pilot_media.QUOTED.finditer(statement["request"]))
    request = f"Переделай фразу на картинке «{quotes[0][1]}» на «{quotes[1][1]}»"

    def exercise(home, gateway):
        result, events = telegram(gateway, "private-local-ocr-image-edit", request,
                                   kind="photo", file=source, document=True)
        assert not any(e["dir"] == "model" for e in events)
        x, y, r, b = statement["box"]
        models = {k: str(Path(os.environ["AEGIA_TEST_OCR_MODELS"]) / f"{k}.onnx") for k in ("det", "rec")}
        verify_ocr_result(home, result, source, request, models, (x - 5, y - 5, r + 5, b + 5), tmp_path / "stand/gateway.log")
        print("Private original: exact replacement, unchanged other inscription and pixels, and matching PNG bytes.")

    stand.run(tmp_path / "stand", messages=[], configure=configure_ocr, exercise=exercise)


@pytest.mark.skipif(not os.environ.get("AEGIA_TEST_OCR_MODELS"), reason="Provisioned local OCR models")
def test_pilot_ocr_edit_other_location(tmp_path):
    source = tmp_path / "unrelated-input.png"
    image = Image.new("RGB", (580, 280), "#eeeeee")
    draw = ImageDraw.Draw(image)
    draw.text((40, 42), "НЕ ТРОГАТЬ", fill="#171717", font=ImageFont.truetype(FONT, 30))
    draw.text((275, 194), "СЕГОДНЯ СНЕГ", fill="#171717", font=ImageFont.truetype(FONT, 32))
    image.save(source)
    request = "Поменяй надпись «СЕГОДНЯ СНЕГ» на «ЗАВТРА ДОЖДЬ»."

    def exercise(home, gateway):
        _, events = telegram(gateway, "image-without-request", "", kind="photo", file=source,
                             expected="Что сделать с изображением?")
        assert not any(e["dir"] == "model" for e in events)
        photo = next(e for e in events if e["dir"] == "in")
        result, events = telegram(gateway, "local-ocr-replied-image", request,
                                  reply_to=photo["message_id"], document=True)
        assert not any(e["dir"] == "model" for e in events)
        models = {k: str(Path(os.environ["AEGIA_TEST_OCR_MODELS"]) / f"{k}.onnx") for k in ("det", "rec")}
        verify_ocr_result(home, result, source, request, models, (260, 182, 567, 246), tmp_path / "stand/gateway.log")
        answer, events = telegram(gateway, "local-ocr-view", "Прочитай, что написано на изображении.",
                                  reply_to=photo["message_id"], expected="На изображении читается")
        assert "СЕГОДНЯ" in answer["text"] and "СНЕГ" in answer["text"]
        assert not any(e["dir"] == "model" for e in events)
        _, events = telegram(gateway, "local-ocr-denied", "Посмотри фото, но не надо анализировать локально.",
                             reply_to=photo["message_id"], expected="Локальную обработку не запускаю")
        assert not any(e["dir"] == "model" for e in events)

    stand.run(tmp_path / "stand", messages=[], configure=configure_ocr, exercise=exercise)


@pytest.mark.skipif(not os.environ.get("AEGIA_TEST_CUA_DRIVER"), reason="Opt-in driver and isolated display")
def test_pilot_desktop_isolated_display(tmp_path):
    import shutil
    import subprocess

    def configure(home, env):
        prepare(home, env, browser=False)
        path = home / "config.yaml"
        data = json.loads(path.read_text())
        settings = data["plugins"]["entries"]["aegia"]["settings"]["pilot"]
        settings.update(windows={"фикстур десктоп": "Isolated fixture North", "фикстур": "Xmessage"},
                        window_projects={"севером": "North", "югом": "South"})
        path.write_text(json.dumps(data))
        for key in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"):
            if key in os.environ:
                env[key] = os.environ[key]
        env["HERMES_CUA_DRIVER_CMD"] = os.environ["AEGIA_TEST_CUA_DRIVER"]

    def exercise(home, gateway):
        status, events = telegram(gateway, "desktop-status", "Что сейчас делает фикстур десктоп?",
                                  expected="окн")
        assert "действие определить не удалось" in status["text"] or "Working" in status["text"]
        assert not any(e["dir"] in {"model", "browser"} for e in events)
        result, events = telegram(gateway, "desktop-screenshot",
                                  "А пришли скрин, что делает фикстур с севером", document=True)
        assert not any(e["dir"] in {"model", "browser"} for e in events)
        saved = list((home / "plugin-data/aegia/media").glob("*.png"))
        assert len(saved) == 1 and Path(result["file"]).read_bytes() == saved[0].read_bytes()
        telegram(gateway, "closed-project", "Скинь снимок окна фикстур с югом",
                 expected="Окно указанного проекта сейчас не найдено")
        with Image.open(result["file"]) as image:
            assert image.format == "PNG" and image.size == (280, 100)
            assert (0, 255, 0) not in set(image.convert("RGB").get_flattened_data())

    xmessage = shutil.which("xmessage")
    assert xmessage and os.environ.get("DISPLAY")
    windows = []
    try:
        for title, color, geometry in (("Unrelated fixture", "#00ff00", "320x210+5+5"),
                                       ("Isolated fixture North", "#ff0000", "280x100+10+10")):
            windows.append(subprocess.Popen(
                [xmessage, "-title", title, "-geometry", geometry, "-background", color, "Working"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            time.sleep(.3)
        stand.run(tmp_path / "stand", messages=[], configure=configure, exercise=exercise)
    finally:
        for process in reversed(windows):
            stand.stop(process)


@pytest.mark.skipif(not os.environ.get("AEGIA_PRIVATE_IMAGE_REPLAY"), reason="Opt-in private replay of the prior image")
def test_pilot_private_png_with_confirmed_region(tmp_path):
    input_dir = Path(os.environ["AEGIA_PRIVATE_IMAGE_REPLAY"])
    statement = json.loads((input_dir / "request.json").read_text())
    source = input_dir / "original.jpg"
    box = tuple(statement["box"])

    def exercise(home, gateway):
        coordinates = " ".join(map(str, box))
        request = statement["request"] + " Используй область " + coordinates + "."
        result, events = telegram(gateway, "private-image-confirmed-region", request,
                                   kind="document", file=source, document=True)
        assert not any(e["dir"] == "model" for e in events)
        actual = assert_document(home, result, source)
        assert box[0] <= actual[0] and box[1] <= actual[1]
        assert actual[2] <= box[2] and actual[3] <= box[3]

    stand.run(tmp_path / "stand", messages=[], configure=prepare, exercise=exercise)


@pytest.mark.skipif(not os.environ.get("AEGIA_PRIVATE_PILOT_REPLAY"),
                    reason="Private binding, phrases and live desktop; fake Telegram transport")
def test_pilot_private_public_and_visible_sources(tmp_path):
    spec = json.loads(Path(os.environ["AEGIA_PRIVATE_PILOT_REPLAY"]).read_text())
    status_limit = "текущее действие определить не удалось"
    browser_limit = "В рабочем браузере не удалось прочитать счётчик"

    def configure(home, env):
        prepare(home, env, browser=False)
        path = home / "config.yaml"
        data = json.loads(path.read_text())
        data["plugins"]["entries"]["aegia"]["settings"]["pilot"].update(
            browser_read=True, windows=spec["windows"], window_projects=spec["projects"])
        path.write_text(json.dumps(data))
        env.update(spec["desktop_env"])

    def exercise(home, gateway):
        telegram(gateway, "private-confirmed-binding", spec["save"], expected="Привязку сохранила")
        for request in spec["public"]:
            answer, events = telegram(gateway, "live-public-lookup", request, expected="публичная лента")
            assert re.search(r"[0-9]+ просмотров", answer["text"])
            assert not any(e["dir"] in {"model", "browser"} for e in events)
            print(answer["text"])
        answer, events = telegram(gateway, "live-browser-read", spec["browser"], expected=lambda text:
                                  browser_limit in text or "вкладка YouTube" in text)
        assert not any(e["dir"] == "model" for e in events)
        print("Live browser:", "exact metric" if browser_limit not in answer["text"] else "no accessible metric")
        for status, screenshot in ((spec["status"], spec["screenshot"]),
                                   (spec["status_paraphrase"], spec["screenshot_paraphrase"])):
            answer, events = telegram(gateway, "live-desktop-status", status, expected=lambda text:
                                      status_limit in text or "В указанном окне видно" in text)
            assert not any(e["dir"] == "model" for e in events)
            print("Live desktop:", "window only" if status_limit in answer["text"] else "activity")
            answer, events = telegram(gateway, "live-project-window", screenshot, expected=lambda text:
                                      "Окно указанного проекта сейчас не найдено" in text, allow_document=True)
            assert not any(e["dir"] == "model" for e in events)
            print("Live project:", "PNG" if answer["method"] == "sendDocument" else "project unavailable")
            if answer["method"] == "sendDocument":
                with Image.open(answer["file"]) as image:
                    assert image.format == "PNG"

    stand.run(tmp_path / "stand", messages=[], configure=configure, exercise=exercise)
    for line in (tmp_path / "stand/gateway.log").read_text(errors="replace").splitlines():
        if "Pilot handler=" in line or "Pilot source=" in line:
            print(line.split("Pilot ", 1)[1])


@pytest.mark.skipif(not all(os.environ.get(key) for key in
                            ("AEGIA_PRIVATE_IMAGE_REPLAY", "AEGIA_TEST_OCR_MODELS", "AEGIA_TEST_LOCAL_VISION")),
                    reason="Private image and real loopback Ollama")
def test_pilot_private_visual_read(tmp_path):
    source = Path(os.environ["AEGIA_PRIVATE_IMAGE_REPLAY"]) / "original.jpg"

    def configure(home, env):
        configure_ocr(home, env)
        path = home / "config.yaml"
        data = json.loads(path.read_text())
        data["plugins"]["entries"]["aegia"]["settings"]["pilot"].update(
            attachment_vision={"base_url": "http://127.0.0.1:11434/v1", "model": "qwen3-vl:8b"},
            image_ollama_native=True)
        path.write_text(json.dumps(data))

    def exercise(home, gateway):
        answer, events = telegram(gateway, "private-local-visual-read",
                                  "Посмотри на картинку и коротко опиши, что на ней происходит.",
                                  kind="photo", file=source, expected=lambda reply: bool(reply))
        assert not any(e["dir"] == "model" for e in events)
        text = answer["text"]
        assert "Не удалось проанализировать" not in text
        print("Real local vision:", "OCR fallback" if "OCR прочитал" in text else "visual response")

    stand.run(tmp_path / "stand", messages=[], configure=configure, exercise=exercise)
    for line in (tmp_path / "stand/gateway.log").read_text(errors="replace").splitlines():
        if "Pilot handler=image_view" in line:
            print(line.split("Pilot handler=", 1)[1])
