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


@pytest.fixture
def codex(work, monkeypatch, tmp_path):
    """Codex Desktop under a locked screen, with its own list of dialogs."""
    import sqlite3

    chat = Chat(work, monkeypatch)
    chat.document = "ChatGPT"
    chat.sent = ["Сверка склада готова, расхождений в ней ровно три", "Продолжать ли исправление, решаете вы сами"]
    monkeypatch.setattr(work, "locked", lambda: True)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "sqlite").mkdir()
    with sqlite3.connect(tmp_path / "sqlite/codex.db") as store:
        store.execute("CREATE TABLE local_thread_catalog (display_title, thread_id, missing_candidate)")
        store.executemany("INSERT INTO local_thread_catalog VALUES (?, ?, 0)", [
            ("Отчёт", "6b3a00bc-0de0-4a00-8b00-a0b0c0d0e0f1"), ("Чат 1", "6b3a00bc-0de0-4a00-8b00-a0b0c0d0e0f2"),
            ("Двойник", "6b3a00bc-0de0-4a00-8b00-a0b0c0d0e0f3"), ("Двойник", "6b3a00bc-0de0-4a00-8b00-a0b0c0d0e0f4")])
    monkeypatch.setattr(work.codex_link, "program", lambda _window: Path("/usr/lib/chatgpt/ChatGPT"))
    chat.links = []

    def put(_window, number, text):
        chat.links.append(number)
        chat.written = chat.takes(text)
        return True

    monkeypatch.setattr(work.codex_link, "put", put)
    return chat


@pytest.mark.parametrize("text", ["Поясни, что внедрили", "Was ist neu?\nUnd warum?", "你好，继续"])
def test_codex_takes_words_under_a_locked_screen_without_a_key(work, codex, text):
    codex.document = "Отчёт - ChatGPT"
    result = act(work, field=FIELD, text=text, send=True)
    assert result["status"] == "done" and codex.sent[-1] == text and codex.links == ["6b3a00bc-0de0-4a00-8b00-a0b0c0d0e0f1"]
    assert codex.done == [("click", "background")]  # the button and nothing else
    assert "Отчёт" in codex.cards[0] and text in codex.cards[0]


def test_under_a_lock_nothing_goes_to_an_unknown_or_another_dialog(work, codex, monkeypatch):
    for title in ("ChatGPT", "Двойник", "Чего нет"):
        codex.document = title
        assert act(work, field=FIELD, text="Продолжай", send=True)["message"] == work.SAY["locked"]
    assert not codex.cards and not codex.links
    codex.document = "Отчёт"

    def elsewhere(_window, _number, text):
        codex.sent, codex.written = ["Совсем другой разговор, о погоде на завтра"], text
        return True

    monkeypatch.setattr(work.codex_link, "put", elsewhere)
    assert act(work, field=FIELD, text="Продолжай", send=True)["message"] == work.SAY["moved"]
    assert not codex.done


def test_a_link_codex_did_not_take_sends_nothing(work, codex, monkeypatch):
    codex.document, codex.takes = "Отчёт", lambda _text: ""
    assert act(work, field=FIELD, text="Продолжай", send=True)["message"] == work.SAY["not_typed"]
    monkeypatch.setattr(work.codex_link, "put", lambda *_args: False)
    assert act(work, field=FIELD, text="Продолжай", send=True)["status"] == "failed"
    assert not codex.done


def test_the_open_dialog_is_the_title_shown_twice(work, codex):
    tree = '- [0] document web "ChatGPT"\n  - [1] push button "Отчёт"\n    - static = "Отчёт"\n  - [2] push button "Чат 1"\n  - heading\n    - static = "Чат 1"'
    seen = work.Look({"tree_markdown": tree, "elements": [
        {"element_index": n, "role": role, "label": label} for n, (role, label) in enumerate(
            [("document web", "ChatGPT"), ("push button", "Отчёт"), ("push button", "Чат 1")])]})
    assert work.codex_link.opened(CHAT, seen) == ("Чат 1", "6b3a00bc-0de0-4a00-8b00-a0b0c0d0e0f2")


