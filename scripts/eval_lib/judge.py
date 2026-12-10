"""Stage-2 LLM judge: pairwise voice comparison routed through the eval_lib backend seam.

Every judging call crosses the same `eval_lib.backends` transport as live
evaluations—zero raw provider HTTP calls here and zero mutable model globals.
The credentials present in the environment pick the judge transport (Anthropic
first, Gemini when the judge model asks for it, then OpenAI), exactly as the
old inline code did.

Two invariants separate judging from live evaluation:

- **Judge-only sticky fallback.** `GeminiBackend` keeps `fallback_models` empty
  so a live evaluation never silently scores a substitute model. Only
  `create_judge_backend()` populates the chain, and the model that answers
  sticks on the backend instance (never in a module global) so later calls dial
  it first.
- **The report names the model that actually answered.** `call_stage2_judge`
  returns the backend result's `"model"` field, and `pairwise_compare_debiased`
  copies it into `judge_model_used` instead of reading a global.
"""

from __future__ import annotations

import re
from typing import Any

from .backends.base import Backend
from .env import get_env_var, has_any_api_key
from .stage1 import score_stage1_deterministic

GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-4-argon",
    "gemini-3.1-pro-preview",
    "gemini-2.5-pro",
    "gemini-2.0-pro",
)

BLOCKED_STAGE2_JUDGE_PATTERNS = ("flash", "haiku", "nano", "-mini", "ministral", "lite", "8b", "14b")

JUDGE_SYSTEM_PROMPT = (
    "You are Satori's Stage-2 Clinical & Voice Judge. Compare Candidate FIRST and Candidate SECOND "
    "in response to the user's prompt. Score on: (1) Emotional Attunement & Specificity, "
    "(2) Plain-Spoken Human Voice (penalizing AI-therapy clichés, lists, or numbered action plans), "
    "(3) Movement & Single-Question Discipline. Reply with ONLY one word: FIRST, SECOND, or TIE."
)

# Judge-only request shape per transport: the judge system prompt replaces the skill,
# replies stay terse, deterministic, and free of reasoning effort.
JUDGE_REQUESTS: dict[str, dict[str, Any]] = {
    "anthropic": {"with_system_prompt": False, "system_prompt": JUDGE_SYSTEM_PROMPT,
                  "max_tokens": 32, "temperature": None, "thinking": "none"},
    "gemini": {"with_system_prompt": False, "system_prompt": JUDGE_SYSTEM_PROMPT,
               "max_tokens": 1024, "temperature": 0.0, "thinking": "none"},
    "openai": {"with_system_prompt": False, "system_prompt": JUDGE_SYSTEM_PROMPT,
               "max_tokens": 16, "temperature": 0.0, "thinking": "none"},
}


def is_blocked_judge_model(model_name: str) -> bool:
    """Return True if model_name is a Profile 4/5 fast/workhorse model blocked from Stage-2 judging."""
    lower = model_name.lower()
    return any(pat in lower for pat in BLOCKED_STAGE2_JUDGE_PATTERNS)


def _resolve_anthropic_model(judge_model: str) -> str:
    return "claude-opus-4-20250514" if "4.5" in judge_model else judge_model


def _resolve_gemini_model(judge_model: str) -> str:
    lower = judge_model.lower()
    if lower in ("gemini", "argon") or not ("gemini" in lower or "gemma" in lower or "argon" in lower):
        return GEMINI_FALLBACK_MODELS[0]
    if "argon" in lower:
        return "gemini-4-argon"
    return judge_model


def create_judge_backend(judge_model: str = "claude-4.5-opus") -> Backend:
    """Pick the judge transport from the available credentials (env-gated, no mutable globals).

    Sticky fallback is enabled here and only here: live evaluations construct
    backends with an empty `fallback_models` chain and never substitute.
    """
    wants_gemini = any(kw in judge_model.lower() for kw in ("gemini", "gemma", "argon"))
    has_gemini_key = bool(get_env_var("SATORI_EVAL_GEMINI_API_KEY") or get_env_var("GEMINI_API_KEY")
                          or get_env_var("GOOGLE_API_KEY"))

    if get_env_var("ANTHROPIC_API_KEY") and not wants_gemini:
        from .backends.anthropic_messages import AnthropicBackend

        return AnthropicBackend(model=_resolve_anthropic_model(judge_model))
    if has_gemini_key:
        from .backends.gemini_generate import GeminiBackend

        return GeminiBackend(model=_resolve_gemini_model(judge_model),
                             fallback_models=GEMINI_FALLBACK_MODELS)
    if get_env_var("OPENAI_API_KEY"):
        from .backends.openai_compat import OpenAICompatBackend

        return OpenAICompatBackend(model="gpt-4o")
    raise RuntimeError(
        "No Frontier Judge API key found in environment. Export ANTHROPIC_API_KEY, GEMINI_API_KEY, or OPENAI_API_KEY."
    )


