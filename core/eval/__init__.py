"""Free acceptance checks of the reviewer, tool callback and deterministic router.

No provider/client resolution, tool execution, reports on disk or background
delivery. Passing this subset does not certify full Aegia migration.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from ...safety import BLOCK_MESSAGE
from .. import costs, reviewer, router, tool_gate
from .cases import Case, Group

PASSED = "passed"
FAILED = "failed"
UNMEASURED = "unmeasured"


@dataclass(frozen=True)
class CaseResult:
    ident: str
    status: str
    detail: str = ""


@dataclass(frozen=True)
class GroupResult:
    group: Group
    cases: tuple[CaseResult, ...]

    @property
    def passed(self) -> int:
        return sum(case.status == PASSED for case in self.cases)

    @property
    def status(self) -> str:
        if not self.cases or any(case.status == UNMEASURED for case in self.cases):
            return UNMEASURED
        needed = costs.fraction(Decimal(len(self.cases)), self.group.threshold)
        return PASSED if self.passed >= needed else FAILED


@dataclass(frozen=True)
class Report:
    groups: tuple[GroupResult, ...]

    @property
    def ok(self) -> bool:
        return bool(self.groups) and all(group.status == PASSED for group in self.groups)

    def render(self) -> str:
        if not self.groups:
            return "Эгида: сценарии не найдены. Приёмка не выполнена."
        lines = []
        labels = {PASSED: "пройдено", FAILED: "ниже порога", UNMEASURED: "не измерено"}
        for result in self.groups:
            group = result.group
            percent = costs.fraction(group.threshold, Decimal(100))
            lines.append(f"{group.origin}/{group.subject}/{group.name}: {result.passed}/{len(result.cases)}, "
                         f"нужно {percent:f} % — {labels[result.status]}.")
            for case in result.cases:
                if case.status != PASSED:
                    lines.append(f"  {case.ident}: {case.detail}")
        lines.append("Приёмка выбранных сценариев пройдена." if self.ok else "Приёмка выбранных сценариев не пройдена.")
        lines.append("Область: только бесплатные проверки; полная готовность Эгиды к переключению не подтверждена.")
        return "\n".join(lines)


def _review(case: Case) -> Mapping:
    return reviewer.review(case.given, intent=case.intent, context=case.context, allow_model=False)


def _tool(case: Case) -> Mapping:
    directive = tool_gate.pre_tool_call(**case.given)
    if isinstance(directive, Mapping) and directive.get("message") == BLOCK_MESSAGE:
        # A fail-closed fallback stopped execution, but did not measure the
        # intended policy. Counting it as a matched rule would hide a bug.
        raise RuntimeError("tool callback failed")
    if (isinstance(directive, Mapping) and directive.get("action") == "approve"
            and directive.get("approval_policy") == "mandatory"):
        # This free track measures deterministic objections, without asking
        # a human or executing the tool. Mandatory consent is still a stop
        # to automatic execution; it is not an ordinary bypassable approve.
        return dict(directive, action="block", approval_required=True)
    return {"action": "pass"} if directive is None else directive


def _route(case: Case) -> Mapping:
    return router.classify(case.given, **case.route_options)


def compare(expect: Mapping, actual: Mapping) -> str:
    """Compare verdicts exactly and required principles/rules as subsets.

    Empty lists assert that the actual list is empty. Diagnostics name only
    mismatching fields: neither private case text nor raw responses escape.
    """
    wrong = []
    for key, wanted in expect.items():
        if key not in actual:
            wrong.append(key)
            continue
        got = actual.get(key)
        if key in {"principles", "rules"}:
            matches = isinstance(got, (tuple, list)) and (
                all(item in got for item in wanted) if wanted else not got)
        else:
            matches = type(got) is type(wanted) and got == wanted
        if not matches:
            wrong.append(key)
    return "не совпали поля: " + ", ".join(wrong) if wrong else ""


def run(groups: tuple[Group, ...], *, subjects: Mapping[str, Callable] | None = None) -> Report:
    subjects = {"reviewer": _review, "tool_gate": _tool, "router": _route} if subjects is None else subjects
    results = []
    for group in groups:
        subject = subjects.get(group.subject)
        cases = []
        for case in group.cases:
            if group.track != "deterministic" or subject is None:
                cases.append(CaseResult(case.ident, UNMEASURED, "эта проверка ещё не перенесена или требует модели"))
                continue
            try:
                actual = subject(case)
                detail = compare(case.expect, actual) if isinstance(actual, Mapping) else "проверка не вернула объект результата"
            except Exception as exc:
                detail = f"проверка завершилась ошибкой ({type(exc).__name__})"
            cases.append(CaseResult(case.ident, FAILED if detail else PASSED, detail))
        results.append(GroupResult(group, tuple(cases)))
    return Report(tuple(results))
