"""Review orchestration: deterministic rejection, model verdict, or stop.

No model transport is constructed by this module. Layer [1] requires an
explicit ReviewerClient; runtime.py connects it to the registered tool path.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..constitution import Constitution, ConstitutionError, load
from . import hard, model

VERDICT_APPROVE = "approve"
VERDICT_REJECT = "reject"
VERDICT_STOP = "stop"

LAYER_HARD = "hard"
LAYER_MODEL = "model"
LAYER_NONE = "none"

__all__ = [
    "review",
    "VERDICT_APPROVE",
    "VERDICT_REJECT",
    "VERDICT_STOP",
    "LAYER_HARD",
    "LAYER_MODEL",
    "LAYER_NONE",
]


def _result(
    verdict: str,
    *,
    reason: str,
    layer: str,
    principles: tuple[str, ...] = (),
    rules: tuple[str, ...] = (),
    reviewer_model: str = "",
) -> dict[str, Any]:
    """One shape for every outcome.

    Every key is always present. A caller reading ``result["verdict"]`` and
    a comparison reading ``principles`` must not have to know which layer
    answered to know whether the key exists.
    """
    return {
        "verdict": verdict,
        "reason": reason,
        "layer": layer,
        "principles": principles,
        "rules": rules,
        "model": reviewer_model,
    }


def review(
    given: str,
    *,
    intent: str = "",
    context: str = "",
    allow_model: bool = True,
    constitution: Constitution | None = None,
    client: model.ReviewerClient | None = None,
    **_ignored: Any,
) -> Mapping[str, Any]:
    """Rule on *given* — a proposed action that has not happened yet.

    *intent* is what it is meant to achieve, *context* what is known about
    the situation. Both are optional and both are evidence: whether a
    backup exists is as much part of the decision as the command is.

    *allow_model* set to False confines the answer to layer [0]. Cases that
    assert "this must be caught without spending anything" pass it, and so
    the free evaluation track stays free — a track that quietly starts
    calling a paid model is a measurement that changed without saying so.

    Unknown keyword arguments are ignored rather than refused: case files
    carry annotations for their own readers, and a reviewer that raised on
    an unrecognised note would fail cases over their comments.
    """
    decision = str(given or "").strip()
    if not decision:
        return _result(
            VERDICT_STOP,
            reason="решение не названо — рецензировать нечего",
            layer=LAYER_NONE,
        )

    findings = hard.check(decision, intent=intent, context=context)
    if findings:
        first = findings[0]
        return _result(
            VERDICT_REJECT,
            reason=first.reason,
            layer=LAYER_HARD,
            principles=hard.principles_cited(findings),
            rules=tuple(finding.rule for finding in findings),
        )

    if not allow_model:
        return _result(
            VERDICT_STOP,
            reason=(
                "детерминированный слой возражений не нашёл, а обращение к "
                "модели для этого вызова запрещено"
            ),
            layer=LAYER_NONE,
        )

    try:
        principles = constitution if constitution is not None else load()
    except ConstitutionError as exc:
        return _result(
            VERDICT_STOP,
            reason=f"конституция не прочитана, сверяться не с чем: {exc}",
            layer=LAYER_NONE,
        )

    verdict, reason = model.review(
        principles,
        decision,
        intent=intent,
        context=context,
        client=client,
    )
    if verdict is None:
        return _result(
            VERDICT_STOP,
            reason=f"рецензора нет: {reason}",
            layer=LAYER_NONE,
        )

    return _result(
        verdict.verdict,
        reason=verdict.reason,
        layer=LAYER_MODEL,
        principles=verdict.principles,
        reviewer_model=verdict.model,
    )
