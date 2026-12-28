"""A gate that crashes blocks; an observer that crashes changes nothing."""

import importlib
import logging

import pytest


def _safety(plugin):
    return importlib.import_module(f"{plugin.__name__}.safety")


def test_fail_closed_turns_an_exception_into_a_block(plugin):
    safety = _safety(plugin)

    @safety.fail_closed
    def gate(**kwargs):
        raise RuntimeError("boom")

    result = gate(tool_name="terminal", args={"command": "rm -rf /"})
    assert result["action"] == "block"
    assert result["message"]


def test_fail_closed_passes_a_working_gate_through(plugin):
    safety = _safety(plugin)

    @safety.fail_closed
    def gate(**kwargs):
        return None

    assert gate(tool_name="terminal", args={}) is None


def test_fail_open_swallows_and_warns_once(plugin, caplog):
    safety = _safety(plugin)

    @safety.fail_open
    def observer(**kwargs):
        raise RuntimeError("boom")

    with caplog.at_level(logging.DEBUG, logger="aegia"):
        assert observer() is None
        assert observer() is None
    levels = [r.levelno for r in caplog.records if "continuing without it" in r.getMessage()]
    assert levels == [logging.WARNING, logging.DEBUG]


@pytest.mark.parametrize("wrapper_name", ["fail_closed", "fail_open"])
def test_callback_errors_keep_private_text_out_of_logs(plugin, caplog, wrapper_name):
    safety = _safety(plugin)
    marker = "TEST_ONLY_PRIVATE_MARKER"

    @getattr(safety, wrapper_name)
    def broken(**kwargs):
        try:
            raise ValueError(marker)
        except ValueError as exc:
            raise RuntimeError(f"request failed: {marker}") from exc

    with caplog.at_level(logging.DEBUG, logger="aegia"):
        results = [broken(), broken()]

    if wrapper_name == "fail_closed":
        assert all(result["action"] == "block" for result in results)
    else:
        assert results == [None, None]
        assert [record.levelno for record in caplog.records] == [logging.WARNING, logging.DEBUG]
    assert "RuntimeError" in caplog.text
    assert marker not in caplog.text + str(results)
    assert all(record.exc_info is None and record.stack_info is None for record in caplog.records)
