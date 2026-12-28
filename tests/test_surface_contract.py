"""The installed Hermes offers every surface the plugin relies on.

This is the test that turns a breaking Hermes upgrade into a red run instead
of a silent change in behaviour (decision 674).
"""

import importlib
import os


def test_required_p2_stand_has_the_native_file_policy_hook(plugin):
    from hermes_cli.plugins import VALID_HOOKS

    surfaces = importlib.import_module(f"{plugin.__name__}.surfaces")
    assert not os.environ.get("AEGIA_REQUIRE_P2") or surfaces.FILE_WRITE_POLICY_HOOK in VALID_HOOKS


def test_every_relied_on_surface_exists(plugin):
    compat = importlib.import_module(f"{plugin.__name__}.compat")
    report = compat.check()
    assert report.ok, (
        f"Hermes {report.hermes_version} lacks: hooks={report.missing_hooks} "
        f"middleware={report.missing_middleware} context={report.missing_context_methods} "
        f"helpers={report.missing_helpers}")


def test_report_names_what_is_missing(plugin, monkeypatch):
    compat = importlib.import_module(f"{plugin.__name__}.compat")
    surfaces = importlib.import_module(f"{plugin.__name__}.surfaces")
    monkeypatch.setattr(surfaces, "HOOKS", surfaces.HOOKS | {"no_such_hook_anywhere"})
    report = compat.check()
    assert not report.ok
    assert report.missing_hooks == ["no_such_hook_anywhere"]


def test_missing_profile_helper_is_reported(plugin, monkeypatch):
    compat = importlib.import_module(f"{plugin.__name__}.compat")
    surfaces = importlib.import_module(f"{plugin.__name__}.surfaces")
    monkeypatch.setattr(surfaces, "HELPERS", {("hermes_constants", "absent_helper")})
    report = compat.check()
    assert not report.ok
    assert report.missing_helpers == ["hermes_constants.absent_helper"]
