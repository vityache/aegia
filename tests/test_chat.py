"""The chat in the browser: who may open it, what a card allows, and what reaches Aegia."""

import asyncio
import functools
import io
import json
import socket
import threading
import time

from aiohttp import CookieJar, FormData
from aiohttp.test_utils import TestClient, TestServer
import pytest

from aegia_plugin.chat import journal, server
from aegia_plugin.core import channels

OWNER = "4243"


def live(test):
    return functools.wraps(test)(lambda **fixtures: asyncio.run(test(**fixtures)))


@pytest.fixture
def chat(monkeypatch):
    from gateway.config import PlatformConfig
    from gateway.platform_registry import PlatformEntry, platform_registry
    from aegia_plugin.chat.adapter import ChatAdapter

    if not platform_registry.is_registered(channels.CHAT):
        platform_registry.register(PlatformEntry(name=channels.CHAT, label="Aegia", adapter_factory=ChatAdapter, check_fn=lambda: True))
    monkeypatch.setattr("aegia_plugin.chat.adapter.desktop.notice", lambda *_: None)
    return ChatAdapter(PlatformConfig(enabled=True, extra={"port": 1, "owner": OWNER}))


class Page:
    """The browser's part: the server believes it stands at its real address."""

    def __init__(self, chat):
        self.chat, self.client = chat, TestClient(TestServer(server.build_app(chat)), cookie_jar=CookieJar(unsafe=True))
        self.host = {"Host": f"{server.HOST}:{chat.port}"}
        self.origin = {**self.host, "Origin": f"http://{server.HOST}:{chat.port}"}

    async def __aenter__(self):
        await self.client.start_server()
        return self

    async def __aexit__(self, *_):
        await self.client.close()

    async def ticket(self, key):
        return await self.client.post("/ticket", headers={"Authorization": "Bearer " + key})

    async def enter(self):
        url = (await (await self.ticket(server.secret())).json())["url"]
        answer = await self.client.get("/?" + url.split("?")[1], headers=self.host, allow_redirects=False)
        assert answer.status == 303
        self.host["Cookie"] = self.origin["Cookie"] = f"{server.COOKIE}={answer.cookies[server.COOKIE].value}"
        return url


@live
async def test_only_the_owner_of_this_computer_gets_in(chat):
    async with Page(chat) as page:
        assert (await page.ticket("guess")).status == 403
        assert (await page.client.get("/", headers=page.host)).status == 403
        url = await page.enter()
        assert (await page.client.get("/", headers=page.host)).status == 200
        # The link works once and never carries the key.
        assert server.secret() not in url
        assert (await page.client.get("/?" + url.split("?")[1], headers=page.host)).status == 403
        # Another site under its own name, and a request sent by another site.
        assert (await page.client.get("/start", headers={**page.host, "Host": "evil.example:1"})).status == 403
        assert (await page.client.post("/press", json={"id": 1, "picked": ["once"]}, headers=page.host)).status == 403
        assert (await page.client.post("/message", data={"text": "x"}, headers={**page.origin, "Origin": "http://evil.example"})).status == 403
        policy = (await page.client.get("/", headers=page.host)).headers["Content-Security-Policy"]
        assert "default-src 'none'" in policy and "script-src 'self'" in policy
    assert (server.home() / ".secrets/chat.key").stat().st_mode & 0o777 == 0o600


@live
async def test_message_reaches_aegia_as_the_owners_own(chat):
    from PIL import Image
    from aegia_plugin.core import pilot_agent_tools as tools

    seen = []

    async def handle(event):
        seen.append(event)

    chat.handle_message = handle
    picture = io.BytesIO()
    Image.new("RGB", (8, 8)).save(picture, "PNG")
    async with Page(chat) as page:
        await page.enter()
        for text in ("Привет", "Buenos días", "こんにちは"):
            assert (await page.client.post("/message", data=FormData({"text": text}), headers=page.origin)).status == 200
        form = FormData({"text": "¿Qué es?"})
        form.add_field("file", picture.getvalue(), filename="gato.png")
        assert (await page.client.post("/message", data=form, headers=page.origin)).status == 200
        shown = (await (await page.client.get("/start", headers=page.host)).json())["messages"]
        assert (await page.client.get(f"/file/{shown[-1]['id']}", headers=page.host)).content_type == "image/png"
        # A file is what it says, or it is refused in words.
        form = FormData({"text": ""})
        form.add_field("file", b"<html>", filename="gato.png")
        assert (await (await page.client.post("/message", data=form, headers=page.origin)).json())["trouble"]
    assert [event.text for event in seen] == ["Привет", "Buenos días", "こんにちは", "¿Qué es?"]
    settings = {"agent_tools": True, "owners": [int(OWNER)]}
    assert all(tools.permitted(event.source.to_dict(), settings) for event in seen)
    event = seen[-1]
    assert event.media_types == ["image/png"] and event.message_type.value == "photo"
    assert await tools.owned_attachment(event.raw_message, OWNER, OWNER).download_as_bytearray() == picture.getvalue()
    assert [row["text"] for row in shown] == [event.text for event in seen]


