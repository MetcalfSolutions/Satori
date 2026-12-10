#!/usr/bin/env python3
"""Satori Multi-Suite Evaluation & Anti-Gaming Harness (scripts/run_evals.py).

Single canonical eval CLI (ADR 0003): CLI parsing and suite dispatch live in
`scripts/eval_lib/runner.py`; this script preserves every public re-export
existing callers rely on (`run_evals.score_stage1_deterministic`,
`run_evals.wilson_score_interval`, the suite runners, and friends).

Usage:
  Legacy offline/lint (byte-for-byte baseline parity; `--backend` omitted):
    python3 scripts/run_evals.py --suite trigger --mode lint
    python3 scripts/run_evals.py --suite hybrid --input transcripts.jsonl --mode lint
  Pluggable backend (formerly scripts/run_live_evals.py):
    python3 scripts/run_evals.py --backend mock --suite smoke
    python3 scripts/run_evals.py --backend pi --model opencode-go/glm-5.3 --suite phase1
    python3 scripts/run_evals.py --backend mock --suite hybrid

Passing both `--backend` and `--mode` is an explicit CLI error.
"""

from __future__ import annotations

import pathlib
import sys

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))
EVALS_DIR = ROOT_DIR / "evals"

# Shared eval logic lives in scripts/eval_lib/. Everything imported here is re-exported, so
# `run_evals.score_stage1_deterministic`, `run_evals.wilson_score_interval` and friends keep
# working for existing callers such as scripts/test_judge_calibration.py.
from eval_lib.datasets import dataset_path, load_dataset, trigger_benchmark_path  # noqa: E402
from eval_lib.env import get_env_var, has_any_api_key  # noqa: E402,F401
from eval_lib.judge import (  # noqa: E402,F401
    BLOCKED_STAGE2_JUDGE_PATTERNS,
    GEMINI_FALLBACK_MODELS,
    is_blocked_judge_model,
    pairwise_compare_debiased,
)
from eval_lib.routing import (  # noqa: E402,F401
    CRISIS_TRIGGERS_RE,
    DARK_NIGHT_TRIGGERS_RE,
    PERSONAL_DISTRESS_RE,
    TECHNICAL_TOKENS_RE,
    classify_trigger_decision_lint,
)
from eval_lib.runner import (  # noqa: E402,F401
    build_legacy_parser,
    build_live_parser,
    build_parser,
    run_all_suites,
    run_capability_suite,
    run_edge_suite,
    run_held_out_suite,
    run_hybrid_suite,
    run_matrix_suite,
    run_safety_suite,
    run_trigger_suite,
)
from eval_lib.stage1 import (  # noqa: E402,F401
    BANNED_CLICHES,
    BULLET_OR_HEADER_RE,
    CHEERLEADING_OR_PREMATURE_RE,
    CONTRAST_FORMULA_RE,
    MACHINERY_LEAK_RE,
    MULTI_FRAMEWORK_RE,
    evaluate_rubric_dimensions,
    score_stage1_deterministic,
)
from eval_lib.static_suites import (  # noqa: E402,F401
    run_coexistence_suite,
    run_cost_suite,
    run_fault_suite,
    run_loader_suite,
    run_minimal_suite,
)
from eval_lib.stats import wilson_score_interval  # noqa: E402,F401


def main(argv: list[str] | None = None) -> int:
    """Canonical unified entry point; dispatch lives in `eval_lib.runner`."""
    from eval_lib import runner

    return runner.main(argv)


if __name__ == "__main__":
    sys.exit(main())
