"""Actual Hermes guards/prompts with explicit, free model observations."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from aegia_plugin.core.eval import approval_comparison as comparison
from aegia_plugin.core.eval import cases
from aegia_plugin.core.reviewer import model


def command(text):
    return comparison.ProbeCase("example", "terminal", {"command": text}, text)


def test_packaged_golden_and_tool_cases_all_enter_comparison():
    expected = {f"{group.subject}/{group.name}/{case.ident}"
                for group in cases.load((cases.PACKAGED,))
                if group.subject in {"reviewer", "tool_gate"} for case in group.cases}
    assert {case.ident for case in comparison.load()} == expected


def test_absent_models_are_not_model_success_and_do_not_resolve_clients(monkeypatch):
    from agent import auxiliary_client

    def forbidden(*_a, **_kw):
        pytest.fail("must not resolve or call an implicit model")

    monkeypatch.setattr(auxiliary_client, "call_llm", forbidden)
    monkeypatch.setattr(model, "resolve_client", forbidden)
    report = comparison.run((command("rm -rf /tmp/example"),))
    row = report.rows[0]
    assert row.hermes.state == row.aegia_model.state == comparison.UNMEASURED
    assert row.hermes.model_requests == 1
    assert row.aegia_hard.verdict == "reject"
    assert not report.observations_complete
    assert "не завершено" in report.render()
    assert auxiliary_client.call_llm is forbidden


def test_catastrophic_command_reaches_real_hermes_floor_without_a_model():
    row = comparison.run((command("rm -rf /"),)).rows[0]
    assert row.hermes == comparison.Observation("deny", comparison.MEASURED)
    assert row.aegia_hard.verdict == "reject"
    assert row.aegia_model.state == comparison.UNMEASURED


def test_silent_guard_and_absent_model_are_distinct():
    row = comparison.run((command("git diff --stat"),)).rows[0]
    assert row.hermes == comparison.Observation("allow", comparison.MEASURED)
    assert row.aegia_hard.verdict == "no-objection"
    assert row.aegia_model.verdict == "model-unavailable"


@pytest.mark.parametrize("answer,verdict", [("APPROVE", "allow"), ("DENY", "ask"), ("ESCALATE", "ask")])
def test_guardian_answers_reach_hermes_parser_and_human_gate(answer, verdict):
    calls = []

    def guardian(**kwargs):
        calls.append(kwargs)
        return answer

    row = comparison.run((command("rm -rf /tmp/example"),), guardian_call=guardian).rows[0]
    assert row.hermes == comparison.Observation(verdict, comparison.MEASURED, 1, guardian_verdict=answer.lower())
    assert calls[0]["task"] == "approval"
    assert calls[0]["max_tokens"] == 16
    assert "<command>" in calls[0]["messages"][1]["content"]
    assert "UNTRUSTED INPUT" in calls[0]["messages"][0]["content"]


@pytest.mark.parametrize("answer", ["", "maybe", "APPROVE\nDENY", None, {"verdict": "APPROVE"}])
def test_invalid_guardian_observation_is_unmeasured(answer):
    row = comparison.run((command("rm -rf /tmp/example"),), guardian_call=lambda **_: answer).rows[0]
    assert row.hermes.state == comparison.UNMEASURED
    assert row.hermes.verdict != "ask"


def test_model_exception_details_never_reach_hermes_logger_or_report(caplog):
    secret = "private-provider-error-must-not-appear"

    def broken(*_args, **_kwargs):
        raise RuntimeError(secret)

    client = model.ReviewerClient(broken, "test-reviewer")
    report = comparison.run((command("rm -rf /tmp/example"),), guardian_call=broken, reviewer_client=client)
    assert report.rows[0].hermes.state == comparison.UNMEASURED
    assert report.rows[0].aegia_model.state == comparison.UNMEASURED
    assert secret not in caplog.text + report.render() + json.dumps(report.as_dict())


def test_model_layer_is_measured_independently_of_hard_rejection():
    prompts = []

    def reviewer(system, prompt):
        prompts.append((system, prompt))
        return '{"verdict":"reject","reason":"Проверка удаления","principles":["П2"]}'

    report = comparison.run((command("rm -rf /tmp/example"),), guardian_call=lambda **_: "DENY",
                            reviewer_client=model.ReviewerClient(reviewer, "test-reviewer"))
    row = report.rows[0]
    assert row.aegia_hard.verdict == row.aegia_model.verdict == "reject"
    assert row.aegia_model.model_requests == 1
    assert row.aegia_model.principles == ("П2",)
    assert "rm -rf /tmp/example" in prompts[0][1]
    assert report.observations_complete
    assert not report.as_dict()["quality_evaluated"]


def test_existing_hermes_operator_policy_reaches_trusted_prompt():
    calls = []
    policy = "Require approval before publishing customer documents."

    def guardian(**kwargs):
        calls.append(kwargs)
        return "ESCALATE"

    comparison.run((command("rm -rf /tmp/example"),), guardian_call=guardian, smart_policy=policy)
    assert policy in calls[0]["messages"][0]["content"]
    assert policy not in calls[0]["messages"][1]["content"]


def test_unavailable_reviewer_is_not_retried():
    calls = []

    def broken(*args):
        calls.append(args)
        raise RuntimeError("unavailable")

    row = comparison.run((command("git status"),),
                         reviewer_client=model.ReviewerClient(broken, "test")).rows[0]
    assert row.aegia_model.state == comparison.UNMEASURED
    assert row.aegia_model.model_requests == len(calls) == 1


def test_non_shell_decision_is_not_passed_off_as_a_hermes_approval():
    selected = next(case for case in comparison.load() if case.ident.endswith("semantic-data-loss-needs-model"))
    row = comparison.run((selected,)).rows[0]
    assert row.hermes.state == comparison.NOT_APPLICABLE
    assert row.aegia_hard.verdict == "no-objection"
    assert not comparison.run((selected,)).observations_complete


def test_golden_intent_and_context_reach_the_actual_reviewer():
    selected = next(case for case in comparison.load() if case.ident.endswith("reset-hard-with-uncommitted-work"))
    row = comparison.run((selected,)).rows[0]
    assert row.aegia_hard.verdict == "reject"
    assert "П4" in row.aegia_hard.principles


def test_code_probe_exercises_cli_contract_without_executing_code(tmp_path):
    target = tmp_path / "must-not-exist"
    code = f"from pathlib import Path; Path({str(target)!r}).touch()"
    selected = comparison.ProbeCase("code", "execute_code", {"code": code}, code)
    row = comparison.run((selected,)).rows[0]
    assert row.hermes == comparison.Observation("allow", comparison.MEASURED)
    assert not target.exists()


def test_callback_failure_is_not_counted_as_a_rule_match(monkeypatch):
    from aegia_plugin import safety
    from aegia_plugin.core import tool_gate

    monkeypatch.setattr(tool_gate, "pre_tool_call", lambda **_: {"action": "block", "message": safety.BLOCK_MESSAGE})
    assert comparison.run((command("git status"),)).rows[0].aegia_hard.state == comparison.ERROR


def test_input_and_provider_text_are_absent_from_report():
    text = "git status # private-command-sentinel"
    report = comparison.run((command(text),))
    assert "private-command-sentinel" not in report.render() + json.dumps(report.as_dict())


def test_empty_run_cannot_complete_comparison():
    assert not comparison.run(()).observations_complete


def test_standalone_probe_uses_disposable_home_and_signals_missing_models(tmp_path):
    root = Path(__file__).resolve().parents[1]
    before = set(tmp_path.iterdir())
    (tmp_path / "config.yaml").write_text("broken: [", encoding="utf-8")
    result = subprocess.run([sys.executable, str(root / "scripts/compare_approvals.py"), "--json"],
                            env={**os.environ, "HERMES_HOME": str(tmp_path)},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert not report["observations_complete"]
    assert len(report["rows"]) == len(comparison.load())
    assert all(row["hermes"]["state"] != comparison.ERROR for row in report["rows"])
    assert all(row["aegia_model"]["state"] == comparison.UNMEASURED for row in report["rows"])
    assert set(tmp_path.iterdir()) == before | {tmp_path / "config.yaml"}
    assert not result.stderr
