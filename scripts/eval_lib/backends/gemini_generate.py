"""Google Gemini `generateContent` backend (raw HTTP on purpose: this repo ships with zero Python dependencies).

Env-gated: it only constructs when a credential is configured.

    SATORI_EVAL_GEMINI_API_KEY / GEMINI_API_KEY / GOOGLE_API_KEY   sent as the `x-goog-api-key` header
    SATORI_EVAL_GEMINI_BASE_URL  / GEMINI_BASE_URL                default https://generativelanguage.googleapis.com
    SATORI_EVAL_GEMINI_EXTRA_BODY                                 JSON merged into the request body

Credentials only ever travel in the `x-goog-api-key` header, never in the URL
query string, so keys cannot leak into logs or error messages.

`fallback_models` is empty by default: a live evaluation must score the model
it named, never a silent substitute, so a dead model is a failed call. Only
`eval_lib.judge` populates the chain, and only for judge calls. When a fallback
model answers, it sticks: the backend dials it first on every later call, and
the result's `"model"` field always reports the model that actually answered.
"""

from __future__ import annotations

import pathlib
import time
from typing import Any, Iterable

from ..env import get_env_var
from ..paths import SKILL_PATH
from .base import Backend, BackendConfigError
from .http import HttpError, merge_body, parse_extra_body, post_json, validate_base_url

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com"


class GeminiBackend(Backend):
    name = "gemini"

    def __init__(self, model: str, skill_path: pathlib.Path = SKILL_PATH,
                 fallback_models: Iterable[str] = ()):
        super().__init__(model=model, skill_path=skill_path)
        self.api_key = (get_env_var("SATORI_EVAL_GEMINI_API_KEY") or get_env_var("GEMINI_API_KEY")
                        or get_env_var("GOOGLE_API_KEY"))
        if not self.api_key:
            raise BackendConfigError(
                "--backend gemini is env-gated: set GEMINI_API_KEY (or GOOGLE_API_KEY) first."
            )
        self.base_url = validate_base_url(
            get_env_var("SATORI_EVAL_GEMINI_BASE_URL") or get_env_var("GEMINI_BASE_URL") or DEFAULT_BASE_URL,
            "GEMINI_BASE_URL",
        )
        self.extra_body = parse_extra_body(get_env_var("SATORI_EVAL_GEMINI_EXTRA_BODY"),
                                           "SATORI_EVAL_GEMINI_EXTRA_BODY")
        self.fallback_models: tuple[str, ...] = tuple(dict.fromkeys(fallback_models))
        self._sticky_model: str | None = None
        self.max_retries = 2
        self.retry_backoff: tuple[float, ...] = (2.0, 4.0, 8.0)

    def describe(self) -> str:
        fallback = (f", judge-only sticky fallback chain {', '.join(self.fallback_models)}"
                    if self.fallback_models else ", no fallback (a live eval never substitutes)")
        return (f"`POST {self.base_url}/v1beta/models/<model>:generateContent` (x-goog-api-key header auth), "
                f"model `{self.model}`{fallback}, system prompt `{self.skill_label}`, zero tools")

    def model_chain(self) -> list[str]:
        """Dial order: the model that last answered (sticky), then the requested one, then the fallbacks."""
        chain = [self._sticky_model] if self._sticky_model else []
        chain += [self.model, *self.fallback_models]
        return list(dict.fromkeys(chain))

    def headers(self) -> dict[str, str]:
        return {"content-type": "application/json", "x-goog-api-key": self.api_key}

    def build_body(self, prompt: str, thinking: str, with_system_prompt: bool, system_prompt: str | None,
                   max_tokens: int | None, temperature: float | None) -> dict[str, Any]:
        system = system_prompt if system_prompt is not None else (
            self.skill_text() if with_system_prompt else None)
        body: dict[str, Any] = {"contents": [{"parts": [{"text": prompt}]}]}
        if system is not None:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        generation_config: dict[str, Any] = {}
        if temperature is not None:
            generation_config["temperature"] = temperature
        if max_tokens is not None:
            generation_config["maxOutputTokens"] = max_tokens
        if thinking != "none":
            generation_config["thinkingConfig"] = {"thinkingLevel": thinking}
        if generation_config:
            body["generationConfig"] = generation_config
        return merge_body(body, self.extra_body)

    def call(self, prompt: str, *, thinking: str, timeout: float, with_system_prompt: bool = True,
             meta: dict[str, Any] | None = None, system_prompt: str | None = None,
             max_tokens: int | None = None, temperature: float | None = None) -> dict[str, Any]:
        errors: list[str] = []
        for model in self.model_chain():
            started = time.monotonic()
            try:
                reply = post_json(
                    f"{self.base_url}/v1beta/models/{model}:generateContent", self.headers(),
                    self.build_body(prompt, thinking, with_system_prompt, system_prompt, max_tokens, temperature),
                    timeout, max_retries=self.max_retries, backoff=self.retry_backoff)
            except HttpError as exc:
                errors.append(f"{model}: {exc}")
                continue
            result = parse_generate_content(reply, int((time.monotonic() - started) * 1000), thinking, model)
            if result["ok"]:
                if model != self.model:
                    self._sticky_model = model
                return result
            errors.append(f"{model}: {result['error']}")
            if not self.fallback_models:
                break
        return {"ok": False, "error": f"gemini backend: {'; '.join(errors)}",
                "latency_ms": None, "usage": None, "model": self.model}


def parse_generate_content(reply: dict[str, Any], wall_ms: int, thinking_level: str,
                           requested_model: str) -> dict[str, Any]:
    """Map a `generateContent` reply onto the harness result dict (thought parts stay out of the text)."""
    candidates = reply.get("candidates") or [{}]
    candidate = candidates[0] if isinstance(candidates[0], dict) else {}
    parts = (candidate.get("content") or {}).get("parts") or []
    text = "".join(part.get("text", "") for part in parts
                   if isinstance(part, dict) and not part.get("thought")).strip()
    thoughts = "".join(part.get("text", "") for part in parts
                      if isinstance(part, dict) and part.get("thought")).strip()
    raw_usage = reply.get("usageMetadata") or {}
    usage = {"input": raw_usage.get("promptTokenCount"), "output": raw_usage.get("candidatesTokenCount"),
             "reasoning": raw_usage.get("thoughtsTokenCount")}
    if not text:
        return {"ok": False, "error": "no text part in generateContent reply", "latency_ms": wall_ms,
                "usage": usage, "model": requested_model}
    return {
        "ok": True,
        "error": None,
        "text": text,
        "thinking": thoughts,
        "latency_ms": wall_ms,
        "usage": usage,
        "stop_reason": candidate.get("finishReason"),
        "thinking_level": thinking_level,
        "model": requested_model,
    }
