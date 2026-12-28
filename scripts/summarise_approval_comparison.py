#!/usr/bin/env python3
"""Derive a coverage-checked cohort from completed public experiment reports."""

import argparse
from decimal import Decimal
import hashlib
import importlib.util
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description="Сводка завершённых экспериментов, без вызовов модели")
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--prior-held-usd", default="0")
    parser.add_argument("--ceiling-usd", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("aegia_summary", root / "__init__.py", submodule_search_locations=[str(root)])
    package = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = package
    spec.loader.exec_module(package)
    from aegia_summary.core import costs
    from aegia_summary.core.eval import approval_comparison as comparison, approval_scores, paid_transport

    labels = approval_scores.expectations(comparison.load())
    sources = [json.loads(path.read_text(encoding="utf-8")) for path in args.reports]
    result = approval_scores.merge(sources, labels)
    result["source_sha256"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in args.reports}
    result["label_note"] = ("Four original hard-layer controls are unscored; "
                            "four new explicit-consent controls were measured separately.")
    held, ceiling = paid_transport.amount(args.prior_held_usd), paid_transport.amount(args.ceiling_usd)
    total = costs.total((Decimal(result["billing"]["actual_usd"]), held))
    if total > ceiling:
        raise ValueError("cohort plus prior reservations exceeds ceiling")
    result["billing"].update(prior_unresolved_reserved_usd=str(held), actual_plus_unresolved_usd=str(total),
                             announced_task_ceiling_usd=str(ceiling))
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
