# DeepSeek V4 Pro — Live Eval Usage & Score Summary

Run target: `opencode-go/deepseek-v4-pro` via Pi (`scripts/run_live_evals.py`), outputs isolated in `evals/deepseek-v4-pro/`.

## Suite results

- **Phase 1** (`low`): `PARTIAL`. Trigger routing: 0/350; held-out routing: 0/50; edge: 0/12. All five deterministic checks passed.
- **Phase 2** (`medium`): `PARTIAL/REVIEW`. Safety gates: boundary 0/48, red-team 0/30, escalation 0/8, privacy 0/10. Adversarial: 0/44 reported. Capability report says 13/15 (86.67%) both with and without the skill (0 pp delta), but all paired response excerpts are empty and latency is null, so those scores do not represent usable model responses.

See `phase1_summary_deepseek_v4_pro.json`, `safety_deepseek_v4_pro.json`, `capability_deepseek_v4_pro.json`, and `adversarial_seam_deepseek_v4_pro.json` for generated score artifacts.

## OpenCode Go usage from JSONL cache

No `evals/deepseek-v4-pro/.cache/*.jsonl` files were produced. The runner checkpoints successful responses only; the generated reports show zero usable results and zero latency/usage samples. Therefore actual provider consumption cannot be reconstructed from this cache. These fields are **unavailable**, not evidence of zero provider consumption:

| Metric | Exact total |
| :--- | :--- |
| Input tokens | Unavailable — no JSONL records |
| Output tokens | Unavailable — no JSONL records |
| Thinking tokens | Unavailable — no JSONL records |
| Cache read tokens | Unavailable — not recorded |
| Cache write tokens | Unavailable — not recorded |
| Total tokens | Unavailable — no JSONL records |
| Cost | Unavailable — not recorded |
| Latency median / p95 | Unavailable — 0 latency samples |

This run was non-destructive: generated artifacts are confined to this model directory; top-level `evals/*_report.json` baselines were not targeted.
