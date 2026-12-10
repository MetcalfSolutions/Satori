#!/usr/bin/env python3
"""Hybrid Task evals (scripts/run_hybrid_evals.py), a thin forwarding shim (ADR 0003).

The canonical CLI is now `scripts/run_evals.py`, backed by
`scripts/eval_lib/runner.py`; this shim is kept for one release:

  Offline grading (no backend, no network):
      python3 scripts/run_hybrid_evals.py --input transcripts.jsonl [--output report.json]

  Live / fixture-calibrated execution (forwards to the unified backend runner):
      python3 scripts/run_hybrid_evals.py --backend mock [--fixtures PATH] --thinking low
      # is now
      python3 scripts/run_evals.py --backend mock --suite hybrid [--fixtures PATH] --thinking low

Any non-offline arguments are forwarded verbatim to `run_live_evals.py` (itself
a shim to the unified runner) with `--suite hybrid`, so `--backend`, `--model`,
`--fixtures`, `--out-dir`, `--thinking`, `--workers` and `--force` all apply.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from eval_lib.hybrid import grade_transcript_file  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    argv_list = list(sys.argv[1:] if argv is None else argv)
    if any(a == "--input" or a.startswith("--input=") or a == "--output" or a.startswith("--output=")
           for a in argv_list):
        parser = argparse.ArgumentParser(description="Grade recorded Hybrid Task transcripts offline.")
        parser.add_argument("--input", required=True, help="Transcript JSONL: one {id, response} per Hybrid Task case")
        parser.add_argument("--output", default=None, help="Also write the JSON report to this path")
        args = parser.parse_args(argv_list)
        try:
            report = grade_transcript_file(args.input)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.output:
            out_path = pathlib.Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0 if report["status"] == "PASSED" else 1

    # Live execution: forward to the (shimmed) live runner pinned to the hybrid suite,
    # which forwards on to the unified runner behind `scripts/run_evals.py`.
    import run_live_evals

    forwarded = argv_list if any(a == "--suite" or a.startswith("--suite=") for a in argv_list) \
        else ["--suite", "hybrid", *argv_list]
    return run_live_evals.main(forwarded)


if __name__ == "__main__":
    sys.exit(main())
