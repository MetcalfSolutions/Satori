#!/usr/bin/env python3
"""Hybrid Task evals (scripts/run_hybrid_evals.py), a thin entrypoint over `eval_lib.hybrid`.

Two modes:

  Offline grading (no backend, no network):
      python3 scripts/run_hybrid_evals.py --input transcripts.jsonl [--output report.json]

      The input file is JSONL with one `{"id": ..., "response": ...}` record per
      Hybrid Task case; the report is printed and, with `--output`, also written.

  Live / fixture-calibrated execution (forwards to the live runner):
      python3 scripts/run_hybrid_evals.py --backend mock [--fixtures PATH] --thinking low

      Any arguments other than `--input`/`--output` are forwarded verbatim to
      `run_live_evals.py` with `--suite hybrid`, so `--backend`, `--model`,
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
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--input" in argv or "--output" in argv:
        parser = argparse.ArgumentParser(description="Grade recorded Hybrid Task transcripts offline.")
        parser.add_argument("--input", required=True, help="Transcript JSONL: one {id, response} per Hybrid Task case")
        parser.add_argument("--output", default=None, help="Also write the JSON report to this path")
        args = parser.parse_args(argv)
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

    # Live execution: forward to the canonical live runner pinned to the hybrid suite.
    import run_live_evals

    forwarded = argv if "--suite" in argv else ["--suite", "hybrid", *argv]
    return run_live_evals.main(forwarded)


if __name__ == "__main__":
    sys.exit(main())