@live
async def test_a_quoted_picture_of_aegia_is_hers_and_a_strangers_is_not(chat, tmp_path):
    from PIL import Image
    from aegia_plugin.core import pilot_agent_tools as tools

    Image.new("RGB", (8, 8)).save(tmp_path / "one.png")
    sent = await chat.send_image_file(OWNER, str(tmp_path / "one.png"), caption="Готово")
    (tmp_path / "one.png").unlink()  # the sender cleans up after delivery
    event = await chat._event(5, "сделай светлее", [], [], [], False, int(sent.message_id))
    assert event.reply_to_is_own_message and event.reply_to_text == "Готово"
    reply = event.raw_message.reply_to_message
    assert tools.owned_attachment(reply, OWNER, OWNER, chat.own_id)
    assert tools.owned_attachment(reply, OWNER, OWNER, "someone") is None
    assert not (await chat.send("777", "x")).success


def approval(session, **more):
    """One command waiting for the owner, as the gateway leaves it."""
    from approval import gate
    from approval.gateway_wait import _ApprovalEntry

    entry = _ApprovalEntry({"command": "rm x", "request_id": "r1", **more})
    gate._gateway_queues[session] = [entry]
    return entry


@live
async def test_a_card_answers_only_its_own_live_question(chat):
    from approval import clarify_gateway, gate

    entry = approval("s1")
    sent = await chat.send_exec_approval(OWNER, "rm x", "s1", request_id="r1")
    ident = int(sent.message_id)
    card = json.loads(chat.journal.get(ident)["card"])
    assert {"once", "deny"} <= {name for name, *_ in card["buttons"]}
    assert not await chat.press(ident, ["whatever"]) and not entry.event.is_set()
    assert await chat.press(ident, ["once"]) and entry.result == "once"
    # The second press of a settled card does nothing.
    fresh = approval("s1", request_id="r2")
    assert not await chat.press(ident, ["once"]) and not fresh.event.is_set()
    gate._gateway_queues.pop("s1", None)
    assert chat.journal.get(ident)["card"] is None

    clarify_gateway.register("c1", "s2", "Où ?", ["Paris", "Lyon"])
    ident = int((await chat.send_clarify(OWNER, "Où ?", ["Paris", "Lyon"], "c1", "s2")).message_id)
    answers = []
    waiter = threading.Thread(target=lambda: answers.append(clarify_gateway.wait_for_response("c1", 5)))
    waiter.start()
    assert not await chat.press(ident, ["0", "1"])
    assert await chat.press(ident, ["1"])
    await asyncio.to_thread(waiter.join)
    assert answers == ["Lyon"] and "Lyon" in chat.journal.get(ident)["text"]
    assert chat.journal.get(ident)["kind"] == "plain"  # shown letter for letter


@live
async def test_a_press_that_comes_before_the_notice_is_over_still_counts(chat, monkeypatch):
    from approval import clarify_gateway

    real = chat.journal.add
    monkeypatch.setattr("aegia_plugin.chat.adapter.desktop.notice", lambda *_: (["sleep", "3"], None))
    # The page sees the card before the one who wrote it hears that it is written.
    monkeypatch.setattr(chat.journal, "add", lambda *args, **more: (real(*args, **more), time.sleep(0.3))[0])
    clarify_gateway.register("c9", "s9", "¿Lo hago?", ["Sí", "No"])
    began = time.monotonic()
    sending = asyncio.create_task(chat.send_clarify(OWNER, "¿Lo hago?", ["Sí", "No"], "c9", "s9"))
    while not (seen := [row for row in chat.journal.last() if row.get("card")]):
        await asyncio.sleep(0.01)
    assert await chat.press(seen[0]["id"], ["0"]) and time.monotonic() - began < 2
    await sending
    assert clarify_gateway.wait_for_response("c9", 1) == "Sí"


