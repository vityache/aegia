"""Paid pictures: one priced route, one shared limit, nothing sent without the owner."""

import base64
from contextlib import closing
import copy
from decimal import Decimal
from io import BytesIO
import json
import sqlite3

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image
import pytest

from aegia_plugin.core import (budget_adapter, capabilities, picture_route, pictures, spend,
                               task_budget)
from test_adapter_receipts import policy
from test_openrouter_route import served
from test_stand import stand

ENTRY = {"tag": picture_route.TAG, "model_id": picture_route.MODEL, "provider_name": "Google", "status": 0,
         "context_length": 131072, "supported_parameters": ["max_tokens"],
         "pricing": {"prompt": "0.0000015", "completion": "0.0000075", "image_output": "0.00003",
                     "web_search": "0.014", "discount": 0}}
ASK = {"model": picture_route.MODEL, "messages": [{"role": "user", "content": "Плакат"}]}


def chosen(**changes):
    entry = {**copy.deepcopy(ENTRY), **changes}
    return picture_route.select([entry], [{"id": picture_route.MODEL}],
                                [{"model_id": picture_route.MODEL, "tag": picture_route.TAG}])


def test_route_opens_only_on_audited_terms():
    assert chosen() == picture_route.Route(picture_route.TAG, "Google")
    dearer = {**ENTRY["pricing"], "image_output": "0.00004"}
    unknown = {**ENTRY["pricing"], "surprise": "0.001"}
    missing = {key: value for key, value in ENTRY["pricing"].items() if key != "image_output"}
    for change in ({"pricing": dearer}, {"pricing": unknown}, {"pricing": missing}, {"status": -2},
                   {"context_length": 262144}, {"supported_parameters": []}):
        assert chosen(**change) is None
    assert picture_route.select([ENTRY], [{"id": picture_route.MODEL}], []) is None
    assert picture_route.select([ENTRY], [], [{"model_id": picture_route.MODEL, "tag": picture_route.TAG}]) is None


def test_outbound_request_is_rebuilt_and_bounded():
    route = chosen()
    outbound, upper = route.prepare({**ASK, "max_tokens": 60000, "image_config": {"aspect_ratio": "9:16", "image_size": "4K"},
                                     "provider": {"only": ["elsewhere"]}, "models": ["dear/model"]})
    assert outbound["max_tokens"] == picture_route.OUTPUT and outbound["image_config"] == {"aspect_ratio": "9:16"}
    assert outbound["provider"]["only"] == [picture_route.TAG] and outbound["provider"]["zdr"] is True
    assert "models" not in outbound and all(plugin["enabled"] is False for plugin in outbound["plugins"])
    assert upper == picture_route.bound()
    link = [{"type": "text", "text": "x"}, {"type": "image_url", "image_url": {"url": "https://example.invalid/a.png"}}]
    for change in ({"stream": True}, {"n": 2}, {"tools": [{}]}, {"model": "vendor/text"}, {"plugins": [{}]},
                   {"messages": []}, {"messages": ASK["messages"] * 2}, {"messages": [{"role": "user", "content": link}]},
                   {"messages": [{"role": "user", "content": " "}]}):
        with pytest.raises(ValueError):
            route.prepare({**ASK, **change})


@pytest.mark.asyncio
async def test_pictures_share_the_ledger_and_close_apart_from_text():
    policy()
    asked = []

    async def upstream(request):
        asked.append(await request.json())
        return web.json_response({"provider": "Google", "choices": [], "usage": {"cost": 0.037, "is_byok": False}})

    provider, open_routes = web.Application(client_max_size=64 << 20), {"picture": chosen()}
    provider.router.add_post("/completions", upstream)
    async with TestServer(provider) as endpoint:
        app = budget_adapter.build_app(str(endpoint.make_url("/completions")), "synthetic", served(), main_model=lambda: "vendor/text",
                                       current_picture_route=lambda: open_routes["picture"])
        async with TestClient(TestServer(app)) as client:
            async def ask():
                async with client.post("/llm/v1/chat/completions", json=ASK,
                                       headers={"Authorization": "Bearer synthetic"}) as response:
                    return response.status, await response.json()
            assert (await ask())[0] == 200
            async with client.get("/health/paid") as response:
                assert response.status == 200 and (await response.json())["pictures"] is True
            open_routes["picture"] = None
            status, body = await ask()
            assert status == 400 and body["error"]["code"] == "catalog_unverified"
            async with client.get("/health/paid") as response:
                assert response.status == 200 and (await response.json())["pictures"] is False
    assert len(asked) == 1 and asked[0]["modalities"] == ["image", "text"]
    day, = task_budget.Ledger().periods()
    assert (day.charged, day.held, day.unknown) == (Decimal("0.037"), 0, 0)
    with closing(sqlite3.connect(spend.path())) as db:
        assert db.execute("SELECT model,task,charged FROM attempts").fetchall() == [
            (picture_route.MODEL, picture_route.ROLE, "0.037")]


