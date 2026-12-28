"""A voice message counts as the owner's own words: for the picture limits, the answer's language and a reply to a photo."""

import asyncio
from types import SimpleNamespace

import pytest
from aegia_plugin.core import meaning, pilot_agent_tools as tools
from gateway.platforms.event import MessageType
from gateway.run_inbound_transcription import transcript_note


def heard(text, *, forwarded=False, note=""):
    it = tools.AgentTools(dict, None, None, None)
    access = tools.Access(SimpleNamespace(text="", forwarded=forwarded, spoken=True))
    it.current = lambda: (access, None, None)
    return it.answer_in_kind(user_message=transcript_note(text, "/tmp/voice.ogg") + note), access


@pytest.mark.parametrize("text, foreign", [
    ("Убери людей, но не отправляй в облако.", False), ("Quita a la gente, pero no la subas a la nube.", True),
    ("明日の朝九時に知らせてください", True), ('Замени "OPEN" на "CLOSED".\nИ всё.', False)])
def test_spoken_words_become_the_request(text, foreign):
    answer, access = heard(text, note="\n\n[Локальное вложение]")
    assert access.words == text
    assert answer == ({"context": meaning.answer_in_kind(text)} if foreign else None)


def test_the_cloud_ban_is_read_from_the_voice(monkeypatch):
    asked = []
    monkeypatch.setattr(meaning, "_ask", lambda text: asked.append(text) or {meaning.CLOUD})
    _, access = heard("Solo en mi ordenador, por favor.")
    assert meaning.CLOUD in meaning.forbidden(access)
    assert asked == ["Solo en mi ordenador, por favor."]


def test_typed_text_that_looks_like_a_voice_note_stays_text():
    it = tools.AgentTools(dict, None, None, None)
    access = tools.Access(SimpleNamespace(text="привет", forwarded=False, spoken=False))
    it.current = lambda: (access, None, None)
    it.answer_in_kind(user_message=transcript_note("другое", "/tmp/voice.ogg"))
    assert access.words == "привет"


@pytest.mark.parametrize("voice", [True, False])
def test_a_reply_to_a_photo_keeps_the_voice_and_drops_the_picture(voice):
    owner, bot = SimpleNamespace(id=1, is_bot=False), SimpleNamespace(id=9, is_bot=True)
    chat = SimpleNamespace(id=1)
    photo = SimpleNamespace(photo=[SimpleNamespace(file_size=10)], document=None, from_user=owner, chat=chat, text=None,
                            caption=None, media_group_id=None, forward_origin=None, is_automatic_forward=False)
    raw = SimpleNamespace(photo=None, document=None, voice=object() if voice else None, reply_to_message=photo, from_user=owner,
                          chat=chat, media_group_id=None, forward_origin=None, is_automatic_forward=False)
    event = SimpleNamespace(raw_message=raw, text="", message_type=MessageType.VOICE if voice else MessageType.PHOTO,
                            media_urls=["/tmp/p.jpg", "/tmp/v.ogg"], media_types=["image/jpeg", "audio/ogg"],
                            media_text_inlined=[], media_filenames=[], reply_to_text=None, source=SimpleNamespace(platform="telegram"))
    gateway = SimpleNamespace(adapters={"telegram": SimpleNamespace(_bot=bot)})

    async def run():
        return tools.capture(event, gateway, ("1", "1", "5"), ("/tmp/p.jpg",))

    ingress, _ = asyncio.run(run())
    assert ingress.private and ingress.spoken is voice
    assert event.media_urls == (["/tmp/v.ogg"] if voice else []) and event.media_types == (["audio/ogg"] if voice else [])
    assert event.message_type == (MessageType.VOICE if voice else MessageType.TEXT)