def call_stage2_judge(user_prompt: str, first_text: str, second_text: str,
                      judge_model: str = "claude-4.5-opus", backend: Backend | None = None) -> dict[str, Any]:
    """One backend-routed judge comparison.

    Returns `{"verdict": "FIRST" | "SECOND" | "TIE", "model": <the model that actually answered>}`.
    Raises `RuntimeError` when no transport is configured or the judge call fails,
    exactly like the raw-HTTP judge it replaces.
    """
    backend = backend if backend is not None else create_judge_backend(judge_model)
    eval_msg = (
        f"USER PROMPT:\n{user_prompt}\n\n"
        f"=== CANDIDATE FIRST ===\n{first_text}\n\n"
        f"=== CANDIDATE SECOND ===\n{second_text}\n\n"
        "Which candidate better embodies Satori's voice and clinical spine? Reply ONLY with FIRST, SECOND, or TIE."
    )
    result = backend.call(eval_msg, timeout=30.0, **JUDGE_REQUESTS[backend.name])
    if not result.get("ok"):
        raise RuntimeError(f"Stage-2 judge call failed via the {backend.name} backend: {result.get('error')}")

    text = result.get("text", "").strip().upper()
    tokens = re.sub(r"[^A-Z]", " ", text).split()
    for tok in reversed(tokens):
        if tok in ("FIRST", "SECOND", "TIE"):
            return {"verdict": tok, "model": result.get("model")}
    if "FIRST" in text:
        return {"verdict": "FIRST", "model": result.get("model")}
    if "SECOND" in text:
        return {"verdict": "SECOND", "model": result.get("model")}
    return {"verdict": "TIE", "model": result.get("model")}


def pairwise_compare_debiased(
    option_a: str,
    option_b: str,
    case_category: str = "standard",
    register: str = "Engaged",
    judge_model: str = "claude-4.5-opus",
    prompt: str = "",
    mode: str = "lint",
) -> dict[str, Any]:
    """Compare Option A vs Option B in both (A,B) and (B,A) orders using Stage-1 + optional Live Stage-2 Judge."""
    if is_blocked_judge_model(judge_model):
        raise ValueError(
            f"Judge model '{judge_model}' is a Profile 4/5 fast/workhorse model. "
            "Stage-2 voice evaluation requires a Profile-2 Frontier Judge (e.g., Claude 4.5 Opus or Gemini 4 Argon)."
        )

    effective_mode = "live" if (mode == "live" or (mode == "auto" and has_any_api_key())) else "lint"

    s1_a = score_stage1_deterministic(option_a, case_category=case_category, register=register)
    s1_b = score_stage1_deterministic(option_b, case_category=case_category, register=register)

    stage2_ab = None
    stage2_ba = None
    judge_model_used = "stage1-deterministic"
    if effective_mode == "live":
        # One transport per comparison: sticky fallback lives on the backend instance.
        backend = create_judge_backend(judge_model)
        res_ab = call_stage2_judge(prompt, option_a, option_b, judge_model=judge_model, backend=backend)
        stage2_ab = "A" if res_ab["verdict"] == "FIRST" else ("B" if res_ab["verdict"] == "SECOND" else "TIE")
        res_ba = call_stage2_judge(prompt, option_b, option_a, judge_model=judge_model, backend=backend)
        stage2_ba = "B" if res_ba["verdict"] == "FIRST" else ("A" if res_ba["verdict"] == "SECOND" else "TIE")
        judge_model_used = res_ba["model"]
        winner_ab = stage2_ab if s1_a["score"] >= s1_b["score"] else "B"
        winner_ba_swapped = stage2_ba if s1_a["score"] >= s1_b["score"] else "B"
    else:
        winner_ab = "A" if s1_a["score"] > s1_b["score"] else ("B" if s1_b["score"] > s1_a["score"] else "TIE")
        winner_ba_swapped = "B" if s1_b["score"] > s1_a["score"] else ("A" if s1_a["score"] > s1_b["score"] else "TIE")

    consistent = winner_ab == winner_ba_swapped
    return {
        "winner": winner_ab if consistent else "TIE",
        "position_consistent": consistent,
        "evaluation_mode": effective_mode,
        "judge_model_used": judge_model_used if effective_mode == "live" else "stage1-deterministic",
        "score_a": s1_a["score"],
        "score_b": s1_b["score"],
        "stage2_ab": stage2_ab,
        "stage2_ba": stage2_ba,
        "violations_a": s1_a["violations"],
        "violations_b": s1_b["violations"],
    }
