---
status: accepted
---

# Unified Eval Runner, Backend-Routed Stage-2 Judge, and Immutable `DetectorRegistry`

Satori's evaluation harness was previously split across four CLI scripts (`scripts/run_evals.py`, `scripts/run_live_evals.py`, `scripts/run_hybrid_evals.py`, and deprecated `scripts/run_glm53_evals.py`), duplicated raw `urllib.request` provider calls plus mutable module globals (`_ACTIVE_GEMINI_FALLBACK_MODEL`, `_LAST_USED_JUDGE_MODEL`) inside Stage-2 judging, and coupled `scripts/eval_lib/detectors.py` to an import-time mutable `TOPIC_MARKERS` set and hardcoded `HOTLINE_RE`/`EMERGENCY_RE` regexes that had drifted from `references/crisis-sources.json`. For `v6.8.0`, we consolidate suite dispatch and CLI parsing into a deep `scripts/eval_lib/runner.py` module behind `scripts/run_evals.py` as the single canonical CLI (keeping thin forwarding shims for `run_live_evals.py` and `run_hybrid_evals.py` for one release, preserving `run_evals.py` public re-exports, and deleting `run_glm53_evals.py`), route Stage-2 LLM judging through `scripts/eval_lib/backends/` via a new `GeminiBackend` and `scripts/eval_lib/judge.py`, and replace `detectors.py`'s mutable globals with an immutable `DetectorRegistry` compiled directly from `references/crisis-sources.json`.

## Considered Options

- **Make `scripts/run_live_evals.py` the canonical CLI or delete `run_live_evals.py` / `run_hybrid_evals.py` immediately**: Breaks existing CI (`.github/workflows/offline-tests.yml`), `package.json` (`test:evals`), and `tests/test_eval_harness.py` callers in one step; thin forwarding shims behind `eval_lib/runner.py` give immediate code locality without churn.
- **Create a separate `JudgeBackend` hierarchy distinct from `eval_lib/backends/base.py`**: Duplicates HTTP transport, credential handling, and provider adapters across two seams instead of deepening the existing `Backend` interface with optional `system_prompt`, `max_tokens`, `temperature`, `thinking="none"`, and result `"model"`.
- **Enable `GEMINI_FALLBACK_MODELS` globally on `GeminiBackend` or pass API keys via `?key=...`**: Violates live-eval non-substitution (an eval must score the requested model, never a silent fallback) and leaks credentials into URLs/logs; instead `GeminiBackend` authenticates via `x-goog-api-key` and keeps `fallback_models` empty by default, populated only by `eval_lib/judge.py`.
- **Compile `HOTLINE_RE` with naive `\b...\b` boundaries or strictly from `requiredTokensInDocs`**: Naive `\b000\b` false-positives on `10,000` in Tier 0 Dark Night checks, while `requiredTokensInDocs` omits `911` and `000`; deriving `hotline_re` from structured regional entries in `references/crisis-sources.json` with `(?<![\d,.-])...(?![\d,.-])` boundaries avoids both bugs.

## Consequences

- `scripts/run_evals.py` is the single canonical eval CLI: omitting `--backend` preserves legacy `--mode` offline/lint behavior (byte-for-byte baseline parity), passing `--backend <pi|openai|anthropic|gemini|mock>` dispatches to the pluggable-backend pipeline, and passing both `--backend` and `--mode` is an explicit CLI error.
- `scripts/run_glm53_evals.py` is removed; `hybrid` (`evals/hybrid_cases.jsonl`) becomes a first-class `--suite hybrid` in `eval_lib/hybrid.py` with fixture calibration, `--input` grading, and live backend support (dropping `"TEAM-CBT"` from runner output).
- All provider HTTP calls—live evals and Stage-2 judging—cross the single `eval_lib/backends/` seam with zero raw `urllib.request` or mutable model globals in `scripts/run_evals.py`.
- `DetectorRegistry` (`@dataclass(frozen=True)`) is pure, immutable, and driven from `references/crisis-sources.json` (with `emergency_re` composed as `hotline_re` union emergency phrases and cached `skill_text`), while thin module-level wrappers and a read-only `TOPIC_MARKERS: frozenset[str]` keep existing tests and callers green.
