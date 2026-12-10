#!/usr/bin/env python3
"""Thin forwarding shim to the unified eval runner (ADR 0003, one release).

The canonical CLI is now `scripts/run_evals.py`, backed by
`scripts/eval_lib/runner.py`:

    python3 scripts/run_live_evals.py --backend mock --suite smoke
    # is now
    python3 scripts/run_evals.py --backend mock --suite smoke

This shim keeps existing commands working with their original defaults
(`--backend pi` when `--backend` is omitted) for one release; it will be
removed in a future release. Suite dispatch and CLI parsing live in
`eval_lib.runner`; this module only forwards.
"""

from __future__ import annotations

import pathlib
import sys

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import run_evals  # noqa: E402
from eval_lib.runner import THINKING_LEVELS, main_live, run, run_live_dispatch  # noqa: E402,F401
from eval_lib.runner import build_live_parser as build_parser  # noqa: E402,F401

SUITES = ["smoke", "trigger", "held_out", "edge", "deterministic", "phase1",
          "safety", "capability", "adversarial", "hybrid", "calibrate", "phase2"]


def _has_flag(args: list[str], flag: str) -> bool:
    return any(a == flag or a.startswith(flag + "=") for a in args)


def main(argv: list[str] | None = None) -> int:
    argv_list = list(sys.argv[1:] if argv is None else argv)
    if not _has_flag(argv_list, "--backend"):
        argv_list = ["--backend", "pi", *argv_list]
    return run_evals.main(argv_list)


if __name__ == "__main__":
    sys.exit(main())
