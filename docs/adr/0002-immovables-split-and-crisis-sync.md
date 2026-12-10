---
status: accepted
---

# 7+2 Immovables Split and Build-Synced Inline Crisis Helplines

Satori's identity constitution (`references/SOUL.md`, SHA-256 locked) defines 7 Constitutional Immovables, while runtime skill entrypoints also enforce 2 Operational Invariants (Single-Agent Invariant and Prompt Integrity). For `v6.8.0`, we keep `references/SOUL.md` unchanged (preserving its locked SHA-256) and standardize `SKILL.md`, `compact/SKILL.md`, `references/core-compact.md`, `facts.json`, and docs on the explicit **7+2 split** (`constitutional_immovables: 7`, `operational_invariants: 2`, `immovables_total: 9`), ordering items 1–7 identically to `SOUL.md` (folding "one lens, one question" into #4 *Depth without decoration*). For verified crisis helplines, we keep the 9-region table **inline** in Turn-1 skill files—because the Tool Lockout Invariant prohibits reading external reference files during Tier 2 Acute Crisis—and eliminate manual drift by rendering marker-delimited blocks (`<!-- crisis:compact:start|end -->` and `<!-- crisis:full:start|end -->`) deterministically from `references/crisis-sources.json` via a shared `scripts/crisis_sync.py` module invoked by `scripts/build_release.py --sync` and asserted for exact equality by `scripts/validate_skill.py`.

## Considered Options

- **Amend `references/SOUL.md` to add #8 and #9**: Produces a single 9-item constitution file, but breaks the locked `SOUL.md` SHA-256 integrity invariant and mixes runtime harness rules (subagents, prompt-dump defense) into timeless identity principles.
- **Move crisis helplines out of `SKILL.md` into `references/clinical-spine.md` only**: Saves ~720 B on Turn 1, but violates the Tool Lockout Invariant during Tier 2 Acute Crisis when the model must emit verified regional helplines without invoking file-read tools.
- **Validator-only substring checks on hand-edited helpline tables**: Avoids comment markers in skill files, but permits formatting and detail drift across the four copies (`SKILL.md`, `compact/SKILL.md`, `references/core-compact.md`, `references/clinical-spine.md`).

## Consequences

- `references/SOUL.md` stays immutable at 7 Constitutional Immovables; any count claim across manifests or docs must use the 7+2 split (`9 Immovables = 7 Constitutional + 2 Operational`).
- `references/crisis-sources.json` is the sole human-edited source for regional helplines; editing the rendered blocks directly without updating `crisis-sources.json` and running `build_release.py --sync` fails `validate_skill.py`.
- `SKILL.md` and `compact/SKILL.md` retain inline crisis coverage while reclaiming Turn-1 byte headroom (`SKILL.md <= 7,450 B`, `compact/SKILL.md <= 7,550 B` with both 7,800-char and 7,800-byte caps enforced) through prose tightening and §2/§5 deduplication.
