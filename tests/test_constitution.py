"""The document the reviewer checks against, and how it refuses to be half-read."""

from __future__ import annotations

import os

import pytest

from aegia_plugin.core import constitution as c


@pytest.fixture(autouse=True)
def _clear_cache():
    c.clear_cache()
    yield
    c.clear_cache()

PACKAGED = """# Заголовок

Пояснение формата, которое принципом не является.

---

## Раздел

П1. Первое утверждение, которое переносится
    на вторую строку.

    Обоснование, которое в промпт не идёт.

П2. Второе утверждение.
"""

PRIVATE = """# Приватная

---

## Свой раздел

Л1. Личное правило.
"""


@pytest.fixture()
def halves(tmp_path):
    packaged = tmp_path / "packaged.md"
    private = tmp_path / "private.md"
    packaged.write_text(PACKAGED, encoding="utf-8")
    private.write_text(PRIVATE, encoding="utf-8")
    return packaged, private


def test_statement_survives_a_line_break(halves):
    """Measured on П2 of the real file: a wrapped rule was cut in half.

    The first version split on the newline, so the part naming what must
    not be deleted was filed under history and never reached the prompt.
    """
    packaged, _ = halves
    principles = c.parse(packaged.read_text(encoding="utf-8"), "test")
    first = principles[0]
    assert first.statement == "Первое утверждение, которое переносится на вторую строку."
    assert first.rationale == "Обоснование, которое в промпт не идёт."


def test_front_matter_is_not_a_principle(halves):
    packaged, _ = halves
    principles = c.parse(packaged.read_text(encoding="utf-8"), "test")
    assert [p.ident for p in principles] == ["П1", "П2"]


def test_prompt_carries_statements_and_not_rationale(halves):
    packaged, private = halves
    loaded = c.load(packaged=packaged, private=private)
    prompt = loaded.for_prompt()
    assert "Первое утверждение" in prompt
    assert "Обоснование" not in prompt


def test_private_half_is_appended_and_reported(halves):
    packaged, private = halves
    loaded = c.load(packaged=packaged, private=private)
    assert [p.ident for p in loaded.principles] == ["П1", "П2", "Л1"]
    assert loaded.has_private_half is True
    assert loaded.get("Л1").is_private is True


def test_missing_private_half_is_not_an_error(halves, tmp_path):
    packaged, _ = halves
    loaded = c.load(packaged=packaged, private=tmp_path / "absent.md")
    assert loaded.has_private_half is False
    assert loaded.get("Л1") is None


def test_unreadable_private_half_is_an_error(halves):
    """A written rule that is not applied is worse than an unwritten one."""
    packaged, private = halves
    private.write_text("# Приватная\n\n---\n\nПросто текст без принципов.\n", encoding="utf-8")
    with pytest.raises(c.ConstitutionError, match="принципы не найдены"):
        c.load(packaged=packaged, private=private)


def test_duplicate_identifier_is_refused(halves):
    packaged, _ = halves
    text = packaged.read_text(encoding="utf-8") + "\nП1. Ещё одно.\n"
    with pytest.raises(c.ConstitutionError, match="повтор"):
        c.parse(text, "test")


def test_private_may_not_shadow_packaged(halves):
    packaged, private = halves
    private.write_text("# П\n\n---\n\nП1. Подмена.\n", encoding="utf-8")
    with pytest.raises(c.ConstitutionError, match="совпадает"):
        c.load(packaged=packaged, private=private)


def test_shipped_constitution_loads_without_the_private_half(tmp_path):
    """The fork's own half must stand alone: a fresh install has no other."""
    loaded = c.load(private=tmp_path / "absent.md")
    assert loaded.has_private_half is False
    assert all(not p.is_private for p in loaded.principles)
    assert len(loaded.principles) >= 20


def test_load_is_cached_until_a_half_changes(halves):
    """Mirrors ``router.registry.load()``'s cache: the reviewer gate reads
    this on every file edit (decision 465), and re-parsing two files per
    call measured at ~200 microseconds, next to the gate's own ~52.
    """
    packaged, private = halves
    first = c.load(packaged=packaged, private=private)
    second = c.load(packaged=packaged, private=private)
    assert second is first  # same object: a cache hit, not just equal content

    # A distinct mtime is forced rather than trusted to same-second writes,
    # which share one on some filesystems and would hide a real
    # cache-invalidation bug behind a test that never actually re-parsed.
    bumped = private.stat().st_mtime + 1
    private.write_text(PRIVATE + "\nЛ2. Второе личное правило.\n", encoding="utf-8")
    os.utime(private, (bumped, bumped))

    third = c.load(packaged=packaged, private=private)
    assert third is not first
    assert third.get("Л2") is not None


def test_shipped_constitution_carries_no_personal_strings(tmp_path):
    """Anonymisation is a property of the shipped half, so it gets a test.

    The private half is pointed at an empty directory rather than left to
    default: a test that reached into the operator's own file would be
    checking the machine, not the fork.
    """
    loaded = c.load(private=tmp_path / "absent.md")
    text = "\n".join(f"{p.statement} {p.rationale}" for p in loaded.principles).casefold()
    for needle in ("/home/", "@gmail", "@yandex", "jira", "bitbucket"):
        assert needle not in text


def test_the_cache_keeps_one_version_not_every_version_ever_read(tmp_path, monkeypatch):
    """A gateway lives for weeks and the owner edits the constitution; a
    cache keyed on mtime that never evicts keeps every version it saw."""
    from aegia_plugin.core import constitution

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    constitution.clear_cache()
    private = tmp_path / "constitution.md"
    for n in range(1, 4):
        private.write_text(f"# П\n\n---\n\n## Р\n\nЛ1. Правило номер {n}.\n", encoding="utf-8")
        constitution.load()
        assert len(constitution._cache) == 1
