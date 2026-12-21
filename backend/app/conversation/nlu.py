"""Deterministic multilingual NLU: language detection, intent, entities.

Covers English, Hindi (Devanagari), Hinglish (Roman) and Tamil. Pure
text-in/structure-out — no I/O — cheap to unit-test and always available even
when the optional LLM is disabled or down.

Boundary note: Tamil words often end in a virama (்), which Unicode classifies
as a non-word mark, so `\b` after them never matches. We use (?!\w) lookaheads
at word ends instead.

The LLM (when enabled) may *refine* intent/entities, but every value that can
trigger a TMS write passes through the same validation as the rules below.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import rules

# ---------------------------------------------------------------- languages

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_TAMIL = re.compile(r"[\u0B80-\u0BFF]")

_HINGLISH_MARKERS = re.compile(
    r"(?<!\w)(main|mai|mein|mera|mere|meri|ghar|gharpe|nahi|nhi|nahin|kya|aap|tum|"
    r"mujhe|mujhko|parso|parsu|kal|aaj|subah|dopahar|shaam|sham|raat|theek|thik|"
    r"sahi|galat|baat|karna|karo|chahiye|chahiya|lijiye|bhej|bhejo|bhejdo|dijiye|"
    r"lunga|lenge|ho|hoga|tha|thi|ki|ka|ke|pe|paas|toh|karega|aana|aaiye|jao|"
    r"jaiye|pakka|raha|rahi)(?!\w)", re.I)

_ENGLISH_MARKERS = re.compile(
    r"(?<!\w)(the|is|was|i|my|me|we|you|your|please|tomorrow|today|evening|morning|"
    r"afternoon|deliver|delivery|address|cancel|stop|correct|wrong|what|when|"
    r"where|can|could|would|order|ordered|have|had|this|that|not|no|yes|ok|"
    r"want|need|payment|online|cash|pay|near|landmark|pincode|score|match)(?!\w)",
    re.I)


def detect_language(text: str, fallback: str = "en") -> str:
    t = text or ""
    if _TAMIL.search(t):
        return "ta"
    if _DEVANAGARI.search(t):
        return "hi"
    hi = len(_HINGLISH_MARKERS.findall(t))
    en = len(_ENGLISH_MARKERS.findall(t))
    if hi >= 2 and hi > en:
        return "hinglish"
    if hi >= 1 and en == 0 and len(t.split()) <= 6:
        return "hinglish"
    return fallback if fallback in ("en", "hi", "ta", "hinglish") else "en"


# ------------------------------------------------------------------- intents

@dataclass
class NluResult:
    intent: str = "other"        # reschedule address prepaid refusal not_ordered
                                 # opt_out abusive off_topic discount affirm deny other
    language: str = "en"
    day_offset: int | None = None
    slot: str | None = None
    pincode: str | None = None
    pincode_invalid: bool = False
    address: dict = field(default_factory=dict)  # line1/landmark/pincode
    confirm: bool | None = None
    is_stop: bool = False
    abusive: bool = False
    off_topic: bool = False
    wants_discount: bool = False
    not_ordered: bool = False
    raw_text: str = ""


def _iw(*words: str) -> str:
    """Alternation of words with Unicode-safe word boundaries on both sides."""
    return r"(?<!\w)(?:" + "|".join(words) + r")(?!\w)"


_STOP_RE = re.compile(
    r"^\s*(?:stop|stop\s*(?:it|this|msgs?|messages?|sms)|opt\s*out|unsubscribe|"
    r"(?:stop\s+)?(?:bhejna|message|msg|msgs)\s*band"
    r"(?:\s*(?:karo|kijiye|karein|kar))?|"
    r"(?:message|msg|msgs)\s*mat\s*(?:bhejo|bhejna|bhejiye|karo)?|"
    r"band\s*karo|band\s*kijiye|band\s*karein|baat\s*mat\s*karo|message\s*mat|"
    r"msgs?\s*band|don.?t\s*(?:message|text|contact)|no\s*more\s*messages|"
    r"बंद\s*करो|बंद\s*कीजिए|संपर्क\s*बंद|"
    r"நிறுத்து|தொந்தரவு\s*செய்யாதீர்கள்)\s*[.।!]?\s*$", re.I)

_ABUSIVE_RE = re.compile(
    _iw("idiots?", "useless", "stupid", "fools?", "bloody", "nonsense", "hell",
        "worst", "bakwas", "bakwaas", "bekaar", "pagal", "pagalo", "bewakoof",
        "nalayak", "gadha", "chutiya", "bkl", "bc", "mc", "gandu", "harami",
        "kamina", "faltu", "dimaag\s*mat", "pareshan\s*mat",
        "बेकार", "बेवकूफ", "व्यर्थ", "पागल", "मूर्ख", "परेशान\s*मत",
        "பயனற்ற", "மூட", "பித்த", "தொல்லை\s*செய்யாதீர்கள்"), re.I)

_OFF_TOPIC_RE = re.compile(
    _iw("cricket", "match", "score", "ipl", "football", "movie", "song", "joke",
        "weather", "news", "covid", "stock", "election", "game", "recommend",
        "suggest", "best\s*phone", "which\s*phone", "accha\s*phone",
        "phone\s*batao", "accha\s*(?:movie|restaurant|song|game)",
        "kaun\s*jeeta",
        "क्रिकेट", "मैच", "स्कोर", "मौसम", "मूवी", "गाना",
        "जोक", "चुटकुला",
        "கிரிக்கெட்", "மேட்ச்", "ஸ்கோர", "வானிலை", "படம்", "பாடல்",
        "செய்தி"), re.I)

_DISCOUNT_RE = re.compile(
    _iw("discount", "cashback", "refund", "offer", "coupon", "cheap", "free",
        "chhoot", "chhut", "sasta", "kam\s*kar", "price\s*kam",
        "छूट", "डिस्काउंट", "कैशबैक", "रिफंड", "सस्ता", "कम\s*कर",
        "தள்ளுபடி", "ரீஃபண்ட்") + r"|%", re.I)

_NOT_ORDERED_RE = re.compile(
    _iw("not\s*ordered", "never\s*ordered", "didn.?t\s*order",
        "order\s*(?:hi\s*)?nahi(?:n)?\s*kiya", "maine\s*order",
        "मैंने\s*ऑर्डर\s*नहीं", "ऑर्डर\s*नहीं\s*किया", "नहीं\s*किया",
        "ஆர்டர்\s*செய்யவில்லை", "ஆர்டர்\s*இல்லை"), re.I)

_REFUSED_RE = re.compile(
    _iw("cancel", "return\s*it", "don.?t\s*want", "not\s*wanted",
        "take\s*it\s*back", "wapas", "wapis", "वापस", "वापिस", "रद्द",
        "नहीं\s*चाहिए", "नही\s*चाहिए",
        "ரத்து", "வேண்டாம்", "திருப்பி\s*அனுப்பு", "தேவை\s*இல்லை"), re.I)

_PREPAID_RE = re.compile(
    _iw("pay\s*online", "online\s*pay", "prepaid", "upi", "gpay", "google\s*pay",
        "phonepe", "paytm", "payment\s*link", "link\s*bhej", "netbanking",
        "ऑनलाइन", "ऑनलाईन", "भुगतान", "पेमेंट", "यूपीआई",
        "ஆன்லைன்", "செலுத்த", "பணம்", "லிங்க்"), re.I)

_CASH_PROBLEM_RE = re.compile(
    _iw("no\s*cash", "cash\s*nahi", "cash\s*problem", "not\s*have\s*cash",
        "did\s*not\s*have", "पैसे\s*नहीं", "नकद\s*नहीं", "नगद\s*नहीं",
        "पैसा\s*नही", "பணம்\s*இல்லை", "கேஷ்\s*இல்லை"), re.I)

_ADDRESS_RE = re.compile(
    _iw("address", "pata", "patta", "house", "flat", "plot", "gali", "lane",
        "sector", "colony", "apartment", "nagar", "building", "floor", "street",
        "road", "landmark", "pincode", "pin\s*code", "cross",
        "पता", "मकान", "फ्लैट", "प्लॉट", "गली", "लेन", "सेक्टर", "कॉलोनी",
        "अपार्टमेंट", "बिल्डिंग", "पिनकोड",
        "முகவரி", "வீடு", "பிளாட்", "தெரு", "சாலை", "பின்கோடு"), re.I)

_AFFIRM_RE = re.compile(
    r"^\s*(?:(?:yes|yeah|yep|yup|sure|ok|okay|correct|right|confirm|confirmed|"
    r"haan|han|haanji|hanji|sahi|thik|theek|pakka|bilkul|ji|achha|acha|"
    r"आम|हाँ|हां|जी|सही|ठीक|पक्का|बिल्कुल|"
    r"ஆம்|ஆமாம்|சரி|சரியாக|உறுதி)(?!\w))", re.I)

_DENY_RE = re.compile(
    r"^\s*(?:no|nope|nahi|nahin|nhi|नहीं|नही|mat|இல்லை|வேண்டாம்)(?!\w)", re.I)

_DELIVERY_ACTION_RE = re.compile(
    _iw("deliver", "redeliver", "reschedule", "come", "send", "attempt",
        "delivery", "ghar",
        "पहुंच", "आ\s*जाइए", "आजाइए", "आ\s*जाओ", "भेज", "डिलीवर",
        "வாருங்கள்", "டெலிவரி", "அனுப்பு"), re.I)

# landmark markers: "near X" / "X ke paas" / "के पास" / "அருகில்" / "landmark X"
_LANDMARK_AFTER = re.compile(
    r"(?<!\w)(?:near|landmark:?|opposite|behind|next\s*to)\s+([^,।\n]+)", re.I)
_LANDMARK_BEFORE = re.compile(
    r"([A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF][^,।\n]*?)\s*"
    r"(?:ke\s*paas|ke\s*pichhe|के\s*पास|के\s*पीछे|அருகில்|அருகே)", re.I)

# lead-in phrases that precede the actual address text (multi-language)
_LEADIN_RES = [
    re.compile(r"^\s*(?:the\s+)?address\s+is\s+(?:wrong|incorrect|incomplete|"
               r"missing|galat)[.।!]*\s*(?:it\s+is\s*|it'?s\s+|my\s+)?", re.I),
    re.compile(r"^\s*address\s+(?:galat|wrong|thik\s*karo|update)[^,।.!]*"
               r"[.।!]*\s*", re.I),
    re.compile(r"^\s*(?:new\s+|corrected\s+)?address\s*[:\-]\s*", re.I),
    re.compile(r"^\s*पता\s*गलत\s*है[।.]*\s*"),
    re.compile(r"^\s*पता\s*[:\-]\s*"),
    re.compile(r"^\s*முகவரி\s*தவறு[.]*\s*"),
    re.compile(r"^\s*முகவரி\s*[:\-]\s*"),
    re.compile(r"^\s*(?:ghar|house|flat|makan|plot|मकान|फ्लैट|घर)\s*"
               r"(?:ka|का)?\s*(?:no\.?|number|nambar|नंबर)?\s*"
               r"(?:missing(?:\s*tha)?|nahi(?:n)?\s*tha|nahi(?:n)?|गलत|गायब)"
               r"[.।!]*\s*"
               r"(?:full\s*address\s*[:\-]?|पूरा\s*पता\s*[:\-]?)?\s*", re.I),
    re.compile(r"^\s*(?:house|flat)\s*(?:no|number)\s*(?:is\s*)?missing"
               r"[.।!]*\s*(?:full\s*address\s*[:\-]?)?\s*", re.I),
    re.compile(r"^\s*(?:full\s*address|poora\s*pata|पूरा\s*पता|முழு\s*முகவரி)"
               r"\s*[:\-]\s*", re.I),
    re.compile(r"^\s*(?:it\s+is|it'?s|my|new|corrected|updated|the)\s+", re.I),
]

_PIN_LABEL = r"(?:pin\s*code|pincode|पिनकोड|பின்கோடு|पिन|பின்)?\s*[:：\-]?\s*"


def extract_landmark(text: str) -> tuple[str | None, str]:
    """Returns (landmark, text_without_landmark_phrase)."""
    t = text or ""
    m = _LANDMARK_AFTER.search(t)
    if m:
        lm = m.group(1).strip(" .।,")
        without = (t[:m.start()] + " " + t[m.end():]).strip()
        return lm, without
    m = _LANDMARK_BEFORE.search(t)
    if m:
        lm = m.group(1).strip(" .।,")
        words = lm.split()
        if len(words) > 3:
            lm = " ".join(words[-2:])
        without = (t[:m.start()] + " " + t[m.end():]).strip()
        return lm, without
    return None, t


def parse_address_message(text: str, known_city: str = "") -> dict:
    """Parse a full new address from a customer message."""
    t = text or ""
    landmark, rest = extract_landmark(t)

    pin = None
    pins = rules.extract_pincodes(rest)
    if pins:
        six = [p for p in pins if rules.is_valid_pincode(p)]
        pin = six[0] if six else pins[-1]
        # remove the LAST pincode together with its label ("pin", "pincode", ...)
        rest = re.sub(_PIN_LABEL + re.escape(pins[-1]) + r"(?!\w)", " ", rest,
                      count=1, flags=re.I)

    line1 = rest
    for pat in _LEADIN_RES:
        new = pat.sub("", line1, count=1)
        if new != line1:
            line1 = new
    line1 = re.sub(r"\s+", " ", line1)
    line1 = re.sub(r"(?:,\s*)+,", ",", line1)
    line1 = line1.strip(" ,.।-–\t")
    line1 = re.sub(r"\s*,\s*$", "", line1)
    # trailing stray label fragments (e.g. "pin") that survived
    line1 = re.sub(r"\s*(?:,\s*)?(?:pin|पिन|பின்)[.।]?\s*$", "", line1, flags=re.I)

    return {"line1": line1, "landmark": landmark or "", "pincode": pin,
            "pincode_valid": bool(pin and rules.is_valid_pincode(pin)),
            "city": known_city}


# --------------------------------------------------------------------- nlu()

def analyze(text: str, fallback_lang: str = "en") -> NluResult:
    t = (text or "").strip()
    r = NluResult(raw_text=t)
    r.language = detect_language(t, fallback_lang)

    if _STOP_RE.match(t) or t.upper().strip(" !.।") == "STOP":
        r.intent = "opt_out"
        r.is_stop = True
        return r

    has_address_words = bool(_ADDRESS_RE.search(t))
    landmark_now, _ = extract_landmark(t)
    pins_now = rules.extract_pincodes(t)
    slot_now = rules.detect_slot(t)
    day_now = rules.resolve_day_offset(t)

    if _ABUSIVE_RE.search(t):
        r.abusive = True
        # abuse + no actionable content -> polite close (checked below)
    if _OFF_TOPIC_RE.search(t) and not has_address_words and not slot_now \
            and not _DELIVERY_ACTION_RE.search(t) and not _REFUSED_RE.search(t) \
            and not _PREPAID_RE.search(t):
        r.off_topic = True
        r.intent = "off_topic"

    if _DISCOUNT_RE.search(t):
        r.wants_discount = True
        if r.intent == "other":
            r.intent = "discount"

    if _NOT_ORDERED_RE.search(t):
        r.not_ordered = True
        r.intent = "not_ordered"
        return r

    if _REFUSED_RE.search(t):
        if r.intent == "other":
            r.intent = "refusal"
        return r

    # --- address -----------------------------------------------------------
    looks_address = (has_address_words and (pins_now or landmark_now)) or \
        (bool(landmark_now) and bool(re.search(r"\d", t)))
    if looks_address:
        addr = parse_address_message(t)
        if addr["line1"] or addr["pincode"] or addr["landmark"]:
            r.intent = "address"
            r.address = addr
            r.pincode = addr.get("pincode")
            r.pincode_invalid = bool(addr.get("pincode")
                                     and not addr.get("pincode_valid"))
            return r
        if has_address_words and not pins_now:
            r.intent = "address"
            return r

    # --- prepaid / cash ----------------------------------------------------
    if _PREPAID_RE.search(t) or _CASH_PROBLEM_RE.search(t):
        if r.intent == "other":
            r.intent = "prepaid"
            return r

    # --- reattempt ---------------------------------------------------------
    date_res = rules.resolve_date(t)
    if r.intent == "other" and (date_res.ok or slot_now or
                                _DELIVERY_ACTION_RE.search(t)):
        r.intent = "reschedule"
        if date_res.ok:
            r.day_offset = date_res.day_offset
        r.slot = slot_now
        return r

    # --- bare pincode correction ("sorry, 411021 hai") ----------------------
    if r.intent == "other" and pins_now and len(t.split()) <= 6:
        six = [p for p in pins_now if rules.is_valid_pincode(p)]
        pin = six[0] if six else pins_now[-1]
        r.intent = "address"
        r.address = {"line1": "", "landmark": "", "pincode": pin,
                     "pincode_valid": bool(six), "city": ""}
        r.pincode = pin
        r.pincode_invalid = not bool(six)
        return r

    # --- bare affirmations / denials --------------------------------------
    if _AFFIRM_RE.match(t):
        r.intent = "affirm"
        r.confirm = True
        return r
    if _DENY_RE.match(t):
        r.intent = "deny"
        r.confirm = False
        return r

    if r.abusive:
        r.intent = "abusive"
        return r

    return r
