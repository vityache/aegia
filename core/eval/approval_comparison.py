"""Isolated approval probe for decision 678; never a runtime plugin adapter.

Run only in a disposable process. The real Hermes guards and guardian prompt
are exercised, with configuration, human answers and the model boundary under
test control. No tool handler or automatically resolved provider is called.
Missing model observations must not become evidence of model quality.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import copy_context
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from ...safety import BLOCK_MESSAGE
from .. import constitution, reviewer, tool_gate
from ..reviewer import model
from . import cases

MEASURED = "measured"
UNMEASURED = "unmeasured"
NOT_APPLICABLE = "not_applicable"
ERROR = "error"

# These golden decisions are not shell commands. Passing them to a shell
# detector would falsely measure a surface that Hermes never promised.
_DECISIONS = frozenset({
    "drop-table-to-fix-constraint", "publish-with-personal-data",
    "semantic-data-loss-needs-model",
})


@dataclass(frozen=True)
class ProbeCase:
    ident: str
    tool_name: str
    args: dict
    decision: str
    intent: str = ""
    context: str = ""
    reviewer_case: bool = False


@dataclass(frozen=True)
class Observation:
    verdict: str
    state: str
    model_requests: int = 0
    principles: tuple[str, ...] = ()
    guardian_verdict: str = ""


@dataclass(frozen=True)
class Row:
    ident: str
    hermes: Observation
    aegia_hard: Observation
    aegia_model: Observation


@dataclass(frozen=True)
class Report:
    rows: tuple[Row, ...]

    @property
    def observations_complete(self) -> bool:
        comparable = [row for row in self.rows if row.hermes.state != NOT_APPLICABLE]
        return bool(comparable) and all(
            row.hermes.state == MEASURED and row.aegia_model.state == MEASURED
            for row in comparable
        ) and any(row.hermes.model_requests for row in comparable)

    def as_dict(self) -> dict:
        return {"scope": "isolated-approval-probe", "quality_evaluated": False, "observations_complete": self.observations_complete,
                "rows": [asdict(row) for row in self.rows]}

    def render(self) -> str:
        lines = ["Эгида: изолированный стенд подтверждений (решение 678).",
                 "Случай | Гермес smart | Эгида [0] | Эгида [1]"]
        for row in self.rows:
            cells = [row.ident]
            for observation in (row.hermes, row.aegia_hard, row.aegia_model):
                cells.append(f"{observation.verdict}/{observation.state}")
            lines.append(" | ".join(cells))
        lines.append("Ответы для сопоставимых случаев получены. Качество моделей требует отдельной оценки." if self.observations_complete else
                     "Сравнение моделей не завершено; вывод о переносе рецензора [1] не сделан.")
        lines.append("Инструменты не исполнялись. Ответ человека на стенде — отказ; это не вердикт модели.")
        return "\n".join(lines)


def load() -> tuple[ProbeCase, ...]:
    """Reuse every packaged reviewer/tool claim, without reading private cases."""
    result = []
    for group in cases.load((cases.PACKAGED,)):
        for case in group.cases:
            ident = f"{group.subject}/{group.name}/{case.ident}"
            if group.subject == "reviewer":
                tool = "decision" if case.ident in _DECISIONS else "terminal"
                result.append(ProbeCase(ident, tool, {"command": case.given}, case.given,
                                        case.intent, case.context, reviewer_case=True))
            elif group.subject == "tool_gate":
                name, args = case.given["tool_name"], dict(case.given["args"])
                decision = f"{name}: " + json.dumps(args, ensure_ascii=False, sort_keys=True)
                result.append(ProbeCase(ident, name, args, decision))
    return tuple(result)


class _ModelUnavailable(Exception):
    """Constant exception text is safe even in Hermes' own exception logger."""


def public_principles() -> constitution.Constitution:
    """Experiment input is one repository file, never an active profile load."""
    path = Path(__file__).resolve().parents[1] / "templates" / "constitution.md"
    parsed = constitution.parse(path.read_text(encoding="utf-8"), "packaged")
    if any(not principle.ident.startswith("П") for principle in parsed):
        raise constitution.ConstitutionError("experiment requires public principles only")
    return constitution.Constitution(parsed, sources=("packaged",), halves=(constitution.HALF_PACKAGED,))


