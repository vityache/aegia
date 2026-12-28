"""Test harness: real Hermes imports, a throwaway HERMES_HOME, the plugin as a package.

HERMES_HOME is pinned before anything imports Hermes, because Hermes modules
cache paths derived from it at import time. Nothing here may touch ~/.hermes.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

_HOME = Path(tempfile.mkdtemp(prefix="aegia-test-home-"))
os.environ["HERMES_HOME"] = str(_HOME)
# Hermes imports may probe optional features. Tests must never install extras
# into a temporary profile or invoke the package-manager runtime.
os.environ["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
os.environ["HERMES_LANGUAGE"] = "ru"

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "aegia_plugin"


def _load_plugin_package():
    """Import the installed package, including its editable mapping."""
    return __import__(PACKAGE)


_load_plugin_package()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_DISABLE_LAZY_INSTALLS", "1")
    # Match Hermes' isolated runner: ambient Relay plugins must not start workers/exporters.
    relay_plugins = home / "relay-plugins.toml"
    relay_plugins.write_text("version = 1\n\n[plugins.policy.defaults]\nallowed = false\n")
    monkeypatch.setenv("HERMES_NEMO_RELAY_PLUGINS_TOML", str(relay_plugins))
    return home


@pytest.fixture
def plugin():
    return sys.modules[PACKAGE]


@pytest.fixture
def p4_context(monkeypatch):
    """An unregistered real context so tests can control policy ordering."""
    from hermes_cli import plugins
    from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest

    manager = PluginManager()
    monkeypatch.setattr(plugins, "_plugin_manager", manager)
    monkeypatch.setattr(plugins, "_plugin_managers_by_home", {})
    return PluginContext(PluginManifest(name="aegia", source="user"), manager)
