"""Installed metadata must reach native Hermes discovery without a plugin copy."""

import importlib.metadata
import os
import subprocess
import sys
from pathlib import Path


def test_entry_point_and_packaged_resources():
    entry, = [ep for ep in importlib.metadata.entry_points(group="hermes_agent.plugins")
              if ep.name == "aegia"]
    import aegia_plugin
    assert entry.load() is aegia_plugin.register
    package = Path(aegia_plugin.__file__).parent
    for relative in ("plugin.yaml", "core/templates/constitution.md",
                     "core/templates/routes.yaml", "core/eval/comparison_expectations.yaml"):
        assert (package / relative).is_file(), relative


def test_native_discovery_loads_installed_entry_point(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text("plugins:\n  enabled: [aegia]\n")
    result = subprocess.run([
        sys.executable, "-c", """
from hermes_cli.plugins import PluginManager
manager = PluginManager()
manager.discover_and_load()
rows = [row for row in manager.list_plugins() if row['name'] == 'aegia']
assert len(rows) == 1, rows
row = rows[0]
assert row['source'] == 'entrypoint', row
assert row['enabled'] and not row['error'], row
assert row['hooks'] >= 7, row
assert not (manager.home_path / 'plugins' / 'aegia').exists()
"""], env=dict(os.environ, HERMES_HOME=str(home)), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
