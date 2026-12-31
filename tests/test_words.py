"""Every string the owner can see exists in Russian and English, and none is written past the dictionary."""

import ast
from pathlib import Path
import re

from agent import i18n_layers
from agent.i18n import reset_language_cache, t
import pytest

from aegia_plugin.core import constitution, decisions, delivery, language, role, self_check, tool_gate, words
from aegia_plugin.core.reviewer import hard, leaving, runtime, schedule

ROOT = Path(__file__).parents[1]
SHOWN = [ROOT / "__init__.py", ROOT / "commands.py", *sorted((ROOT / "core").rglob("*.py")), *sorted((ROOT / "chat").glob("*.py"))]


def phrases():
    """Everything that reaches tr(): literals at the call, and the tables whose rows are passed to it."""
    found = set()
    for path in SHOWN:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tr" and node.args:
                found |= {part.value for part in ast.walk(node.args[0])
                          if isinstance(part, ast.Constant) and re.search("[А-Яа-я]", str(part.value))}
    found |= {rule.reason for rule in hard.RULES} | {finding.reason for finding in (*leaving.FINDINGS, schedule.BLIND, schedule.LIST)}
    found |= {label for label, *_ in role.GROUPS.values()} | set(delivery.TRUST.values()) | set(delivery.PLUGIN_TRUST.values()) | set(decisions.FILE_STEPS.values())
    found |= {tool_gate.SERVICE.reason} | set(self_check.WHAT.values()) | {words_ for row in self_check.TROUBLES.values() for words_ in row}
    found |= {runtime.NO_CONTEXT, runtime.NO_ANSWER, runtime.TOO_BIG}
    from aegia_plugin import commands
    from aegia_plugin.chat import server
    from aegia_plugin.core import executors, pilot_agent_tools, strong
    found |= {strong.DONE, strong.DONE_UNPRICED, strong.SHARED, strong.REPLACED, strong.SILENT, strong.SPENT}
    found |= set(server.WORDS.values())
    found |= {commands.USAGE, commands.UNAVAILABLE, executors.PRIVATE_RESULT, pilot_agent_tools.PRIVATE_RESULT}
    # Plain reasons of the file gate, translated where they are shown.
    source = ast.parse((ROOT / "core/reviewer/gate.py").read_text(encoding="utf-8"))
    found |= {node.args[2].value for node in ast.walk(source) if isinstance(node, ast.Call)
              and getattr(node.func, "id", "") == "_finding" and isinstance(node.args[2], ast.Constant)}
    known = constitution.parse(constitution.PACKAGED_CONSTITUTION.read_text(encoding="utf-8"), "packaged")
    found |= {re.split(r"(?<=[.!?]) ", principle.statement)[0] for principle in known}
    return found | {"рецензор", "фоновая рецензия", "куратор", "картинки", "сильная модель", "фоновый вызов (роль неизвестна)", "основная модель",
                    "Не могу заранее посчитать, сколько будет стоить этот запрос, поэтому он не отправлен. Деньги не потрачены. Начните беседу заново командой /new или выберите другую модель командой /model.", "Остатка дневного бюджета недостаточно.",
                    "Остатка месячного бюджета недостаточно.", "В бюджете есть неопределённые списания.",
                    "Эгида не смогла подтвердить допуск.", "Доля сильной модели в вашем потолке израсходована."}


@pytest.fixture
def speak(monkeypatch):
    packs = [i18n_layers.register_pack(lang, "core", i18n_layers.parse_locale_file(ROOT / f"locales/{lang}.yaml"),
                                       source="words-test") for lang in ("ru", "en")]

    def to(lang):
        monkeypatch.setenv("HERMES_LANGUAGE", lang)
        reset_language_cache()

    yield to
    for pack in packs:
        i18n_layers.unregister_pack(pack)
    monkeypatch.undo()
    reset_language_cache()


def test_spanish_is_whole_and_keeps_every_condition():
    """The site and the installation page speak Spanish: no card may fall back to English there."""
    spanish = i18n_layers.parse_locale_file(ROOT / "locales/es.yaml")
    known = language.originals()
    assert set(spanish) == set(known)
    for key, source in known.items():
        assert language.problem("es", source, spanish[key]) is None, key
        assert not re.search("[А-Яа-яЁё]", spanish[key]) or re.search("[А-Яа-яЁё]", language._catalog("en")[key]), key
    assert not language._typed_words(spanish) and language.missing("es") == {}


def test_english_covers_every_string():
    russian, english = (i18n_layers.parse_locale_file(ROOT / f"locales/{lang}.yaml") for lang in ("ru", "en"))
    listed = {key.removeprefix(words.PHRASE) for key in english if key.startswith(words.PHRASE)}
    assert phrases() == listed
    assert set(russian) == {key for key in english if not key.startswith(words.PHRASE)}
    for key, source in language.originals().items():
        assert language.problem("en", source, english[key]) is None, key


def test_no_locale_is_forced_and_consents_are_real_keys():
    assert not [str(path) for path in SHOWN if 'lang="ru"' in path.read_text(encoding="utf-8")]
    assert {key for row in language.CONSENTS for key in row} <= set(language.originals())


def test_the_same_card_in_two_languages(speak):
    found = hard.check("rm -rf /home/u/photos")
    speak("ru")
    russian = tool_gate.reasons(found), tool_gate.principle_lines(found)
    assert russian[0].startswith("удаление вместе со всем, что внутри")
    speak("en")
    english = tool_gate.reasons(found), tool_gate.principle_lines(found)
    assert not re.search("[А-Яа-я]", english[0])
    assert not re.search("[А-Яа-я]", re.sub(r"П\d+", "", english[1]))
    assert t("aegia.pilot.stop_yes") != "aegia.pilot.stop_yes"


def test_unknown_words_and_braces_come_back_untouched(speak):
    speak("en")
    assert words.tr("удали {файл} из /tmp") == "удали {файл} из /tmp"


def test_a_private_answer_is_recognised_in_any_spoken_language(speak):
    from aegia_plugin.core.pilot_agent_tools import PRIVATE_RESULT

    speak("en")
    shown = words.tr(PRIVATE_RESULT)
    speak("ru")
    assert shown != PRIVATE_RESULT
    assert words.marked(shown + ".\nx", PRIVATE_RESULT) and words.marked(PRIVATE_RESULT + ".", PRIVATE_RESULT)
    assert not words.marked("Hello", PRIVATE_RESULT)
