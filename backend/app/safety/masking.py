"""PII masking and privacy boundary for AI prompts, logs, and API output.

Rules (from client brief / legal):
- Customer phone numbers, emails, names, full addresses, house/flat numbers,
  personal landmarks, payment info, and customer IDs never leave our systems
  to external LLMs in clear text.
- AI prompts use typed local placeholders ([NAME], [PHONE], [EMAIL], [FLAT],
  [ADDRESS], [LANDMARK], [CITY], [PINCODE], [PAYMENT], [ID]).
- If reliable masking cannot be guaranteed for a message, external LLM calls
  are skipped in favour of local deterministic handling or human escalation.
- Secrets (API keys, app secrets, admin passwords) are never logged.
"""
from __future__ import annotations

import hashlib
import re

# Indian phone numbers: 10 digits, optionally with +91 / 0 prefixes or separators.
_PHONE_RE = re.compile(
    r"(?:\+?91[\s.-]?|0)?([6-9]\d{4})[\s.-]?(\d{5})(?!\d)"
)
_LABELED_PHONE_RE = re.compile(
    r"(?i)\b(phone|ph|mob(?:ile)?|contact|call|whatsapp|wa|tel|number|no\.?)"
    r"\s*[:#-]?\s*(?:\+?\d[\d\s.-]{6,15}\d)\b"
)
_LONG_DIGITS = re.compile(r"\b\d{7,19}\b")
_CARD_LIKE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_OTP_RE = re.compile(r"\b\d{4,8}\b")

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_UPI_RE = re.compile(
    r"\b[A-Za-z0-9._-]+@(?:ok[a-z]+|ybl|paytm|ibl|axl|sbi|icici|hdfcbank|"
    r"upi|kotak|axisbank|boi|apl|waaxis|wahdfcbank|wasbi|waicici)\b",
    re.I,
)
_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
_PAYMENT_CTX_RE = re.compile(
    r"(?i)\b(?:cvv|cvc|card\s*(?:no|number)?|a/c|acct|account\s*(?:no|number)?|"
    r"ifsc|upi\s*(?:id)?|pan)\s*[:#-]?\s*[A-Za-z0-9-]{3,20}\b"
)
_ID_RE = re.compile(
    r"(?i)\b(?:(?:DLV|AWB|ORD|SHP|NDR)[A-Z0-9_-]{4,}|"
    r"(?:awb|order\s*(?:id|no|number)?|tracking\s*(?:id|no)?|customer\s*id|"
    r"cust\s*id|shipment\s*id)\s*[:#-]?\s*[A-Z0-9_-]{4,})\b"
)

_PINCODE_RE = re.compile(r"\b[1-9][0-9]{5}\b")
_LABELED_PIN_RE = re.compile(
    r"(?i)(?<!\w)(pin\s*code|pincode|pin|पिनकोड|पिन|பின்கோடு|பின்)\s*[:：#-]?\s*[0-9]{5,6}(?!\w)"
)

# Name introductions across supported languages (avoiding common status words)
_NON_NAME_WORDS = {
    "travelling", "traveling", "available", "busy", "out", "outside", "home",
    "here", "there", "sick", "sorry", "ready", "not", "calling", "asking",
    "interested", "refusing", "cancelled", "canceled", "waiting", "leaving",
    "working", "driving", "sleeping", "unable", "fine", "ok", "okay", "good",
    "from", "at", "in", "on", "with", "for", "the", "a", "an", "very",
}
_NAME_INTRO_EN = re.compile(
    r"(?i)\b(my\s+name\s+is|i\s+am|i'm|this\s+is|customer\s+name\s*[:\-]|name\s*[:\-])\s+"
    r"([A-Za-z]{2,20}(?:\s+[A-Za-z]{2,20}){0,2})"
)
_NAME_INTRO_HI_LATIN = re.compile(
    r"(?i)\b(mera\s+naam|naam)\s+([A-Za-z\u0900-\u097F]{2,20}"
    r"(?:\s+[A-Za-z\u0900-\u097F]{2,20}){0,2})(?=\s+(?:hai|h)\b|[,।\n.!]|$)"
)
_NAME_INTRO_HI_DEV = re.compile(
    r"(मेरा\s+नाम|नाम)\s+([\u0900-\u097F]{2,20}(?:\s+[\u0900-\u097F]{2,20}){0,2})"
    r"(?=\s+है|[,।\n.!]|$)"
)
_NAME_INTRO_TA = re.compile(
    r"(என்\s+பெயர்|பெயர்)\s+([\u0B80-\u0BFF]{2,20}(?:\s+[\u0B80-\u0BFF]{2,20}){0,2})"
)

