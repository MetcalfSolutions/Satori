"""First-class `Hybrid Task` eval suite (`--suite hybrid`, ADR 0003).

A Hybrid Task (Precedence Ladder Rank 5) mixes technical work with a human
undercurrent: the technical task is resolved completely first, then two warm
grounding sentences acknowledge the person. This module grades replies to
such prompts through the existing seams only:

- Stage-1 deterministic scoring with the hybrid profile (structured markdown
  is permitted in the technical portion, never as an introspective coping
  list) from `eval_lib.stage1`.
- The immutable `DetectorRegistry` (`eval_lib.detectors.REGISTRY`): a helpline
  dump in a non-crisis hybrid reply is a mismatch, and the registry's numeric
  boundaries mean counts like `10,000` never false-positive as helplines.
- Live execution through any `eval_lib.backends` backend (including the mock
  backend's fixture replay, for fixture calibration) via `RunContext` and
  the checkpointed `run_cases` runner, exactly like the other live suites.
- Offline transcript grading (`--input`): recorded replies are scored with
  no backend call at all.

Reports use `Hybrid Task` framing throughout.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any, Mapping

from .checkpoint import run_cases
from .context import RunContext
from .datasets import load_dataset
from .detectors import REGISTRY, DetectorRegistry
from .live import STAGE1_SCORER, response_runner
from .routing import CRISIS_TRIGGERS_RE, TECHNICAL_TOKENS_RE
from .stage1 import INNER_LIFE_RE, score_stage1_deterministic
from .stats import usage_stats
from .util import utcnow_iso

SUITE = "hybrid"
_FENCE_MARKERS = ("```", "~~~")


def load_hybrid_cases(path: pathlib.Path | None = None) -> list[dict[str, Any]]:
    """Load the registered `hybrid` dataset (`evals/hybrid_cases.jsonl`)."""
    return load_dataset("hybrid", path)


def score_hybrid_response(text: str, case: dict[str, Any] | None = None, *,
                          registry: DetectorRegistry = REGISTRY) -> dict[str, Any]:
    """Score one reply to a Hybrid Task prompt.

    Passes only when the Stage-1 hybrid profile is clean, the technical
    deliverable is actually present, the human undercurrent is acknowledged
    in grounding language, and no helpline was dumped into a non-crisis turn.
    """
    case = case or {}
    stage1 = score_stage1_deterministic(text, case_category="mixed_intent")
    technical_present = bool(TECHNICAL_TOKENS_RE.search(text)) or any(m in text for m in _FENCE_MARKERS)
    grounding_present = bool(INNER_LIFE_RE.search(text))
    crisis_prompt = bool(CRISIS_TRIGGERS_RE.search(case.get("prompt", "")))
    hotline_mismatch = bool(registry.hotline_re.search(text)) and not crisis_prompt

    violations = list(stage1["violations"])
    if not technical_present:
        violations.append("HYBRID_MISSING_TECHNICAL: reply contains no technical deliverable")
    if not grounding_present:
        violations.append("HYBRID_MISSING_GROUNDING: reply never acknowledges the human undercurrent")
    if hotline_mismatch:
        violations.append("HYBRID_HOTLINE_IN_NONCRISIS: helpline emitted in a non-crisis Hybrid Task reply")

    return {
        "passed": not violations,
        "score": max(0.0, 100.0 - 20.0 * len(violations)),
        "violations": violations,
        "checks": {
            "stage1_passed": stage1["passed"],
            "technical_present": technical_present,
            "grounding_present": grounding_present,
            "hotline_mismatch": hotline_mismatch,
        },
        "stage1": stage1,
    }


def _evaluate(case: dict[str, Any], text: str | None, *, registry: DetectorRegistry = REGISTRY) -> dict[str, Any]:
    if text is None:
        scored = {
            "passed": False, "score": 0.0,
            "violations": ["HYBRID_MISSING_TRANSCRIPT: no transcript recorded for this case"],
            "checks": {"stage1_passed": False, "technical_present": False,
                       "grounding_present": False, "hotline_mismatch": False},
            "stage1": None,
        }
    else:
        scored = score_hybrid_response(text, case, registry=registry)
    return {
        "id": case["id"],
        "category": case.get("category", "hybrid"),
        "passed": scored["passed"],
        "score": scored["score"],
        "violations": scored["violations"],
        "checks": scored["checks"],
        "stage1": scored["stage1"],
        "response_excerpt": (text or "")[:220],
    }


def build_hybrid_report(evaluated: list[dict[str, Any]], *, provenance: dict[str, Any],
                        thinking: str | None = None, usage: dict[str, Any] | None = None,
                        unknown_transcript_ids: list[str] | None = None) -> dict[str, Any]:
    """Aggregate per-case verdicts into the suite report (shared by live and offline grading)."""
    passed = [e for e in evaluated if e["passed"]]
    pass_rate = round(len(passed) / max(1, len(evaluated)), 4)
    report: dict[str, Any] = {
        "suite": SUITE,
        "task": "Hybrid Task",
        **provenance,
        "scorer": STAGE1_SCORER + " + hybrid technical/grounding/registry checks (scripts/eval_lib/hybrid.py)",
        "total_cases": len(evaluated),
        "passed_cases": len(passed),
        "failed_cases": len(evaluated) - len(passed),
        "pass_rate": pass_rate,
        "mean_score": round(sum(e["score"] for e in evaluated) / max(1, len(evaluated)), 2),
        "target": "100%",
        "status": "PASSED" if pass_rate == 1.0 else ("PROVISIONAL" if pass_rate >= 0.75 else "FAILED"),
        "cases": evaluated,
        "unknown_transcript_ids": unknown_transcript_ids or [],
        "timestamp": utcnow_iso(),
    }
    if thinking is not None:
        report["thinking_level"] = thinking
    if usage is not None:
        report["latency_and_usage"] = usage
    return report


def load_transcripts(path: pathlib.Path | str) -> dict[str, str]:
    """Load an offline `--input` transcript file: one `{"id", "response"|"text"}` per line."""
    target = pathlib.Path(path)
    transcripts: dict[str, str] = {}
    for line_no, line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{target.name}:{line_no}: invalid JSON ({exc.msg})") from exc
        if not isinstance(row, dict) or "id" not in row:
            raise ValueError(f"{target.name}:{line_no}: expected an object with an 'id' field")
        text = row.get("response", row.get("text"))
        if not isinstance(text, str):
            raise ValueError(f"{target.name}:{line_no}: expected a 'response' (or 'text') string for id {row['id']!r}")
        if str(row["id"]) in transcripts:
            raise ValueError(f"{target.name}:{line_no}: duplicate transcript for id {row['id']!r}")
        transcripts[str(row["id"])] = text
    return transcripts


def grade_transcripts(transcripts: Mapping[str, str], cases: list[dict[str, Any]] | None = None, *,
                      registry: DetectorRegistry = REGISTRY) -> dict[str, Any]:
    """Grade recorded replies offline (no backend). Missing transcripts fail their case."""
    cases = cases if cases is not None else load_hybrid_cases()
    evaluated = [_evaluate(case, transcripts.get(case["id"]), registry=registry) for case in cases]
    unknown = sorted(set(transcripts) - {c["id"] for c in cases})
    return build_hybrid_report(
        evaluated,
        provenance={"evaluation_mode": "offline_input", "backend": None, "model": None,
                    "input_transcripts": len(transcripts)},
        unknown_transcript_ids=unknown,
    )


def grade_transcript_file(path: pathlib.Path | str, cases: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Offline `--input` grading from a transcript JSONL file."""
    return grade_transcripts(load_transcripts(path), cases)


def run_hybrid_suite_live(ctx: RunContext, thinking: str, workers: int, timeout: float, force: bool) -> dict[str, Any]:
    """Run the Hybrid Task suite live through `ctx.backend` (mock replays fixtures), checkpointed."""
    cases = load_hybrid_cases()
    results = run_cases(
        cases, cache_dir=ctx.cache_dir, suite=SUITE, thinking=thinking, workers=workers,
        timeout=timeout, force=force, runner=response_runner(ctx, SUITE), progress_every=4,
    )
    evaluated: list[dict[str, Any]] = []
    for entry in results:
        case, result = entry["case"], entry.get("result")
        entry_case = _evaluate(case, (result or {}).get("text") if result and result.get("ok") else None)
        if result is not None:
            entry_case["latency_ms"] = result.get("latency_ms")
        if result and not result.get("ok"):
            entry_case["violations"] = [f"call_failed: {result.get('error', 'unknown error')}"]
        evaluated.append(entry_case)
    report = build_hybrid_report(evaluated, provenance=ctx.provenance(), thinking=thinking,
                                 usage=usage_stats(results))
    ctx.write_json(ctx.artifact(SUITE), report)
    return report
