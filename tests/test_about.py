"""Aegia tells about herself only what is switched on in this profile."""

import json

import pytest

from aegia_plugin.core import about

TELEGRAM = {"platform": "telegram"}
SWITCHES = {"owner_decides": about.CARD, "cloud_pictures": about.PICTURES, "roles": about.ROLE, "delivery": about.GROWTH, "self_check": about.SELF}


def profile(home, **pilot):
    (home / "config.yaml").write_text(json.dumps({"plugins": {"entries": {"aegia": {"settings": {"pilot": pilot}}}}}))


@pytest.mark.parametrize("name", SWITCHES)
def test_each_claim_follows_its_own_switch(_isolated_home, name):
    profile(_isolated_home, agent_tools=True, **{name: True})
    note = about.session_note(TELEGRAM)
    assert [other for other, text in SWITCHES.items() if text in note] == [name]
    profile(_isolated_home, agent_tools=False, **{name: True})
    assert not any(text in about.session_note(TELEGRAM) for text in SWITCHES.values())


def test_money_reviewer_and_executor_are_read_from_the_profile(_isolated_home):
    profile(_isolated_home, agent_tools=True, roles=True)
    bare = about.session_note(TELEGRAM)
    assert "/spend" not in bare and about.REVIEWER not in bare and about.EXECUTOR not in bare
    (_isolated_home / "limits.yaml").write_text('limits: {enabled: true, timezone: UTC, per_day: "7.50", on_limit: stop}\n')
    (_isolated_home / "reviewer.yaml").write_text("reviewer: {enabled: true, provider: p, model: m}\n")
    profile(_isolated_home, agent_tools=True, roles=True, executors={"one": {"write_enabled": True}})
    note = about.session_note(TELEGRAM)
    assert "$7.5 в день." in note and about.REVIEWER in note and about.EXECUTOR in note
    # A ceiling that only warns is not a ceiling, and an unreadable file is no ground for a claim.
    (_isolated_home / "limits.yaml").write_text('limits: {enabled: true, timezone: UTC, per_day: "3", on_limit: warn}\n')
    (_isolated_home / "reviewer.yaml").write_text("reviewer: [\n")
    note = about.session_note(TELEGRAM)
    assert "/spend" not in note and about.REVIEWER not in note and about.ROLE in note


def test_everything_on_fits_and_stays_in_the_owners_chat(_isolated_home):
    (_isolated_home / "limits.yaml").write_text('limits: {enabled: true, timezone: UTC, per_day: "3", on_limit: stop}\n')
    (_isolated_home / "reviewer.yaml").write_text("reviewer: {enabled: true, provider: p, model: m}\n")
    profile(_isolated_home, agent_tools=True, executors={"one": {"write_enabled": True}}, **dict.fromkeys(SWITCHES, True), remember_decisions=True)
    note = about.session_note(TELEGRAM)
    assert about.REMEMBER in note and len(note) <= about.MAX_CHARS and note == about.session_note(TELEGRAM)
    assert about.session_note({"platform": "cron"}) == ""


def test_she_names_the_models_the_owner_allows(_isolated_home):
    path = _isolated_home / "limits.yaml"
    path.write_text("limits: {enabled: true, per_day: '5', on_limit: stop}\n")
    any_model = about.ANY_MODEL.format(seller="OpenRouter")
    assert any_model in about._money()
    path.write_text("limits: {enabled: true, per_day: '5', on_limit: stop, models: [vendor/text]}\n")
    assert "vendor/text" in about._money() and any_model not in about._money()
