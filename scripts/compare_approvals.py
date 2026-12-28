#!/usr/bin/env python3
"""Offline diagnostic; invoke with Hermes' interpreter and checkout on PYTHONPATH."""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import tempfile


def main() -> int:
    parser = argparse.ArgumentParser(description="Бесплатный стенд для сравнения подтверждений; без исполнения инструментов")
    parser.add_argument("--json", action="store_true", help="Санитизированный отчёт JSON")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    # Set the home BEFORE importing anything from Hermes or the plugin.
    # Never read a live profile, .env, allowlist, constitution or golden set.
    with tempfile.TemporaryDirectory(prefix="aegia-approval-probe-") as isolated:
        os.environ["HERMES_HOME"] = isolated
        for name in tuple(os.environ):
            if name.startswith("HERMES_") and name != "HERMES_HOME":
                os.environ.pop(name)
        logging.disable(logging.CRITICAL)
        spec = importlib.util.spec_from_file_location("aegia_probe", root / "__init__.py",
                                                     submodule_search_locations=[str(root)])
        package = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = package
        spec.loader.exec_module(package)
        from aegia_probe.core.eval import approval_comparison

        report = approval_comparison.run(approval_comparison.load())
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2) if args.json else report.render())
        # This is not a passing acceptance run while model observations are absent.
        return 0 if report.observations_complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
