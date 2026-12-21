"""PII masking and privacy boundary for AI prompts, logs, and API output.

Rules (from client brief / legal):
- Customer phone numbers, emails, names, full addresses, house/flat numbers,
  personal landmarks, payment info, and customer IDs never leave our systems
  to external LLMs in clear text.
- AI prompts use typed local placeholders ([NAME], [PHONE], [EMAIL], [FLAT],
  [ADDRESS], [LANDMARK], [CITY], [PINCODE], [PAYMENT], [ID]).
- Context-aware detection covers unfamiliar street names, numbered addresses,
  cities, landmarks, transliterated Indian addresses, and regional scripts.
- Conservative fallback: if reliable sanitization cannot be verified, external
  LLM calls are skipped in favour of local deterministic handling.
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

# Words that must NOT be mistaken for customer names / cities / streets
_NON_NAME_WORDS = {
    "travelling", "traveling", "available", "busy", "out", "outside", "home",
    "here", "there", "sick", "sorry", "ready", "not", "calling", "asking",
    "interested", "refusing", "cancelled", "canceled", "waiting", "leaving",
    "working", "driving", "sleeping", "unable", "fine", "ok", "okay", "good",
    "from", "at", "in", "on", "with", "for", "the", "a", "an", "very",
}

_SAFE_PROPER_WORDS = {
    "please", "hello", "hi", "hey", "namaste", "thanks", "thank", "yes", "no",
    "ok", "okay", "confirm", "confirmed", "today", "tomorrow", "yesterday",
    "sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "morning", "afternoon", "evening", "night", "tonight", "english", "hindi",
    "hinglish", "tamil", "dellivery", "wakefit", "boat", "lenskart", "lite",
    "mamaearth", "plum", "sugar", "cosmetics", "snitch", "souled", "store",
    "bewakoof", "bombay", "shaving", "upi", "gpay", "google", "pay", "phonepe",
    "paytm", "cod", "prepaid", "online", "cash", "order", "deliver", "delivery",
    "stop", "cancel", "return", "address", "pincode", "awb", "otp", "india",
    "can", "you", "come", "send", "my", "the", "wait", "actually", "sorry",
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

# House/flat/plot/building/street/landmark patterns (broad coverage)
_FLAT_RE = re.compile(
    r"(?i)(?<!\w)(?:flat|house|h\.?\s*no\.?|plot|door|d\.?\s*no\.?|apt|"
    r"apartment|room|floor|wing|block|sector|sec|phase|lane|gali|street|st|"
    r"cross|main|makan|ghar|kothi|chawl|manzil|bhavan|niwas|sadan|"
    r"மனை|வீடு|பிளாட்|मकान|फ्लैट|प्लॉट|गली|सेक्टर)"
    r"\s*(?:no\.?|number|nambar|नंबर|எண்|#|:|-)?\s*"
    r"[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF/-]{1,14}(?!\w)"
)
_ALNUM_UNIT_RE = re.compile(r"(?<!\w)[A-Z]-?\d{1,4}[A-Z]?(?=[,\s])")

_STREET_SUFFIXES = (
    r"Residency|Residences|Apartments?|Appartments?|Heights|Towers?|Enclave|"
    r"Colony|Nagar|Vihar|Puram|Pura|Pur|Palli|Gram|Ganj|Chowk|Mohalla|Basti|"
    r"Extension|Extn|Layout|Society|Complex|Road|Rd|Street|St|Marg|Avenue|Ave|"
    r"Crescent|Cres|Drive|Dr|Place|Pl|Court|Ct|Way|Terrace|Square|Sq|Boulevard|"
    r"Blvd|Circle|Cir|Grove|Parkway|Bypass|Path|Alley|Walk|Row|Mews|Close|"
    r"Rise|Ridge|Villa|Villas|Estate|Plaza|Arcade|Chambers|Mansion|Niwas|"
    r"Bhavan|Sadan|Kunj|Manzil|Cross|Main|Lines|Park|Garden|Bazar|Bazaar|"
    r"कॉलोनी|नगर|अपार्टमेंट|विहार|मोहल्ला|रोड|मार्ग|गली|"
    r"ரோடு|தெரு|சாலை|நகர்|காலனி|பேட்டை|அபார்ட்மெண்ட்"
)

_BUILDING_STREET_RE = re.compile(
    rf"(?i)(?<!\w)(?:\d{{1,5}}[A-Za-z]?(?:[/-]\d{{1,4}})?\s+)?"
    rf"[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF][A-Za-z0-9.\u0900-\u097F\u0B80-\u0BFF'-]*"
    rf"(?:\s+[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF'-]+){{0,4}}\s+"
    rf"(?:{_STREET_SUFFIXES})(?!\w)"
)

# Numbered multi-word proper-noun street/location (e.g. "17 Rosewood Crescent", "42 Elm Walk")
_NUMBERED_STREET_RE = re.compile(
    r"(?<!\w)\d{1,5}[A-Za-z]?(?:[/-]\d{1,4}[A-Za-z]?)?\s+"
    r"(?:[A-Z][A-Za-z'.-]{2,20})(?:\s+[A-Z][A-Za-z'.-]{2,20}){1,3}(?!\w)"
)

# Location preposition + proper noun / address segment ("come to Srikakulam", "at Jubilee Hills")
_DELIVER_TO_LOC_RE = re.compile(
    r"(?i)\b(come\s+to|deliver\s+(?:at|to)|send\s+to|bring\s+(?:it\s+)?to|"
    r"drop\s+(?:it\s+)?at|shift\s+to|visit\s+at)\s+"
    r"((?:\d{1,5}[A-Za-z]?\s+)?[A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){0,3})"
)

_LANDMARK_AFTER_RE = re.compile(
    r"(?i)(?<!\w)(near|landmark\s*:?|opposite|opp\.?|behind|next\s*to|beside)\s+([^,।\n]+)"
)
_LANDMARK_BEFORE_RE = re.compile(
    r"([A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF][^,।\n]{1,40}?)\s*"
    r"(ke\s*paas|ke\s*pichhe|ke\s*samne|के\s*पास|के\s*पीछे|के\s*सामने|அருகில்|அருகே)",
    re.I,
)
_CITY_BEFORE_PIN_RE = re.compile(
    r"(?:,\s*|\s+)([A-Za-z\u0900-\u097F\u0B80-\u0BFF]{3,25})"
    r"(?=\s*[,/-]?\s*\[PINCODE\])"
)
# Comma + city/locality following an address placeholder: "[ADDRESS], Srikakulam tomorrow"
_CITY_AFTER_ADDR_RE = re.compile(
    r"(\[(?:FLAT|ADDRESS|LANDMARK|CITY)\]\s*,\s*)([A-Za-z\u0900-\u097F\u0B80-\u0BFF]{3,25})"
)
_NON_CITY_WORDS = {
    "pincode", "pin", "code", "is", "hai", "haan", "the", "at", "to", "new",
    "corrected", "changed", "updated", "my", "address", "pata", "पिनकोड",
    "पिन", "பின்கோடு", "பின்", "tomorrow", "today", "morning", "afternoon",
    "evening", "please", "plz", "deliver", "send", "come", "near", "opposite",
    "behind", "kal", "parso", "aaj", "subah", "shaam", "dopahar",
}
_ADDRESS_CONTEXT_RE = re.compile(
    r"(?i)(?<!\w)(?:address|pata|patta|house|flat|plot|gali|lane|sector|"
    r"colony|apartment|nagar|building|floor|street|road|landmark|pincode|"
    r"crescent|avenue|boulevard|mohalla|chowk|basti|"
    r"पता|मकान|फ्लैट|मोहल्ला|गली|कॉलोनी|नगर|முகவரி|வீடு|பிளாட்|தெரு|நகர்|பின்கோடு)(?!\w)"
)
_SUSPICIOUS_PROPER_SEQ_RE = re.compile(
    r"\b([A-Z][a-z]{2,20})\s+([A-Z][a-z]{2,20})\b"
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
    house/flat numbers, street names, unfamiliar addresses, personal landmarks,
    cities, and pincodes.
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

    # 5. Landmarks before generic address chunks
    out = _LANDMARK_AFTER_RE.sub(r"\1 [LANDMARK]", out)
    out = _LANDMARK_BEFORE_RE.sub(
        lambda m: "[LANDMARK] " + m.group(2) if "[LANDMARK]" not in m.group(1) else m.group(0),
        out,
    )

    # 6. Numbered proper-noun streets, flat/house/plot, and building/street suffixes
    out = _NUMBERED_STREET_RE.sub("[ADDRESS]", out)
    out = _FLAT_RE.sub("[FLAT]", out)
    out = _ALNUM_UNIT_RE.sub("[FLAT]", out)
    out = _BUILDING_STREET_RE.sub("[ADDRESS]", out)

    # 7. Location preposition + proper noun ("come to Srikakulam", "deliver to 17 Rosewood...")
    def _loc_sub(m: re.Match) -> str:
        verb, target = m.group(1), m.group(2)
        words = target.split()
        # Strip trailing safe day/greeting words if captured
        tail = []
        while words and words[-1].lower() in _SAFE_PROPER_WORDS:
            tail.insert(0, words.pop())
        if not words:
            return m.group(0)
        tag = "[ADDRESS]" if re.search(r"\d", " ".join(words)) else "[CITY]"
        suffix = (" " + " ".join(tail)) if tail else ""
        return f"{verb} {tag}{suffix}"

    out = _DELIVER_TO_LOC_RE.sub(_loc_sub, out)

    # 8. Pincodes & city names before pincode or after address placeholders
    out = _LABELED_PIN_RE.sub(r"\1 [PINCODE]", out)
    out = _PINCODE_RE.sub("[PINCODE]", out)
    out = _CITY_BEFORE_PIN_RE.sub(
        lambda m: (" [CITY]" if m.group(1).lower() not in _NON_CITY_WORDS else m.group(0)),
        out,
    )
    out = _CITY_AFTER_ADDR_RE.sub(
        lambda m: (
            m.group(1) + "[CITY]"
            if m.group(2).lower() not in _NON_CITY_WORDS and "[" not in m.group(2)
            else m.group(0)
        ),
        out,
    )

    # 9. Remaining numeric house fragments preceding a comma when address tags exist
    if any(tok in out for tok in ("[FLAT]", "[ADDRESS]", "[LANDMARK]", "[PINCODE]", "[CITY]")):
        out = re.sub(r"(?<!\w)\d{1,4}[A-Za-z]?(?=\s*,)", "[FLAT]", out)

    return out


def is_safe_for_external_ai(
    masked_text: str,
    raw_text: str = "",
    known_customer: str = "",
) -> bool:
    """Conservative privacy check: return False unless we are confident no PII remains."""
    t = masked_text or ""
    # Remove placeholder tags so we only inspect unmasked residues
    residue = re.sub(r"\[(?:NAME|PHONE|EMAIL|FLAT|ADDRESS|LANDMARK|CITY|PINCODE|PAYMENT|ID)\]", " ", t)

    if re.search(r"\b\d{6,}\b", residue):
        return False
    if _EMAIL_RE.search(residue) or _UPI_RE.search(residue):
        return False
    if known_customer:
        for tok in re.split(r"\s+", known_customer.strip()):
            if len(tok) >= 3 and tok.lower() not in _NON_NAME_WORDS:
                if re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", residue, re.I):
                    return False

    # Any remaining numbered phrase like "17 Rosewood" or "42 Baker"
    if re.search(r"\b\d{1,5}[A-Za-z]?\s+[A-Za-z\u0900-\u097F\u0B80-\u0BFF]{3,}", residue):
        # Allow safe non-address quantities/times ("3 days", "20 percent", "10 am", "5 pm")
        for m in re.finditer(r"\b\d{1,5}[A-Za-z]?\s+([A-Za-z\u0900-\u097F\u0B80-\u0BFF]{2,})", residue):
            nxt = m.group(1).lower()
            if nxt not in {"am", "pm", "day", "days", "din", "rupees", "rs", "inr", "percent", "time"}:
                return False

    # Any remaining location preposition + proper noun
    for m in re.finditer(
        r"\b(?:to|at|in|near|behind|opposite|from)\s+([A-Z][A-Za-z'.-]{2,})",
        residue,
    ):
        if m.group(1).lower() not in _SAFE_PROPER_WORDS:
            return False

    # Any remaining multi-word capitalized sequence not in safe words
    for m in _SUSPICIOUS_PROPER_SEQ_RE.finditer(residue):
        w1, w2 = m.group(1).lower(), m.group(2).lower()
        if w1 not in _SAFE_PROPER_WORDS and w2 not in _SAFE_PROPER_WORDS:
            return False

    # Address keywords alongside unmasked digits or proper nouns in raw text
    if raw_text and _ADDRESS_CONTEXT_RE.search(raw_text) and re.search(r"\d", residue):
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
    out = _NUMBERED_STREET_RE.sub("<address>", out)
    out = _BUILDING_STREET_RE.sub("<address>", out)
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