# What the driver answered about real windows of Windows Server on 31.12.2026, shortened.
EDGE = """- Window "Probe page - Edge"
  - Pane "Probe page - Edge"
    - [0] Button "Close" [id=view_7 actions=[invoke]]
    - [1] Edit "Address and search bar" [value="D:/page.html" id=view_1017 actions=[expand,set_value,text]]
      - [2] Document "Probe page" [value="file:///D:/page.html" id=RootWebArea actions=[set_value,text,scroll]]
        - Text "Bills"
        - [3] Text "Pay " [actions=[text]]
        - [4] Text "twelve" [actions=[text]]
        - [5] Text " euros to " [actions=[text]]
        - [6] Hyperlink "the shop" [value="file:///D:/x" actions=[invoke,set_value]]
        - [7] Text " today" [actions=[text]]
          - ListItem "One"
          - ListItem "Two"
        - [8] Edit "Empty" [help="Type here" actions=[set_value,text]]
        - [9] Edit "Secret" [password actions=[set_value,text]]
        - [10] Edit "Long" [value="one
two" actions=[set_value,text]]
        - [11] Group "Chat" [actions=[text]]
          - [12] Text "half " [actions=[text]]
          - [13] Text "written" [actions=[text]]
        - [14] Button "Pay later" [actions=[invoke]]"""


def on_windows(tree, **more):
    """The numbered rows as the driver gives them beside the outline."""
    import re

    rows = []
    for index, role, label in re.findall(r'\[(\d+)\] (\w+) "([^"]*)"', tree):
        line = next(line for line in tree.split("\n") if f"[{index}] " in line)
        rows.append({"element_index": int(index), "element_token": f"s:{index}", "role": role, "label": label, "enabled": True,
                     "actions": line.rpartition("actions=[")[2].rstrip("]").split(","), "in_web_content": int(index) > 2,
                     "is_password": " [password " in line, **({"automation_id": "RootWebArea"} if "RootWebArea" in line else {}), **more.get(label, {})})
    return {"tree_markdown": tree, "elements": rows}


def test_a_window_of_windows_is_read(work):
    seen = work.Look(on_windows(EDGE, Long={"value": "one\r\ntwo"}, Secret={"value": "abc"}))
    assert seen.text().splitlines() == ["Bills", "Pay twelve euros to the shop today", "One", "Two", "one", "two", "half written"]
    assert seen.document == "Probe page"
    fields = {row["label"]: seen.inside(row) for row in seen.fields()}
    assert fields == {"Address and search bar": "", "Empty": "", "Secret": "", "Long": "one\ntwo", "Chat": "half written"}
    assert [row["label"] for row in seen.buttons()] == ["Close", "Pay later"]


def test_a_note_on_windows_keeps_its_lines_and_quotes(work):
    tree = '- Window "note.txt - Notepad"\n  - [0] Edit "Text Editor" [value="Say "no"\nSecond" id=15 actions=[set_value,scroll]]\n  - Text "A "word" [x]" [id=3]\n  - Text "end"'
    seen = work.Look(on_windows(tree, **{"Text Editor": {"value": 'Say "no"\r\nSecond'}}))
    assert seen.text().splitlines() == ['Say "no"', "Second", 'A "word" [x]', "end"]


def test_a_page_that_comes_late_on_windows_is_waited_for_once(work, monkeypatch):
    chat, asked = Chat(work, monkeypatch), []
    monkeypatch.setattr(work, "_seen", set())
    frame = EDGE.partition("      - [2]")[0]

    def answer(*_args):
        asked.append(1)
        return {"structuredContent": on_windows(frame if len(asked) < 3 else EDGE, **{"Address and search bar": {"value": "D:/page.html"}})}

    monkeypatch.setattr(chat, "_call_capture_tool", answer)
    assert "Bills" in work.look(chat, CHAT).text() and len(asked) == 3
    # A window without a page is waited for once, not at every look.
    asked.clear()
    note = on_windows(frame, **{"Address and search bar": {"value": "D:/page.html"}})
    monkeypatch.setattr(chat, "_call_capture_tool", lambda *_args: asked.append(1) or {"structuredContent": note})
    other = {**CHAT, "window_id": 71}
    work.look(chat, other)
    first = len(asked)
    work.look(chat, other)
    assert first == 4 and len(asked) == 5


def test_no_password_is_typed_on_windows(work, monkeypatch):
    chat = Chat(work, monkeypatch)
    monkeypatch.setattr(chat, "_call_capture_tool", lambda *_args: {"structuredContent": on_windows(EDGE)})
    assert act(work, field="Secret", text="hunter2")["message"] == work.SAY["password"]
    assert not chat.cards and not chat.done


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