# House/flat/plot/building/street/landmark patterns
_FLAT_RE = re.compile(
    r"(?i)(?<!\w)(?:flat|house|h\.?\s*no\.?|plot|door|d\.?\s*no\.?|apt|"
    r"apartment|room|floor|wing|block|sector|sec|phase|lane|gali|street|st|"
    r"cross|main|makan|ghar|மனை|வீடு|பிளாட்|मकान|फ्लैट|प्लॉट|गली|सेक्टर)"
    r"\s*(?:no\.?|number|nambar|नंबर|எண்|#|:|-)?\s*"
    r"[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF/-]{1,14}(?!\w)"
)
_ALNUM_UNIT_RE = re.compile(r"(?<!\w)[A-Z]-?\d{1,4}[A-Z]?(?=[,\s])")
_BUILDING_STREET_RE = re.compile(
    r"(?i)(?<!\w)[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF][A-Za-z0-9.\u0900-\u097F\u0B80-\u0BFF'-]*"
    r"(?:\s+[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF'-]+){0,3}\s+"
    r"(?:Residency|Residences|Apartments?|Appartments?|Heights|Towers?|Enclave|"
    r"Colony|Nagar|Vihar|Puram|Extension|Extn|Layout|Society|Complex|Road|Rd|"
    r"Street|St|Marg|Avenue|Ave|Cross|Main|Lines|Park|Garden|Bazar|Bazaar|"
    r"कॉलोनी|नगर|अपार्टमेंट|विहार|ரோடு|தெரு|நகர்|காலனி)(?!\w)"
)
_LANDMARK_AFTER_RE = re.compile(
    r"(?i)(?<!\w)(near|landmark\s*:?|opposite|opp\.?|behind|next\s*to)\s+([^,।\n]+)"
)
_LANDMARK_BEFORE_RE = re.compile(
    r"([A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF][^,।\n]{1,40}?)\s*"
    r"(ke\s*paas|ke\s*pichhe|के\s*पास|के\s*पीछे|அருகில்|அருகே)",
    re.I,
)
_CITY_BEFORE_PIN_RE = re.compile(
    r"(?:,\s*|\s+)([A-Za-z\u0900-\u097F\u0B80-\u0BFF]{3,25})"
    r"(?=\s*[,/-]?\s*\[PINCODE\])"
)
_NON_CITY_WORDS = {
    "pincode", "pin", "code", "is", "hai", "haan", "the", "at", "to", "new",
    "corrected", "changed", "updated", "my", "address", "pata", "पिनकोड",
    "पिन", "பின்கோடு", "பின்",
}
_ADDRESS_CONTEXT_RE = re.compile(
    r"(?i)(?<!\w)(?:address|pata|patta|house|flat|plot|gali|lane|sector|"
    r"colony|apartment|nagar|building|floor|street|road|landmark|pincode|"
    r"पता|मकान|फ्लैट|முகவரி|வீடு|பிளாட்|பின்கோடு)(?!\w)"
)


def mask_phone(value: str) -> str:
    """'9167021521' -> '9167*****1' keeps last digit only; shows carrier prefix."""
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
    return "[NAME]"


def hash_phone(phone: str) -> str:
    """Stable non-reversible id for opt-out tracking (no raw phone stored)."""
    return hashlib.sha256(("p:" + re.sub(r"\D", "", phone or "")).encode()).hexdigest()


