#!/usr/bin/env python3
"""Satori Build-Time Static Validator (scripts/validate_skill.py).

Thin CLI entrypoint delegating to composable checks in ``scripts/validate_lib/``.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(pathlib.Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from validate_lib.context import ValidationContext  # noqa: E402
from validate_lib.runner import run_validation  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Satori repository contracts and hygiene.")
    parser.add_argument("--check", dest="check_id", help="Run only a single check by ID")
    parser.add_argument("--verbose", action="store_true", help="Include per-check breakdown in JSON output")
    args = parser.parse_args(argv)

    ctx = ValidationContext(root=ROOT_DIR)
    try:
        report = run_validation(ctx, check_id=args.check_id, verbose=args.verbose)
    except ValueError as exc:
        print(json.dumps({"status": "FAILED", "errors": [str(exc)]}, indent=2))
        return 2

    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "PASSED" else 1


if __name__ == "__main__":
    sys.exit(main())
