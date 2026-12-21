"""Configurable LLM provider (z-ai CLI / any OpenAI-compatible API / none).

Design rules:
- The LLM NEVER executes actions or sees tools. It only returns structured
  suggestions validated with Pydantic; anything invalid is discarded and the
  deterministic engine handles the turn.
- Prompts are PII-masked (phones/names/addresses) before leaving the process.
- Failures never crash the conversation: the caller gets None and falls back.
- Every call's token usage is recorded for cost accounting.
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

import httpx
from pydantic import BaseModel, Field, ValidationError

from ..config import settings
from ..safety import masking

log = logging.getLogger("ai.llm")


class LlmSuggestion(BaseModel):
    """Validated structured output from the LLM (all fields optional/nullable)."""
    intent: str | None = Field(default=None,
                               description="reschedule|address|prepaid|refusal|"
                                           "not_ordered|opt_out|abusive|off_topic|"
                                           "discount|affirm|deny|other")
    language: str | None = Field(default=None,
                                 description="en|hinglish|hi|ta")
    day_offset: int | None = Field(default=None, ge=0, le=10)
    slot: str | None = None
    pincode: str | None = None
    line1: str | None = None
    landmark: str | None = None
    confirm: bool | None = None
    reply: str | None = None


ALLOWED_INTENTS = {"reschedule", "address", "prepaid", "refusal", "not_ordered",
                   "opt_out", "abusive", "off_topic", "discount", "affirm", "deny",
                   "other"}


class LlmProvider:
    name = "none"

    def analyze(self, masked_message: str, context: dict) -> LlmSuggestion | None:
        return None

    def draft(self, system_hint: str, history_masked: list[dict]) -> str | None:
        return None

    def record_usage(self, conversation_id: str, prompt_tokens: int,
                     completion_tokens: int, ok: bool):
        from ..db import session_scope
        from .. import models
        cost = _estimate_cost(prompt_tokens, completion_tokens)
        try:
            with session_scope() as db:
                db.add(models.AiUsage(
                    conversation_id=conversation_id or "", provider=self.name,
                    model=getattr(self, "model_name", ""), prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens, cost_usd=cost, ok=ok))
        except Exception:
            log.warning("usage recording failed", exc_info=True)


def _estimate_cost(pt: int, ct: int) -> float:
    # placeholder pricing; overridden per provider when known
    return round((pt * 0.5 + ct * 1.5) / 1_000_000, 6)


def _extract_json(text: str) -> dict | None:
    """Tolerant JSON extraction: strips code fences and prose."""
    if not text:
        return None
    t = text.strip()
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
    if s.slot is not None:
        s.slot = rules_normalize(s.slot)
    return s


def rules_normalize(slot: str | None) -> str | None:
    from . import rules
    return rules.normalize_slot(slot)


NLU_SYSTEM = (
    "You are an NLU module for an Indian e-commerce delivery assistant (Dellivery). "
    "The customer had a failed delivery (NDR). Extract structured data from ONE "
    "customer message. Reply with ONLY a JSON object with keys: intent (one of "
    "reschedule|address|prepaid|refusal|not_ordered|opt_out|abusive|off_topic|"
    "discount|affirm|deny|other), language (en|hinglish|hi|ta), day_offset (0=today, "
    "1=tomorrow, 2=day after tomorrow, else null), slot (morning|afternoon|evening|"
    "null), pincode (6 digits or null), line1 (street address without landmark, or "
    "null), landmark (or null), confirm (true/false/null), reply (null). "
    "Never invent data that is not in the message. No prose, JSON only."
)


class ZaiCliProvider(LlmProvider):
    """Uses the local `z-ai` CLI (sandbox/dev environments)."""

    name = "zai"
    model_name = "glm-4-plus"

    def _call(self, system: str, user: str, conversation_id: str = "") -> str | None:
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            out_path = f.name
        try:
            cmd = ["z-ai", "chat", "-p", masking.mask_text_for_ai(user),
                   "-s", system, "-o", out_path]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if proc.returncode != 0:
                self.record_usage(conversation_id, 0, 0, ok=False)
                return None
            data = json.load(open(out_path))
            usage = data.get("usage") or {}
            self.record_usage(conversation_id,
                              int(usage.get("prompt_tokens") or 0),
                              int(usage.get("completion_tokens") or 0), ok=True)
            return (((data.get("choices") or [{}])[0].get("message") or {})
                    .get("content"))
        except Exception:
            self.record_usage(conversation_id, 0, 0, ok=False)
            return None
        finally:
            try:
                os.unlink(out_path)
            except OSError:
                pass

    def analyze(self, masked_message: str, context: dict) -> LlmSuggestion | None:
        ctx = json.dumps({k: masking.mask_text_for_log(str(v))
                          for k, v in context.items()}, ensure_ascii=False)
        user = f"Conversation context: {ctx}\nCustomer message: {masked_message}"
        raw = self._call(NLU_SYSTEM, user, context.get("conversation_id", ""))
        return _validate(_extract_json(raw or ""))

    def draft(self, system_hint: str, history_masked: list[dict]) -> str | None:
        raw = self._call(system_hint, json.dumps(history_masked, ensure_ascii=False))
        txt = (raw or "").strip()
        return txt or None


class OpenAiCompatProvider(LlmProvider):
    """Any OpenAI-compatible chat API: Groq, Gemini (OpenAI-compat), OpenAI, vLLM."""

    def __init__(self):
        self.name = "openai_compat"
        self.model_name = settings.llm_model or "llama-3.3-70b-versatile"
        self.base_url = settings.llm_base_url.rstrip("/")
        self._lock = threading.Lock()

    def _call(self, system: str, user: str, conversation_id: str = "") -> str | None:
        try:
            resp = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                json={"model": self.model_name,
                      "messages": [{"role": "system", "content": system},
                                   {"role": "user", "content": user}],
                      "temperature": 0.1, "max_tokens": 400},
                timeout=20.0)
            if resp.status_code != 200:
                self.record_usage(conversation_id, 0, 0, ok=False)
                return None
            data = resp.json()
            usage = data.get("usage") or {}
            self.record_usage(conversation_id,
                              int(usage.get("prompt_tokens") or 0),
                              int(usage.get("completion_tokens") or 0), ok=True)
            return ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
        except Exception:
            self.record_usage(conversation_id, 0, 0, ok=False)
            return None

    def analyze(self, masked_message: str, context: dict) -> LlmSuggestion | None:
        ctx = json.dumps({k: masking.mask_text_for_log(str(v))
                          for k, v in context.items()}, ensure_ascii=False)
        return _validate(_extract_json(
            self._call(NLU_SYSTEM,
                       f"Context: {ctx}\nMessage: {masked_message}",
                       context.get("conversation_id", "")) or ""))

    def draft(self, system_hint: str, history_masked: list[dict]) -> str | None:
        return (self._call(system_hint,
                           json.dumps(history_masked, ensure_ascii=False)) or
                "").strip() or None


_provider: LlmProvider | None = None
_provider_lock = threading.Lock()


def get_provider() -> LlmProvider:
    global _provider
    with _provider_lock:
        if _provider is None:
            name = (settings.llm_provider or "none").lower()
            if name == "zai":
                _provider = ZaiCliProvider()
            elif name == "openai_compat" and settings.llm_api_key:
                _provider = OpenAiCompatProvider()
            else:
                _provider = LlmProvider()
        return _provider
