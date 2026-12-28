"""Profile identity must survive upgrades without changing the base catalog."""

from pathlib import Path

from agent import i18n_layers
from agent.i18n import t
from aegia_plugin.core import identity


def test_aegia_identity_preserves_owner_notes_and_upgrades_once():
    current = identity.TEMPLATE.read_text(encoding="utf-8")
    intro, _, body = current.split("\n\n", 2)
    user = "Мой проект называется Hermes. Оставь название без изменений."
    previous = intro + "\n\n" + body + "\n" + user
    for original in (previous, identity.STOCK_IDENTITY + user, user):
        migrated = identity.profile_text(original)
        assert migrated.startswith("Ты — Эгида")
        assert migrated.count("Ты — Эгида") == 1
        assert migrated.endswith(user)
        assert migrated == identity.profile_text(migrated)


def test_aegia_identity_in_gateway_notifications():
    messages = i18n_layers.parse_locale_file(Path(__file__).parents[1] / "locales/ru.yaml")
    before = t("gateway.startup.online", lang="ru")
    pack = i18n_layers.register_pack("ru", "core", messages, source="aegia-identity-test")
    try:
        for key in ("startup.online", "startup.restarted", "shutdown.notice_shutdown", "shutdown.notice_restart"):
            assert t("gateway." + key, lang="ru").startswith("Эгида ")
    finally:
        i18n_layers.unregister_pack(pack)
    assert t("gateway.startup.online", lang="ru") == before


def test_model_identity_is_taken_from_the_active_session():
    session = {"platform": "telegram", "model": "qwen3-vl:8b", "provider": "custom"}
    section = identity.session_identity(session)
    assert "qwen3-vl:8b" in section and "custom" in section
    assert "deepseek" not in section