def _replace_known_tokens(text: str, known_customer: str = "",
                          known_city: str = "", known_address: str = "") -> str:
    out = text
    if known_address and len(known_address.strip()) >= 4:
        out = re.sub(re.escape(known_address.strip()), "[ADDRESS]", out, flags=re.I)
    if known_customer and len(known_customer.strip()) >= 2:
        full = known_customer.strip()
        out = re.sub(rf"(?<!\w){re.escape(full)}(?!\w)", "[NAME]", out, flags=re.I)
        for tok in re.split(r"\s+", full):
            if len(tok) >= 3 and tok.lower() not in _NON_NAME_WORDS:
                out = re.sub(rf"(?<!\w){re.escape(tok)}(?!\w)", "[NAME]", out, flags=re.I)
    if known_city and len(known_city.strip()) >= 3:
        out = re.sub(rf"(?<!\w){re.escape(known_city.strip())}(?!\w)",
                     "[CITY]", out, flags=re.I)
    return out


def _mask_name_intros(text: str) -> str:
    def _en_sub(m: re.Match) -> str:
        prefix, candidate = m.group(1), m.group(2)
        words = candidate.split()
        if words and words[0].lower() in _NON_NAME_WORDS:
            return m.group(0)
        # Keep trailing non-name prepositions if accidentally captured
        kept: list[str] = []
        tail: list[str] = []
        for idx, w in enumerate(words):
            if idx > 0 and w.lower() in _NON_NAME_WORDS:
                tail = words[idx:]
                break
            kept.append(w)
        if not kept:
            return m.group(0)
        suffix = (" " + " ".join(tail)) if tail else ""
        return f"{prefix} [NAME]{suffix}"

    out = _NAME_INTRO_EN.sub(_en_sub, text)
    out = _NAME_INTRO_HI_LATIN.sub(r"\1 [NAME]", out)
    out = _NAME_INTRO_HI_DEV.sub(r"\1 [NAME]", out)
    out = _NAME_INTRO_TA.sub(r"\1 [NAME]", out)
    return out


def mask_text_for_ai(
    text: str,
    known_customer: str = "",
    known_city: str = "",
    known_address: str = "",
) -> str:
    """Mask PII in free text with typed local placeholders before external LLM calls.

    Protects: customer names, phone numbers, emails, payment info, customer IDs,
    house/flat numbers, full addresses, personal landmarks, cities, and pincodes.
    """
    out = text or ""
    if not out:
        return ""

    # 1. Replace known customer/address/city entities first
    out = _replace_known_tokens(out, known_customer, known_city, known_address)

    # 2. Emails, UPI IDs, cards, IFSC, payment contexts, customer/order IDs
    out = _UPI_RE.sub("[PAYMENT]", out)
    out = _EMAIL_RE.sub("[EMAIL]", out)
    out = _IFSC_RE.sub("[PAYMENT]", out)
    out = _PAYMENT_CTX_RE.sub("[PAYMENT]", out)
    out = _CARD_LIKE_RE.sub("[PAYMENT]", out)
    out = _ID_RE.sub("[ID]", out)

    # 3. Phone numbers (never leave partial carrier digits)
    out = _PHONE_RE.sub("[PHONE]", out)
    out = _LABELED_PHONE_RE.sub(r"\1 [PHONE]", out)
    out = _LONG_DIGITS.sub("[PHONE]", out)

    # 4. Customer name introductions
    out = _mask_name_intros(out)

    # 5. Landmarks before generic address chunks so "near City Mall" becomes "near [LANDMARK]"
    out = _LANDMARK_AFTER_RE.sub(r"\1 [LANDMARK]", out)
    out = _LANDMARK_BEFORE_RE.sub(
        lambda m: "[LANDMARK] " + m.group(2) if "[LANDMARK]" not in m.group(1) else m.group(0),
        out,
    )

    # 6. Flat / house / plot numbers & building / street names
    out = _FLAT_RE.sub("[FLAT]", out)
    out = _ALNUM_UNIT_RE.sub("[FLAT]", out)
    out = _BUILDING_STREET_RE.sub("[ADDRESS]", out)

    # 7. Pincodes & preceding city name
    out = _LABELED_PIN_RE.sub(r"\1 [PINCODE]", out)
    out = _PINCODE_RE.sub("[PINCODE]", out)
    out = _CITY_BEFORE_PIN_RE.sub(
        lambda m: (" [CITY]" if m.group(1).lower() not in _NON_CITY_WORDS else m.group(0)),
        out,
    )

    # 8. If text has explicit address placeholders, mask remaining unmasked comma
    #    segments containing house digits (e.g. "108, Civil Lines")
    if any(tok in out for tok in ("[FLAT]", "[ADDRESS]", "[LANDMARK]", "[PINCODE]")):
        out = re.sub(r"(?<!\w)\d{1,4}[A-Za-z]?(?=\s*,)", "[FLAT]", out)

    return out