@live
async def test_the_owner_sees_no_inner_names_and_no_english_marks(chat):
    from tools.clarify_tool import mark_recommended

    sent = await chat.send_clarify(OWNER, "В какой стране?", mark_recommended(["Россия", "Казахстан"]), "c3", "s3")
    assert "Recommended" not in chat.journal.get(int(sent.message_id))["card"]
    steps = '⚙️ aegia_install: "legal contracts"\n🔍 Ищу в интернете\n⚙️ aegia_role... (×2)\n⚙️ aegia_window_status(app)'
    sent = await chat.send(OWNER, steps)
    shown = chat.journal.get(int(sent.message_id))["text"]
    assert "aegia_" not in shown and "legal" not in shown and "Ищу в интернете" in shown and shown.count("\n") == 3
    await chat.edit_message(OWNER, sent.message_id, steps)
    assert chat.journal.get(int(sent.message_id))["text"] == shown
    said = "Файл называется aegia_role: он лежит в папке"  # her own words stay as they are
    assert chat.journal.get(int((await chat.send(OWNER, said)).message_id))["text"] == said


@live
async def test_cards_of_the_previous_run_are_closed_on_start(chat):
    ident = int((await chat.send_exec_approval(OWNER, "rm x", "s3", request_id="r9")).message_id)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        chat.port, chat.cards = probe.getsockname()[1], {}
    assert await chat.connect()
    try:
        assert chat.journal.get(ident)["card"] is None
        assert not await chat.press(ident, ["once"])
    finally:
        await chat.disconnect()


@live
async def test_page_hears_edits_deletions_and_other_processes(chat):
    async with Page(chat) as page:
        await page.enter()
        sent = await chat.send(OWNER, "uno")
        feed = await page.client.get("/feed?after=0", headers=page.host)

        async def news():
            while True:
                line = (await asyncio.wait_for(feed.content.readline(), 6)).decode()
                if line.startswith("data:"):
                    return json.loads(line[5:])

        assert [row["text"] for row in (await news())["messages"]] == ["uno"]
        await chat.edit_message(OWNER, sent.message_id, "dos")
        assert (await news())["messages"][0]["text"] == "dos"
        await chat.send_typing(OWNER)
        assert (await news())["typing"] is True
        journal.Journal().add("из расписания")  # a scheduled job of another process
        assert (await news())["messages"][0]["text"] == "из расписания"
        await chat.delete_message(OWNER, sent.message_id)
        assert (await news())["messages"][0]["gone"] == 1
        feed.close()


@live
async def test_a_page_among_files_is_only_saved_never_opened(chat, tmp_path):
    (tmp_path / "report.html").write_text("<script>alert(1)</script>")
    sent = await chat.send_document(OWNER, str(tmp_path / "report.html"))
    async with Page(chat) as page:
        await page.enter()
        answer = await page.client.get(f"/file/{sent.message_id}", headers=page.host)
    assert answer.content_type == "application/octet-stream"
    assert answer.headers["Content-Disposition"].startswith("attachment")
    assert answer.headers["X-Content-Type-Options"] == "nosniff"


def test_everything_aegia_adds_is_there_in_both_channels():
    from hermes_cli.config import load_config, save_config

    from aegia_plugin.core import about, executors, identity

    config = load_config()
    config["platform_toolsets"] = {channels.CHAT: ["file"]}
    save_config(config)
    assert channels.toolsets() == ["file"]
    for name in channels.OWN:
        assert about.session_note({"platform": name})
        assert identity.session_identity({"platform": name, "model": "a/b", "provider": "openrouter"})
        assert executors.owner({"platform": name, "chat_type": "dm", "user_id": OWNER, "chat_id": OWNER}, {"owners": [int(OWNER)]}) == OWNER
    assert not about.session_note({"platform": "discord"})
