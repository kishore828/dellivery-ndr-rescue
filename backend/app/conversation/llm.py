"""Configurable LLM provider (Groq / Gemini / OpenAI-compatible / z-ai / none).

Design rules:
- The LLM NEVER executes actions or sees tools. It only returns schema-validated
  structured suggestions (`LlmSuggestion`); anything invalid is discarded and
  the deterministic engine handles the turn.
- Privacy boundary: ALL customer text and context are masked via
  `masking.mask_for_ai_with_check` BEFORE leaving the process. If reliable
  masking cannot be verified, the external LLM call is skipped completely.
- Failures, timeouts, or rate limits never crash the conversation: the caller
  gets None and falls back to the deterministic rules engine.
- Every call's token usage, latency_ms, and estimated cost_usd are recorded.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from ..config import settings
from ..safety import masking

log = logging.getLogger("ai.llm")


ALLOWED_INTENTS = {
    "reschedule", "address", "prepaid", "refusal", "not_ordered",
    "opt_out", "abusive", "off_topic", "discount", "human_handoff",
    "affirm", "deny", "clarify", "other",
}


class LlmSuggestion(BaseModel):
    """Validated structured output from the LLM (all fields optional/nullable)."""
    intent: str | None = Field(
        default=None,
        description="reschedule|address|prepaid|refusal|not_ordered|opt_out|"
                    "abusive|off_topic|discount|human_handoff|affirm|deny|clarify|other",
    )
    language: str | None = Field(default=None, description="en|hinglish|hi|ta")
    confidence: Literal["high", "medium", "low"] | None = Field(default="medium")
    needs_clarification: bool = Field(default=False)
    clarification_reason: str | None = Field(default=None, max_length=200)
    day_offset: int | None = Field(default=None, ge=0, le=10)
    slot: str | None = None
    pincode: str | None = None
    line1: str | None = None
    landmark: str | None = None
    confirm: bool | None = None
    reply: str | None = None


# Approximate USD per 1M tokens for supported models (updated for real cost tracking)
MODEL_PRICING_PER_M = {
    "qwen/qwen3.8-27b": (0.20, 0.60),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
    "openai/gpt-oss-20b": (0.10, 0.30),
    "openai/gpt-oss-120b": (0.30, 0.80),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-3.5-flash": (0.15, 0.60),
    "gemini-3.5-flash-lite": (0.075, 0.30),
    "glm-4-plus": (0.50, 1.50),
}


def estimate_cost(pt: int, ct: int, model: str = "") -> float:
    in_rate, out_rate = MODEL_PRICING_PER_M.get((model or "").strip(), (0.25, 0.75))
    return round((pt * in_rate + ct * out_rate) / 1_000_000, 6)


def _extract_json(text: str) -> dict | None:
    """Tolerant JSON extraction: strips code fences, think tags, and prose."""
    if not text:
        return None
    t = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.M).strip()
    try:
        data = json.loads(t)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
            return data if isinstance(data, dict) else None
        except Exception:
            return None
    return None


def _validate(data: dict | None) -> LlmSuggestion | None:
    if not data:
        return None
    try:
        s = LlmSuggestion(**{k: v for k, v in data.items()
                             if k in LlmSuggestion.model_fields})
    except ValidationError:
        return None
    if s.intent is not None and s.intent not in ALLOWED_INTENTS:
        s.intent = None
    if s.language is not None and s.language not in ("en", "hinglish", "hi", "ta"):
        s.language = None
    if s.slot is not None:
        s.slot = rules_normalize(s.slot)
    if s.pincode is not None:
        pin = str(s.pincode).strip()
        s.pincode = pin if re.fullmatch(r"\d{5,6}", pin) else None
    return s


def rules_normalize(slot: str | None) -> str | None:
    from . import rules
    return rules.normalize_slot(slot)


NLU_SYSTEM = (
    "You are an NLU module for an Indian e-commerce delivery assistant (Dellivery). "
    "The customer had a failed COD delivery (NDR). Customer PII has already been "
    "replaced with placeholders like [NAME], [PHONE], [FLAT], [ADDRESS], [LANDMARK], "
    "[CITY], [PINCODE]. NEVER ask for or invent PII. "
    "Handle negation carefully (e.g. 'do not cancel, deliver tomorrow' is reschedule, "
    "NOT refusal; 'I do not want any more messages' or 'stop messaging me' is opt_out). "
    "Handle corrections (last non-negated choice wins) and code-switching (en/hi/hinglish/ta). "
    "If the customer gives contradictory choices with 'or' without picking one, set "
    "needs_clarification=true and confidence='low'. "
    "Reply with ONLY a JSON object with keys: "
    "intent (reschedule|address|prepaid|refusal|not_ordered|opt_out|abusive|off_topic|"
    "discount|human_handoff|affirm|deny|clarify|other), "
    "language (en|hinglish|hi|ta), confidence (high|medium|low), "
    "needs_clarification (boolean), clarification_reason (short string or null), "
    "day_offset (0=today, 1=tomorrow, 2=day after tomorrow, else null), "
    "slot (morning|afternoon|evening|null), pincode (6 digits or null), "
    "line1 (null), landmark (null), confirm (true/false/null), reply (null). "
    "JSON only, no prose."
)


class LlmProvider:
    name = "none"
    model_name = ""

    def analyze(self, masked_message: str, context: dict) -> LlmSuggestion | None:
        return None

    def draft(self, system_hint: str, history_masked: list[dict]) -> str | None:
        return None

    def record_usage(
        self,
        conversation_id: str,
        prompt_tokens: int,
        completion_tokens: int,
        ok: bool,
        latency_ms: int = 0,
    ):
        from ..db import session_scope
        from .. import models

        model = getattr(self, "model_name", "")
        cost = estimate_cost(prompt_tokens, completion_tokens, model)
        try:
            with session_scope() as db:
                db.add(models.AiUsage(
                    conversation_id=conversation_id or "",
                    provider=self.name,
                    model=model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=cost,
                    ok=ok,
                    latency_ms=latency_ms,
                ))
        except Exception:
            log.warning("usage recording failed", exc_info=True)


def _sanitize_context(context: dict) -> dict:
    """Keep only safe non-PII routing fields for external LLM context."""
    allowed = {"reason", "state", "language", "has_pending_action", "pending_type",
               "clarify", "candidate_intents", "negated_signals"}
    out = {}
    for k, v in (context or {}).items():
        if k in allowed:
            out[k] = v
    return out


class ZaiCliProvider(LlmProvider):
    """Uses the local `z-ai` CLI (sandbox/dev environments)."""

    name = "zai"
    model_name = "glm-4-plus"

    def _call(self, system: str, user: str, conversation_id: str = "") -> str | None:
        t0 = time.perf_counter()
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            out_path = f.name
        try:
            cmd = ["z-ai", "chat", "-p", masking.mask_text_for_ai(user),
                   "-s", system, "-o", out_path]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
            lat = int((time.perf_counter() - t0) * 1000)
            if proc.returncode != 0:
                self.record_usage(conversation_id, 0, 0, ok=False, latency_ms=lat)
                return None
            data = json.load(open(out_path))
            usage = data.get("usage") or {}
            self.record_usage(
                conversation_id,
                int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0),
                ok=True,
                latency_ms=lat,
            )
            return (((data.get("choices") or [{}])[0].get("message") or {})
                    .get("content"))
        except Exception:
            lat = int((time.perf_counter() - t0) * 1000)
            self.record_usage(conversation_id, 0, 0, ok=False, latency_ms=lat)
            return None
        finally:
            try:
                os.unlink(out_path)
            except OSError:
                pass

    def analyze(self, masked_message: str, context: dict) -> LlmSuggestion | None:
        ctx = json.dumps(_sanitize_context(context), ensure_ascii=False)
        user = f"Conversation context: {ctx}\nCustomer message: {masked_message}"
        raw = self._call(NLU_SYSTEM, user, context.get("conversation_id", ""))
        return _validate(_extract_json(raw or ""))


class OpenAiCompatProvider(LlmProvider):
    """Any OpenAI-compatible chat API: Groq, Gemini (OpenAI-compat), Cerebras, OpenAI."""

    def __init__(
        self,
        name: str = "openai_compat",
        base_url: str | None = None,
        api_key: str | None = None,
        model_name: str | None = None,
        timeout: float = 8.0,
    ):
        self.name = name
        self.model_name = model_name or settings.llm_model or "qwen/qwen3.8-27b"
        self.base_url = (base_url or settings.llm_base_url or "").rstrip("/")
        self.api_key = api_key if api_key is not None else settings.llm_api_key
        self.timeout = timeout
        self._lock = threading.Lock()

    def _call(self, system: str, user: str, conversation_id: str = "") -> str | None:
        if not self.base_url or not self.api_key:
            return None
        # Final privacy gate: never transmit unmasked PII or secrets
        safe_user, is_safe = masking.mask_for_ai_with_check(user)
        if not is_safe:
            log.warning("llm_blocked_unsafe_pii conv=%s", (conversation_id or "")[:12])
            return None
        t0 = time.perf_counter()
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": "ndr-rescue/1.0",
        }
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": safe_user},
            ],
            "temperature": 0.0,
            "max_tokens": 350,
            "response_format": {"type": "json_object"},
        }
        try:
            resp = httpx.post(url, headers=headers, json=payload, timeout=self.timeout)
            if resp.status_code == 400:
                # Some endpoints reject response_format; retry once without it
                payload.pop("response_format", None)
                resp = httpx.post(url, headers=headers, json=payload, timeout=self.timeout)
            lat = int((time.perf_counter() - t0) * 1000)
            if resp.status_code != 200:
                log.warning("llm_http_error provider=%s status=%s", self.name, resp.status_code)
                self.record_usage(conversation_id, 0, 0, ok=False, latency_ms=lat)
                return None
            data = resp.json()
            usage = data.get("usage") or {}
            self.record_usage(
                conversation_id,
                int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0),
                ok=True,
                latency_ms=lat,
            )
            return ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
        except Exception as e:
            lat = int((time.perf_counter() - t0) * 1000)
            log.warning("llm_call_failed provider=%s err=%s", self.name, type(e).__name__)
            self.record_usage(conversation_id, 0, 0, ok=False, latency_ms=lat)
            return None

    def analyze(self, masked_message: str, context: dict) -> LlmSuggestion | None:
        ctx = json.dumps(_sanitize_context(context), ensure_ascii=False)
        raw = self._call(
            NLU_SYSTEM,
            f"Context: {ctx}\nMessage: {masked_message}",
            context.get("conversation_id", ""),
        )
        return _validate(_extract_json(raw or ""))


_provider: LlmProvider | None = None
_provider_lock = threading.Lock()


def reset_provider_cache():
    global _provider
    with _provider_lock:
        _provider = None


def get_provider() -> LlmProvider:
    global _provider
    with _provider_lock:
        if _provider is None:
            name = (settings.llm_provider or "none").lower().strip()
            if name == "zai":
                _provider = ZaiCliProvider()
            elif name == "groq" and settings.llm_api_key:
                _provider = OpenAiCompatProvider(
                    name="groq",
                    base_url=settings.llm_base_url or "https://api.groq.com/openai/v1",
                    api_key=settings.llm_api_key,
                    model_name=settings.llm_model or "qwen/qwen3.8-27b",
                )
            elif name == "gemini" and settings.llm_api_key:
                _provider = OpenAiCompatProvider(
                    name="gemini",
                    base_url=(settings.llm_base_url
                              or "https://generativelanguage.googleapis.com/v1beta/openai"),
                    api_key=settings.llm_api_key,
                    model_name=settings.llm_model or "gemini-2.5-flash",
                )
            elif name == "openai_compat" and settings.llm_api_key:
                _provider = OpenAiCompatProvider(
                    name="openai_compat",
                    base_url=settings.llm_base_url,
                    api_key=settings.llm_api_key,
                    model_name=settings.llm_model or "qwen/qwen3.8-27b",
                )
            else:
                _provider = LlmProvider()
        return _provider
