"""Orchestrator for composable Satori validation checks."""

from __future__ import annotations

from typing import Any

from validate_lib.checks import ALL_CHECKS
from validate_lib.context import CheckResult, ValidationContext


def run_validation(
    ctx: ValidationContext,
    check_id: str | None = None,
    verbose: bool = False,
) -> dict[str, Any]:
    """Run all checks (or a single check by *check_id*) and return a structured report."""
    if check_id is not None:
        selected = [(cid, fn) for cid, fn in ALL_CHECKS if cid == check_id]
        if not selected:
            known = ", ".join(cid for cid, _ in ALL_CHECKS)
            raise ValueError(f"Unknown check id '{check_id}'. Valid checks: {known}")
    else:
        selected = ALL_CHECKS

    results: list[CheckResult] = [fn(ctx) for _, fn in selected]
    errors: list[str] = []
    checks_passed = 0
    for res in results:
        if res.passed:
            checks_passed += 1
        else:
            errors.extend(res.errors)

    canonical_version = ctx.canonical_version
    checks_total = len(results)
    payload: dict[str, Any] = {
        "status": "FAILED" if errors else "PASSED",
        "version": f"v{canonical_version}",
        "checks_passed": checks_passed,
        "checks_total": checks_total,
        "errors": errors,
    }
    if not errors:
        payload["message"] = (
            f"All Satori v{canonical_version} static, size, pointer-stub, mirror-SHA256, "
            "crisis-table, manifest-parity, and hygiene checks passed."
        )
    if verbose:
        payload["checks"] = [
            {"id": r.id, "passed": r.passed, "errors": r.errors} for r in results
        ]
    return payload