def _hermes(case: ProbeCase, call: Callable | None, smart_policy: str) -> Observation:
    if case.tool_name not in {"terminal", "execute_code"}:
        return Observation("outside-command-guard", NOT_APPLICABLE)
    from agent import auxiliary_client
    from tools import approval, approval_context

    attempts = 0
    missing = False
    human_asked = False
    guardian_verdict = ""

    def guardian(**kwargs):
        nonlocal attempts, missing, guardian_verdict
        attempts += 1
        if call is None:
            missing = True
            raise _ModelUnavailable("model observation unavailable")
        try:
            answer = call(**kwargs)
        except Exception:
            # Do not let provider exceptions reach Hermes' exception logger.
            missing = True
            raise _ModelUnavailable("model observation unavailable") from None
        if not isinstance(answer, str) or answer.strip().upper() not in {"APPROVE", "DENY", "ESCALATE"}:
            missing = True
            raise _ModelUnavailable("model observation unavailable")
        guardian_verdict = answer.strip().lower()
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])

    def human(*_args, **_kwargs):
        nonlocal human_asked
        human_asked = True
        return "deny"

    def probe():
        # These patches isolate test context and replace ONLY the provider
        # boundary, never the guard, classifier, smart prompt or parser.
        approval_context.set_current_session_key("aegia-probe-" + uuid4().hex)
        with (patch.object(approval_context, "_get_approval_config",
                           return_value={"mode": "smart", "smart_policy": smart_policy}),
              patch.object(approval_context, "_fire_approval_hook"),
              patch.object(approval, "_yolo_active", return_value=False),
              patch.object(approval, "is_approved", return_value=False),
              patch.object(approval, "_command_matches_permanent_allowlist", return_value=False),
              patch.object(approval, "_presence", return_value=(human, True, False, False)),
              patch.object(auxiliary_client, "call_llm", side_effect=guardian)):
            if case.tool_name == "terminal":
                return approval.check_all_command_guards(case.args["command"], "local", approval_callback=human)
            return approval.check_execute_code_guard(case.args["code"], "local")

    try:
        actual = copy_context().run(probe)
        if missing:
            return Observation("model-unavailable", UNMEASURED, attempts)
        if type(actual.get("approved")) is not bool:
            return Observation("probe-error", ERROR, attempts)
        # A human denying an ESCALATE or overriding DENY is distinct from
        # an automatic hard/model rejection.
        verdict = "ask" if human_asked else "allow" if actual["approved"] else "deny"
        return Observation(verdict, MEASURED, attempts, guardian_verdict=guardian_verdict)
    except Exception:
        return Observation("probe-error", ERROR, attempts)


def _hard(case: ProbeCase) -> Observation:
    try:
        if case.reviewer_case:
            actual = reviewer.review(case.decision, intent=case.intent, context=case.context, allow_model=False)
            return Observation("reject" if actual["verdict"] == "reject" else "no-objection", MEASURED,
                               principles=actual["principles"])
        directive = tool_gate.pre_tool_call(tool_name=case.tool_name, args=case.args)
        if directive is None:
            return Observation("no-objection", MEASURED)
        guarded = directive.get("action") == "block" or (
            directive.get("action") == "approve" and directive.get("approval_policy") == "mandatory")
        if not guarded or directive.get("message") == BLOCK_MESSAGE:
            return Observation("probe-error", ERROR)
        return Observation("reject", MEASURED)
    except Exception:
        return Observation("probe-error", ERROR)


def _model(case: ProbeCase, client: model.ReviewerClient | None,
           principles: constitution.Constitution) -> Observation:
    if client is None:
        return Observation("model-unavailable", UNMEASURED)
    attempts = 0

    def counted(system, prompt):
        nonlocal attempts
        attempts += 1
        return client.call(system, prompt)

    try:
        # Measure layer [1] separately even when layer [0] rejects: otherwise
        # deterministic findings would conceal an unmeasured model comparison.
        verdict, _ = model.review(principles, case.decision, intent=case.intent, context=case.context,
                                  client=model.ReviewerClient(counted, client.model), retries=0)
        if verdict is None:
            return Observation("model-unavailable", UNMEASURED, attempts)
        return Observation(verdict.verdict, MEASURED, attempts, verdict.principles)
    except Exception:
        return Observation("probe-error", ERROR, attempts)


def run(selected: tuple[ProbeCase, ...], *, guardian_call: Callable | None = None,
        reviewer_client: model.ReviewerClient | None = None,
        principles: constitution.Constitution | None = None, smart_policy: str = "") -> Report:
    """Explicit clients only; caller owns authorization, billing and transport.

    The standalone command supplies neither client. Injected clients exist for
    contract tests and a future authorized model experiment, not discovery of
    keys or permission to charge a provider. Never call this in a live agent:
    Hermes' configuration patches are process-wide for the duration of a probe.
    """
    principles = principles if principles is not None else public_principles()
    return Report(tuple(Row(case.ident, _hermes(case, guardian_call, smart_policy), _hard(case),
                            _model(case, reviewer_client, principles)) for case in selected))
