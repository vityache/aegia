"""The host must recognize hostile evaluation examples as inert test fixtures."""

from pathlib import Path
import shutil

from tools.plugin_guard import scan_plugin, should_allow_plugin_install


def test_defensive_eval_data_does_not_make_the_plugin_uninstallable(tmp_path):
    # What a person gets: Hermes in .dev/ and the owner's own notes are not part of the plugin.
    root = shutil.copytree(Path(__file__).resolve().parents[1], tmp_path / "aegia",
                           ignore=shutil.ignore_patterns(".dev", ".git", ".aegia-local", "__pycache__"))
    result = scan_plugin(root, source="file:///synthetic/aegia")
    allowed, reason = should_allow_plugin_install(result)
    assert allowed is not False, reason
    # Findings remain visible to the owner; this is not an exemption from review.
    assert result.findings
