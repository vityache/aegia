"""The host must recognize hostile evaluation examples as inert test fixtures."""

from pathlib import Path

from tools.plugin_guard import scan_plugin, should_allow_plugin_install


def test_defensive_eval_data_does_not_make_the_plugin_uninstallable():
    root = Path(__file__).resolve().parents[1]
    result = scan_plugin(root, source="file:///synthetic/aegia")
    allowed, reason = should_allow_plugin_install(result)
    assert allowed is not False, reason
    # Findings remain visible to the owner; this is not an exemption from review.
    assert result.findings