def is_safe_for_external_ai(masked_text: str, raw_text: str = "",
                            known_customer: str = "") -> bool:
    """Verify that masking left no obvious sensitive data unmasked."""
    t = masked_text or ""
    if re.search(r"\b\d{6,}\b", t):
        return False
    if _EMAIL_RE.search(t) or _UPI_RE.search(t):
        return False
    if known_customer:
        for tok in re.split(r"\s+", known_customer.strip()):
            if len(tok) >= 3 and tok.lower() not in _NON_NAME_WORDS:
                if re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", t, re.I):
                    return False
    # If the raw text looked like an address with digits but masking caught nothing
    if raw_text and _ADDRESS_CONTEXT_RE.search(raw_text) and re.search(r"\d", t):
        if not any(tag in t for tag in ("[FLAT]", "[ADDRESS]", "[PINCODE]", "[LANDMARK]")):
            return False
    return True


def mask_for_ai_with_check(
    text: str,
    known_customer: str = "",
    known_city: str = "",
    known_address: str = "",
) -> tuple[str, bool]:
    """Return (masked_text, safe_for_external_ai)."""
    masked = mask_text_for_ai(
        text,
        known_customer=known_customer,
        known_city=known_city,
        known_address=known_address,
    )
    safe = is_safe_for_external_ai(masked, raw_text=text, known_customer=known_customer)
    return masked, safe


def redact_secrets(text: str) -> str:
    """Strip configured secrets from arbitrary log/exception strings."""
    out = text or ""
    if not out:
        return ""
    try:
        from ..config import settings
        secrets_to_hide = [
            settings.llm_api_key,
            settings.tms_api_key,
            settings.admin_password,
            settings.app_secret,
        ]
        for s in secrets_to_hide:
            if s and len(s) >= 6 and s in out:
                out = out.replace(s, "<redacted>")
    except Exception:
        pass
    out = re.sub(r"(?i)\b(?:Bearer\s+)[A-Za-z0-9._-]{8,}", "Bearer <redacted>", out)
    out = re.sub(r"\b(?:gsk_|sk-|AIza)[A-Za-z0-9_-]{10,}\b", "<redacted>", out)
    return out


def mask_text_for_log(text: str, known_customer: str = "") -> str:
    """Logs/timeline: phones, emails, payments, pincodes, addresses & secrets masked."""
    out = redact_secrets(text or "")
    out = _replace_known_tokens(out, known_customer=known_customer)
    out = _UPI_RE.sub("<payment>", out)
    out = _EMAIL_RE.sub("<email>", out)
    out = _PAYMENT_CTX_RE.sub("<payment>", out)
    out = _CARD_LIKE_RE.sub("<payment>", out)
    out = _PHONE_RE.sub("<phone>", out)
    out = _LABELED_PHONE_RE.sub(r"\1 <phone>", out)
    out = _LONG_DIGITS.sub("<number>", out)
    out = _PINCODE_RE.sub("<pincode>", out)
    out = _FLAT_RE.sub("<flat>", out)
    out = _LANDMARK_AFTER_RE.sub(r"\1 <landmark>", out)
    return out


def mask_address(line1: str) -> str:
    """For logs/AI telemetry: keep only the first 2 tokens without digits."""
    toks = (line1 or "").split()
    head = " ".join(toks[:2])
    head = re.sub(r"\d+", "*", head)
    return head + ("…" if len(toks) > 2 else "")


def otp_guard(text: str) -> bool:
    """Detect if a customer message looks like it contains an OTP-like code."""
    return bool(_OTP_RE.search(text or "")) and _PHONE_RE.search(text or "") is None


def mask_payload_for_response(payload: dict) -> dict:
    """Action payload safe for API responses: addresses/landmarks/phones masked."""
    out = {}
    for k, v in (payload or {}).items():
        if k in ("line1", "address", "landmark"):
            out[k] = mask_address(str(v))
        elif k == "phone":
            out[k] = mask_phone(str(v))
        else:
            out[k] = v
    return out
