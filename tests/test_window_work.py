"""Reading one window and typing into it: nothing is touched without the owner's button."""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE = Path(__file__).parents[1] / "core"
CHAT = {"app_name": "Chatgpt", "title": "ChatGPT", "pid": 7, "window_id": 70}
OWNER = ("1", "1", "1")


@pytest.fixture
def work(plugin, monkeypatch):
    from aegia_plugin.core import window_work

    monkeypatch.setattr(window_work.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(window_work, "locked", lambda: False)
    monkeypatch.setattr(window_work, "written", lambda _window, _place: "")
    return window_work


class Chat:
    """A chat as programs like Codex build it: "send" is there only while something is written."""

    def __init__(self, work, monkeypatch, windows=(CHAT,)):
        from contextlib import contextmanager

        self.written, self.sent, self.done, self.cards = "", [], [], []
        self.document, self.windows, self.answer, self.takes = "Отчёт", list(windows), True, lambda text: text

        @contextmanager
        def desk():
            yield self

        monkeypatch.setattr(work, "desk", desk)
        monkeypatch.setattr(work.owner_button, "confirm", self.confirm)

    def confirm(self, _ingress, _session, _chat, question, *_buttons):
        self.cards.append(question)
        return self.answer() if callable(self.answer) else self.answer

    def list_windows(self):
        return self.windows

    def rows(self):
        place = {"x": 0, "y": 500, "w": 800, "h": 40}
        rows = [("document web", self.document, {}), ("push button", "Чат 1", {}), ("paragraph", "", {}),
                ("entry", "Работайте с ChatGPT", {"frame": place}), ("password text", "Пароль", {}),
                ("push button", "Диктовать", {"frame": {"x": 700, "y": 540, "w": 20, "h": 20}})]
        if self.written:
            rows += [("push button", "Отправить", {"frame": {"x": 740, "y": 540, "w": 20, "h": 20}}),
                     ("push button", "Прокрутить вниз", {"frame": {"x": 400, "y": 90, "w": 20, "h": 20}})]
        return [{"element_index": n, "element_token": f"s:{n}", "role": role, "label": label, "in_web_content": True, **more}
                for n, (role, label, more) in enumerate(rows)]

    def _call_capture_tool(self, _name, _args):
        tree = []
        for row in self.rows():
            tree.append(f'- [{row["element_index"]}] {row["role"]} "{row["label"]}" [actions=[press]]')
            if row["role"] == "paragraph":
                tree += ['  - static = "Отчёт "', '  - static = "готов"', '    - static = "готов"',
                         *(f'  - static = "\n{text}"' for text in self.sent)]
            if row["role"] == "entry" and self.written:
                tree.append(f'  - static = "{self.written}"')
        return {"structuredContent": {"elements": self.rows(), "tree_markdown": "\n".join(tree)}}

    def _action(self, name, args):
        self.done.append((name, args.get("delivery_mode", "background")))
        if name == "type_text":
            self.written += self.takes(args["text"])
        elif name == "hotkey":
            self.written += "\n"
        elif name == "press_key" or name == "click" and self.rows()[int(args["element_token"][2:])]["label"] == "Отправить":
            self.sent.append(self.written)
            self.written = ""
        return SimpleNamespace(ok=True, message="")


def act(work, **args):
    try:
        return work.act(args, SimpleNamespace(ingress=None), OWNER, "session", "chatgpt", None, ("yes", "no"))
    except work.Refused as exc:
        return exc.result


FIELD = "Работайте с ChatGPT"


def test_a_window_is_read_as_the_owner_sees_it(work, monkeypatch):
    chat = Chat(work, monkeypatch)
    seen = work.read("ChatGPT", None)
    assert seen["status"] == "read" and seen["document"] == "Отчёт" and seen["text"] == "Отчёт готов"
    assert {"name": FIELD, "text": ""} in seen["fields"] and "Диктовать" in seen["buttons"]
    assert not chat.done and not chat.cards
    assert work.read("Codex", None) == {"status": "not_found", "windows": [{"program": "Chatgpt", "title": "ChatGPT"}]}


def test_long_text_comes_from_its_end(work, monkeypatch):
    chat = Chat(work, monkeypatch)
    chat.sent = ["начало" + "а" * work.PAGE + "конец"]
    last, before = work.read("ChatGPT", None), work.read("ChatGPT", None, 2)
    assert last["text"].endswith("конец") and last["more_above"] and "начало" in before["text"] and not before["more_above"]


@pytest.mark.parametrize("text", ["Продолжай", "Mach weiter", "¡sigue!\nsegunda línea"])
def test_the_owner_sees_the_exact_words_and_only_then_they_are_sent(work, monkeypatch, text):
    chat = Chat(work, monkeypatch)
    chat.answer = lambda: not chat.done  # nothing has been touched while the card waits
    result = act(work, field=FIELD, text=text, send=True)
    assert result["status"] == "done" and chat.sent == [text] and len(chat.cards) == 1
    assert text in chat.cards[0] and "ChatGPT" in chat.cards[0] and "Отчёт" in chat.cards[0] and FIELD in chat.cards[0]
    assert ("press_key", "foreground") not in chat.done and chat.done[-1] == ("click", "background")


def test_without_a_send_button_enter_is_pressed(work, monkeypatch):
    chat = Chat(work, monkeypatch)
    monkeypatch.setattr(work, "appeared", lambda *_looks: None)
    assert act(work, field=FIELD, text="Продолжай", send=True)["status"] == "done"
    assert chat.sent == ["Продолжай"] and chat.done[-1] == ("press_key", "foreground")


@pytest.mark.parametrize("answer", [False, None])
def test_no_and_silence_leave_the_window_alone(work, monkeypatch, answer):
    chat = Chat(work, monkeypatch)
    chat.answer = answer
    assert act(work, field=FIELD, text="Продолжай", send=True)["status"] == "refused"
    assert not chat.done and not chat.sent


def test_another_page_opened_meanwhile_stops_the_step(work, monkeypatch):
    chat = Chat(work, monkeypatch)

    def answer():
        chat.document = "Другой чат"
        return True

    chat.answer = answer
    assert act(work, field=FIELD, text="Продолжай", send=True)["status"] == "unavailable" and not chat.done


def test_words_of_the_owner_in_the_field_are_kept(work, monkeypatch):
    chat = Chat(work, monkeypatch)
    chat.written = "черновик"
    assert act(work, field=FIELD, text="Продолжай", send=True)["text_there"] == "черновик"
    assert not chat.cards and not chat.done


def test_garbled_typing_is_never_sent(work, monkeypatch):
    chat = Chat(work, monkeypatch)
    chat.takes = lambda text: text[:-2]
    assert act(work, field=FIELD, text="Продолжай", send=True)["status"] == "failed" and not chat.sent


def test_passwords_terminals_locks_and_hidden_signs_are_refused_before_the_card(work, monkeypatch):
    chat = Chat(work, monkeypatch)
    assert act(work, field="Пароль", text="тайна")["status"] == "refused"
    assert act(work, field=FIELD, text="a\u202eb")["status"] == "clarify"
    assert act(work, button="Чат 1", send=True)["status"] == "clarify"
    assert act(work, button="Чего нет")["status"] == "clarify"
    monkeypatch.setattr(work, "locked", lambda: True)
    assert act(work, field=FIELD, text="Продолжай")["status"] == "unavailable"
    chat.windows = [{**CHAT, "app_name": "Gnome-terminal", "title": "chatgpt"}]
    assert act(work, button="Чат 1")["status"] == "refused"
    assert not chat.cards and not chat.done


def test_a_button_alone_is_pressed_even_under_a_locked_screen(work, monkeypatch):
    chat = Chat(work, monkeypatch)
    monkeypatch.setattr(work, "locked", lambda: True)
    assert act(work, button="чат 1")["status"] == "done"
    assert chat.done == [("click", "background")] and "Чат 1" in chat.cards[0].replace("чат", "Чат")


def test_the_driver_still_has_what_is_used(plugin):
    from tools.computer_use.cua_backend import CuaDriverBackend

    assert all(callable(getattr(CuaDriverBackend, name, None)) for name in ("start", "stop", "list_windows", "_call_capture_tool", "_action"))


def test_nobody_walks_the_desktop_with_libatspi():
    """It asks every program for its whole cache, and GNOME Shell has crashed on that, closing the owner's session."""
    for path in CORE.parent.glob("*/*.py"):
        if path.parent.name in {"tests", ".aegia-local"}:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [alias.name for alias in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else ()
            assert not {"Atspi", "pyatspi"} & set(names), path
