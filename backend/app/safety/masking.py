"""PII masking for AI prompts, logs and API output.

Rules (from the client brief / legal):
- Customer phone numbers never leave our systems in clear text.
- Customer names are replaced with role placeholders in AI prompts and logs.
- Full stored addresses are not included in AI prompts; only what the customer
  typed in the current message is parsed (locally by default).
- Judge/TMS API keys are never logged; we log a short hash id instead.
"""
from __future__ import annotations

import hashlib
import re

# Indian phone numbers: 10 digits, optionally with +91 / 0 prefixes or separators.
_PHONE_RE = re.compile(
    r"(?:\+?91[\s-]?|0)?([6-9]\d{4})[\s-]?(\d{5})")
_LONG_DIGITS = re.compile(r"\b\d{10,13}\b")
_OTP_RE = re.compile(r"\b\d{4,8}\b")


def mask_phone(value: str) -> str:
    """'9167021521' -> '91670*****1' keeps last digit only; shows carrier prefix."""
    digits = re.sub(r"\D", "", value or "")
    if len(digits) < 6:
        return "***"
    return digits[:4] + "*" * (len(digits) - 5) + digits[-1]


def mask_name(name: str) -> str:
    """'Kavya Sharma' -> 'K***a S***a' (for internal ops UIs)."""
    parts = re.split(r"\s+", (name or "").strip())
    out = []
    for p in parts:
        if not p:
            continue
        if len(p) <= 2:
            out.append(p[0] + "*")
        else:
            out.append(p[0] + "*" * (len(p) - 2) + p[-1])
    return " ".join(out)


def ai_placeholder_name() -> str:
    return "the customer"


def hash_phone(phone: str) -> str:
    """Stable non-reversible id for opt-out tracking (no raw phone stored)."""
    return hashlib.sha256(("p:" + re.sub(r"\D", "", phone or "")).encode()).hexdigest()


def mask_text_for_ai(text: str) -> str:
    """Mask phone numbers inside free text before it goes to a third-party LLM.
    (The default NLU is in-process; this is defence-in-depth for the LLM path.)"""
    masked = _PHONE_RE.sub(lambda m: f"{m.group(1)[:2]}****", text or "")
    masked = _LONG_DIGITS.sub(lambda m: m.group(0)[:3] + "****", masked)
    return masked


def mask_text_for_log(text: str) -> str:
    """Logs: phones fully masked, long digit runs truncated."""
    masked = _PHONE_RE.sub("<phone>", text or "")
    masked = _LONG_DIGITS.sub("<number>", masked)
    return masked


def mask_address(line1: str) -> str:
    """For logs/AI telemetry: keep only the first 2 tokens."""
    toks = (line1 or "").split()
    return " ".join(toks[:2]) + ("…" if len(toks) > 2 else "")


def otp_guard(text: str) -> bool:
    """Detect if a customer message looks like it contains an OTP-like code."""
    return bool(_OTP_RE.search(text or "")) and _PHONE_RE.search(text or "") is None


def mask_payload_for_response(payload: dict) -> dict:
    """Action payload safe for API responses: addresses are truncated."""
    out = {}
    for k, v in (payload or {}).items():
        if k in ("line1", "address", "landmark"):
            out[k] = mask_address(str(v))
        elif k == "phone":
            out[k] = mask_phone(str(v))
        else:
            out[k] = v
    return out
