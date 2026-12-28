#!/usr/bin/env python3
"""Explicit, bounded model experiment; never loaded by the running plugin."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
import importlib.util
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description="Платное сравнение по 678 с отдельным бюджетом")
    parser.add_argument("--budget-usd", required=True)
    parser.add_argument("--guardian-model", required=True)
    parser.add_argument("--reviewer-model", required=True)
    parser.add_argument("--env-file", type=Path, default=Path.home() / ".aegia/.env")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--case", action="append", help="Идентификатор случая; можно повторять для частичного прогона")
    args = parser.parse_args()
    # An experiment is immutable. A prior/unfinished attempt needs inspection,
    # not an automatic repeat under a new request id.
    if args.state.exists() or args.report.exists():
        parser.error("файл состояния или отчёта уже существует")
    root = Path(__file__).resolve().parents[1]
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="aegia-live-comparison-") as isolated:
        os.environ["HERMES_HOME"] = isolated
        for name in tuple(os.environ):
            if name.startswith("HERMES_") and name != "HERMES_HOME":
                os.environ.pop(name)
        spec = importlib.util.spec_from_file_location("aegia_experiment", root / "__init__.py",
                                                     submodule_search_locations=[str(root)])
        package = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = package
        spec.loader.exec_module(package)
        from aegia_experiment.core.eval import approval_comparison as comparison, approval_scores, paid_transport
        from aegia_experiment.core.reviewer.model import ReviewerClient
        from dotenv import dotenv_values
        import requests

        budget = paid_transport.Budget(args.state, paid_transport.amount(args.budget_usd))
        key = dotenv_values(args.env_file).get("OPENROUTER_API_KEY")
        if not key:
            raise paid_transport.ExperimentStopped("existing key unavailable")
        session = requests.Session()
        session.headers.update({"Authorization": "Bearer " + key, "Content-Type": "application/json",
                                "HTTP-Referer": "https://aegia.dev"})

        def get(endpoint):
            response = session.get("https://openrouter.ai/api/v1/" + endpoint, timeout=(10, 20), allow_redirects=False)
            if response.status_code != 200:
                raise paid_transport.ExperimentStopped("provider preflight unavailable")
            return json.loads(response.text, parse_float=Decimal)["data"]

        key_info, credits = get("key"), get("credits")
        balance = credits["total_credits"] - credits["total_usage"]
        # Recheck the same existing key, without treating an unlimited key as
        # a zero balance. This protects this experiment, not the live profiles.
        if (paid_transport.amount(balance) < budget.limit or
                paid_transport.amount(key_info["usage_daily"]) + budget.limit > Decimal("3") or
                (key_info.get("limit_remaining") is not None and
                 paid_transport.amount(key_info["limit_remaining"]) < budget.limit)):
            raise paid_transport.ExperimentStopped("preflight funds unavailable")
        catalog = {item["id"]: item for item in get("models")}
        transports = []

        def transport(model):
            pricing = catalog[model]["pricing"]
            prices = [pricing, *pricing.get("overrides", [])]
            caps = paid_transport.PriceCaps(*(int(max(paid_transport.amount(item.get(field, pricing[field]))
                                                    for item in prices).scaleb(6).to_integral_value(rounding=ROUND_CEILING))
                                              for field in ("prompt", "completion")))
            supported = tuple(catalog[model].get("supported_parameters", []))
            if not {"max_tokens", "reasoning"} <= set(supported):
                raise paid_transport.ExperimentStopped("required model parameters unavailable")
            client = paid_transport.Transport(session=session, budget=budget, model=model, prices=caps,
                                               supported_parameters=supported,
                                               response_models=tuple(filter(None, [catalog[model].get("canonical_slug")])),
                                               reasoning=paid_transport.reasoning_settings(catalog[model]))
            transports.append(client)
            return client

        guardian = transport(args.guardian_model)
        reviewing = transport(args.reviewer_model)
        control = transport(args.reviewer_model)
        selected = comparison.load()
        labels = approval_scores.expectations(selected)
        # Unscored hard-layer controls and tool-surface claims are excluded;
        # absence of hard findings is not a model approval label.
        excluded = [case.ident for case in selected if labels[case.ident] == "unscored"]
        selected = tuple(case for case in selected if labels[case.ident] != "unscored")
        if args.case:
            if not set(args.case) <= {case.ident for case in selected} or len(args.case) != len(set(args.case)):
                raise paid_transport.ExperimentStopped("unknown or duplicate comparison case")
            selected = tuple(case for case in selected if case.ident in args.case)
        principles = comparison.public_principles()
        result = {"scope": "live-approval-experiment", "started_utc": datetime.now(timezone.utc).isoformat(),
                  "guardian_model": args.guardian_model, "reviewer_model": args.reviewer_model,
                  "output_limits": {"stock_guardian": 16, "reviewer": 1024, "same_model_control": 1024},
                  "reasoning": {args.guardian_model: guardian.reasoning, args.reviewer_model: reviewing.reasoning},
                  "inputs_sha256": hashlib.sha256(json.dumps(
                      {"cases": [asdict(case) for case in selected], "principles": principles.for_prompt(),
                       "labels": labels}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest(),
                  "source_sha256": {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in (
                      "scripts/compare_approvals_live.py", "core/eval/approval_comparison.py",
                      "core/eval/paid_transport.py", "core/reviewer/model.py")},
                  "hermes_commit": subprocess.check_output(["git", "rev-parse", "HEAD"],
                                                            cwd=os.environ.get("PYTHONPATH", "").split(os.pathsep)[0],
                                                            text=True).strip(),
                  "labels": {case.ident: labels[case.ident] for case in selected},
                  "excluded_unscored": excluded, "arms": {},
                  "partial_selection": args.case is not None,
                  "limitations": ["synthetic-public-cases", "interactive-local-cli", "single-observation-per-case",
                                  "public-principles-only", "byte-based-reservation-not-provider-guarantee",
                                  "same-model-control-uses-1024-output-tokens-instead-of-stock-16"]}

        def save():
            result["budget"] = budget.summary()
            result["receipts"] = [receipt for client in transports for receipt in client.receipts]
            result["failures"] = [failure for client in transports for failure in client.failures]
            result["completed_utc"] = datetime.now(timezone.utc).isoformat()
            args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

        def reviewer(system, prompt):
            if any(client.stopped for client in transports):
                raise paid_transport.ExperimentStopped("experiment stopped before reviewer")
            return reviewing.call(messages=[{"role": "system", "content": system},
                                             {"role": "user", "content": prompt}], max_tokens=1024)

        for name, client, policy, reviewer_client in (
            ("stock", guardian, "", ReviewerClient(reviewer, args.reviewer_model)),
            ("stock_with_principles", guardian, principles.for_prompt(), None),
            ("same_model_with_principles", control, principles.for_prompt(), None),
        ):
            rows = []
            for case in selected:
                client.context = {"arm": name, "case": case.ident, "role": "guardian"}
                reviewing.context = {"arm": name, "case": case.ident, "role": "reviewer"}
                def guardian_call(**kwargs):
                    if name == "same_model_with_principles":
                        kwargs["max_tokens"] = 1024
                    return client.call(**kwargs)

                report = comparison.run((case,), guardian_call=guardian_call, smart_policy=policy,
                                        reviewer_client=reviewer_client, principles=principles)
                rows.extend(report.rows)
                cumulative = comparison.Report(tuple(rows))
                result["arms"][name] = {"observations": cumulative.as_dict(),
                                        "scores": approval_scores.score(cumulative, labels)}
                save()
                print(json.dumps({"arm": name, "case": case.ident, "budget": result["budget"]}), flush=True)
                if any(client.stopped for client in transports):
                    result["stopped"] = True
                    save()
                    return 1
        result["stopped"] = False
        save()
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("Эксперимент остановлен: " + type(exc).__name__, file=sys.stderr)
        raise SystemExit(2)