def test_only_pixels_leave_and_only_own_drawings_go_silently(_isolated_home, tmp_path):
    exif = Image.Exif()
    exif[0x010E] = "SECRET-PLACE"
    raw = BytesIO()
    Image.new("RGB", (3000, 1000), "red").save(raw, format="JPEG", exif=exif)
    url, ratio = pictures.encode(Image.open(BytesIO(raw.getvalue())))
    data = base64.b64decode(url.split(",", 1)[1])
    assert b"SECRET-PLACE" in raw.getvalue() and b"SECRET-PLACE" not in data and not Image.open(BytesIO(data)).getexif()
    assert max(Image.open(BytesIO(data)).size) == pictures.MAX_SIDE and ratio == "21:9"

    drawn = _isolated_home / "cache/generated/images/one.jpg"
    drawn.parent.mkdir(parents=True)
    drawn.write_bytes(b"x")
    private = tmp_path / "passport.jpg"
    private.write_bytes(b"x")
    (drawn.parent / "link.jpg").symlink_to(private)
    assert pictures.guard("image_generate", {"prompt": "кот"}) is None
    assert pictures.guard("image_generate", {"image_url": str(drawn)}) is None
    # Looking sends the picture to the model just as redrawing does.
    for source in (str(drawn), "https://example.com/a.png"):
        assert pictures.guard("vision_analyze", {"image_url": source, "question": "?"}) is None
    for source in ("/etc/hostname", "~/Pictures/passport.jpg", "file:///srv/passport.jpg"):
        assert pictures.guard("vision_analyze", {"image_url": source, "question": "?"})["action"] == "block"
    for source in (str(private), "https://example.invalid/a.png", str(drawn.parent / "link.jpg"), "data:image/png;base64,x"):
        assert pictures.guard("image_generate", {"image_url": source})["action"] == "block"
        assert pictures.guard("image_generate", {"image_url": str(drawn), "reference_image_urls": [source]})


def press(since, label, gateway, timeout=30):
    """Wait for the card, check nothing left before it, then answer like the owner."""
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = stand.call(stand.PORT, f"/ctl/events?since={since}")
        for card in events:
            if card["dir"] == "out" and card.get("buttons"):
                assert not [e for e in events if e["dir"] == "picture"]
                stand.call(stand.PORT, "/ctl/press", {"message_id": card["message_id"], "label": label})
                return card
        assert gateway.poll() is None
        time.sleep(.05)
    pytest.fail("No owner card")


def configure(home, env):
    env["AEGIA_STAND_AGENT_TOOLS"] = "1"
    env["OPENROUTER_BASE_URL"], env["OPENROUTER_API_KEY"] = f"http://127.0.0.1:{stand.PORT}/llm/v1", "stand-only"
    path = home / "config.yaml"
    config = json.loads(path.read_text())
    config["platform_toolsets"]["telegram"] = [*capabilities.EVERYDAY, "aegia_pilot"]
    config["tools"]["tool_search"] = {"enabled": "off"}
    config["plugins"]["disabled"].remove("image_gen/openrouter")
    config["plugins"]["entries"] = {"aegia": {"settings": {"pilot": {
        "owners": [stand.OWNER], "agent_tools": True, "cloud_pictures": True, "delivery": True}}}}
    config["image_gen"] = {"provider": "openrouter", "model": picture_route.MODEL, "openrouter": {"surface": "chat"}}
    config["auxiliary"] = {"title_generation": {"enabled": False}}
    path.write_text(json.dumps(config))


def test_owner_button_decides_through_telegram(tmp_path):
    source = tmp_path / "photo.png"
    Image.new("RGB", (400, 200), "#884422").save(source)

    def turn(home, gateway, choice, kind, payload, label=None):
        since = stand.call(stand.PORT, "/ctl/state")["seq"]
        stand.call(stand.PORT, "/ctl/model-choices", [choice, {"text": "Стенд закончил ход."}])
        sent = stand.call(stand.PORT, f"/ctl/{kind}", payload)
        card = press(since, label, gateway) if label else None
        stand.wait_reply(stand.PORT, since, 60, gateway, "Стенд закончил ход")
        stand.wait_idle(home, 40, gateway)
        events = stand.call(stand.PORT, f"/ctl/events?since={since}")
        answers = [m["content"] for e in events if e["dir"] == "model_evidence" for m in e["messages"] if m["role"] == "tool"]
        return sent["message_id"], card, [e for e in events if e["dir"] == "picture"], \
            [e for e in events if e["dir"] == "out" and e.get("method") in ("sendPhoto", "sendDocument")], answers[-1]

    def exercise(home, gateway):
        redraw = lambda where: {"name": pictures.TOOL, "args": {"source": where, "instruction": "Сделай ФРАГМЕНТ_1 фон"}}  # noqa: E731
        photo, card, sent, files, answer = turn(home, gateway, redraw("attachment"), "photo", {
            "path": str(source), "caption": "Сделай фон «синий»"}, "2")
        assert "Google" in card["text"] and "синий" in card["text"]
        assert not sent and not files and '"refused"' in answer

        _, _, sent, files, answer = turn(home, gateway, redraw("reply"), "message", {
            "text": "Сделай фон «синий»", "reply_to": photo}, "1")
        assert len(sent) == 1 and len(sent[0]["sources"]) == 1 and "синий" in sent[0]["text"]
        assert len(files) == 1 and "0,037" in files[0]["caption"] and '"delivered"' in answer

        # The owner goes on from the picture the bot has just sent.
        _, _, sent, files, _ = turn(home, gateway, redraw("reply"), "message", {
            "text": "А теперь «зелёный»", "reply_to": files[0]["message_id"]}, "1")
        assert len(sent) == 1 and len(files) == 1

        _, _, sent, files, answer = turn(home, gateway, {"name": "image_generate", "args": {
            "prompt": "Плакат клея", "aspect_ratio": "portrait"}}, "message", {"text": "Нарисуй плакат"})
        assert len(sent) == 1 and not sent[0]["sources"] and sent[0]["ratio"] == "9:16"
        assert '"success": true' in answer

    stand.run(tmp_path / "run", messages=[], configure=configure, exercise=exercise)
