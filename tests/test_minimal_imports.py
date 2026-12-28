"""A strict minimal-profile contract, measured inside the real gateway process."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("measure_imports", ROOT / "scripts/measure_imports.py")
measurement = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measurement)


@pytest.fixture(scope="module")
def gateway_measurement(tmp_path_factory):
    return measurement.measure(tmp_path_factory.mktemp("import-contract") / "run")


def test_gateway_import_measurement_after_model_turn(gateway_measurement):
    result, snapshot = gateway_measurement
    assert result["reaped"] and result["temporary_home_removed"]
    modules = snapshot["modules"]
    assert {"gateway.run", "openai", "aegia_plugin"} <= modules.keys()
    assert not [n for n in modules if any(n == p or n.startswith(p + ".")
                                        for p in measurement.FORBIDDEN_PROVIDERS)]
    assert not [n for n in modules if n.startswith("hermes_plugins.")
                and not n.startswith("hermes_plugins.platforms__telegram")]


def test_minimal_import_contract(gateway_measurement):
    modules = gateway_measurement[1]["modules"]
    unexpected = sorted(set(measurement.FORBIDDEN_MODULES) & modules.keys())
    assert not unexpected, "Unconditional stock Hermes imports: " + ", ".join(unexpected)
