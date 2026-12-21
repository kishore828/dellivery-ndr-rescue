"""Hybrid-ready deterministic multilingual NLU: language, intent, entities.

Covers English, Hindi (Devanagari), Hinglish (Roman), Tamil script, and
transliterated Tamil (Tanglish). Pure text-in/structure-out — no I/O — cheap to
unit-test and always available even when the optional LLM is disabled or down.

Handles:
- Negation (e.g. "do not cancel, deliver tomorrow evening")
- Customer corrections ("aaj nahi, kal", "subah nahi shaam", "41102 nahi 411021")
- Multiple / conflicting signals (flags `conflicting=True` and `needs_llm=True`)
- Indirect opt-out ("stop messaging me", "I do not want any more messages")
- Indirect refusal ("already bought elsewhere", "don't need it anymore")
- Short replies, slang, common typos, and code-switching
- Human handoff requests

Boundary note: Tamil words often end in a virama (்), which Unicode classifies
as a non-word mark, so `\\b` after them never matches. We use `(?!\\w)`
lookaheads at word ends instead.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import rules

# ---------------------------------------------------------------- languages

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_TAMIL = re.compile(r"[\u0B80-\u0BFF]")

_HINGLISH_MARKERS = re.compile(
    r"(?<!\w)(?:main|mai|mein|mera|mere|meri|ghar|gharpe|nahi|nhi|nahin|kya|aap|tum|"
    r"mujhe|mujhko|parso|parsu|parson|kal|aaj|subah|subha|dopahar|dopehar|shaam|sham|"
    r"raat|theek|thik|sahi|galat|baat|karna|karo|chahiye|chahiya|lijiye|bhej|bhejo|"
    r"bhejdo|dijiye|lunga|lenge|ho|hoga|tha|thi|ki|ka|ke|pe|paas|toh|karega|aana|"
    r"aaiye|jao|jaiye|pakka|raha|rahi|mat|chhodo|wapas|wapis)(?!\w)",
    re.I,
)

_TANGLISH_MARKERS = re.compile(
    r"(?<!\w)(?:naliku|nalaiku|naalai|naalaiku|marunal|kaalai|kalai|madhiyam|"
    r"mathiyam|maalai|malai|vanga|vaanga|vendam|venam|pannunga|panunga|iruku|"
    r"irukku|illa|illai|sollunga|anupunga|anupathinga|podhum|seri|sari)(?!\w)",
    re.I,
)

_ENGLISH_MARKERS = re.compile(
    r"(?<!\w)(?:the|is|was|i|my|me|we|you|your|please|tomorrow|today|evening|morning|"
    r"afternoon|deliver|delivery|address|cancel|stop|correct|wrong|what|when|"
    r"where|can|could|would|order|ordered|have|had|this|that|not|no|yes|ok|"
    r"want|need|payment|online|cash|pay|near|landmark|pincode|score|match|"
    r"messaging|messages|agent|human)(?!\w)",
    re.I,
)


def detect_language(text: str, fallback: str = "en") -> str:
    t = text or ""
    if _TAMIL.search(t):
        return "ta"
    if _DEVANAGARI.search(t):
        return "hi"
    ta_roman = len(_TANGLISH_MARKERS.findall(t))
    hi = len(_HINGLISH_MARKERS.findall(t))
    en = len(_ENGLISH_MARKERS.findall(t))
    if ta_roman >= 2 or (ta_roman >= 1 and hi == 0 and en <= 2):
        return "ta"
    if hi >= 2 and hi > en:
        return "hinglish"
    if hi >= 1 and en == 0 and len(t.split()) <= 6:
        return "hinglish"
    return fallback if fallback in ("en", "hi", "ta", "hinglish") else "en"


# ------------------------------------------------------------------- intents

@dataclass
class NluResult:
    intent: str = "other"  # reschedule|address|prepaid|refusal|not_ordered|opt_out|
                           # abusive|off_topic|discount|human_handoff|affirm|deny|other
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
    wants_human: bool = False
    confidence: str = "high"      # high | medium | low
    needs_llm: bool = False
    conflicting: bool = False
    negated_signals: list[str] = field(default_factory=list)
    candidate_intents: list[str] = field(default_factory=list)
    date_error: str = ""          # sunday | past | out_of_range | ambiguous | ""
    raw_text: str = ""


def _iw(*words: str) -> str:
    """Alternation of words with Unicode-safe word boundaries on both sides."""
    return r"(?<!\w)(?:" + "|".join(words) + r")(?!\w)"


# Exact/standalone STOP or clear message/contact opt-out phrases
_STOP_EXACT_RE = re.compile(
    r"^\s*(?:stop|stop\s*(?:it|this|msgs?|messages?|sms)|opt\s*-?\s*out|unsubscribe|"
    r"(?:stop\s+)?(?:bhejna|message|msg|msgs)\s*band(?:\s*(?:karo|kijiye|karein|kar))?|"
    r"(?:message|msg|msgs)\s*mat\s*(?:bhejo|bhejna|bhejiye|karo)?|"
    r"band\s*karo|band\s*kijiye|band\s*karein|baat\s*mat\s*karo|message\s*mat|"
    r"msgs?\s*band|don.?t\s*(?:message|text|contact)|no\s*more\s*messages|"
    r"बंद\s*करो|बंद\s*कीजिए|संपर्क\s*बंद|"
    r"நிறுத்து|நிறுத்துங்கள்|தொந்தரவு\s*செய்யாதீர்கள்)\s*[.।!]?\s*$",
    re.I,
)

_STOP_SEMANTIC_RE = re.compile(
    r"(?:"
    r"(?<!\w)(?:stop|quit|cease|end|halt|discontinue|opt\s*-?\s*out(?:\s+of)?)\s+"
    r"(?:all\s+)?(?:(?:receiving|getting|sending|having)\s+)?"
    r"(?:(?:these|your|all|any|more|further)\s+)?"
    r"(?:messages?|msgs?|texts?|sms|updates?|notifications?|alerts?|communication|contacts?|messaging|texting|sending|contacting|calling)(?:\s+(?:me|us|from\s+(?:you|us)))?(?!\w)"
    r"|(?<!\w)(?:do\s+not|don.?t|dont|never|no\s+longer|stop)\s+"
    r"(?:want|wish|need|like)?\s*(?:to\s+)?"
    r"(?:(?:receive|get|have|see)\s+)?(?:(?:any|more|further)\s+)*"
    r"(?:messages?|msgs?|sms|texts?|updates?|notifications?|alerts?|communication|contact(?:ed)?)(?!\w)"
    r"|(?<!\w)(?:no\s+(?:more|further)|stop\s+all)\s+"
    r"(?:messages?|msgs?|sms|texts?|updates?|notifications?|communication|contacts?)(?!\w)"
    r"|(?<!\w)(?:do\s+not|don.?t|dont|never)\s+"
    r"(?:message|msg|text|contact|ping|disturb|bother|call)\s*(?:me|us|again|anymore)?(?!\w)"
    r"|(?<!\w)(?:opt\s*-?\s*out|unsubscribe(?:\s+me)?|remove\s+(?:me|my\s+(?:number|phone|contact))|delete\s+(?:me|my\s+(?:number|contact))|take\s+me\s+off(?:\s+(?:the|this|your)\s+list)?)(?!\w)"
    r"|(?<!\w)(?:aur|dubara|phir|ab|aage\s+se|mujhe)?\s*(?:koi(?:\s+bhi)?\s+)?"
    r"(?:message|msg|msgs|sms|contact|baat)\s*(?:bhejna|karna)?\s*"
    r"(?:nahi\s*chahiye|nhi\s*chahiye|mat\s*(?:bhejo|bhejna|bhejiye|karo|kijiye)|band\s*(?:karo|kijiye|karein|kar)?|na\s*(?:bhejo|karo))(?!\w)"
    r"|(?<!\w)(?:band|stop)\s+(?:karo|kijiye|karna)\s+(?:messages?|msgs?|sms)(?!\w)"
    r"|(?<!\w)(?:message|msg|sms)\s*(?:anupathinga|anuppadheenga|vendam|venam|niruthunga|stop\s*pannunga|panna\s*vendam)(?!\w)"
    r"|(?:और|दुबारा|आगे\s*से|मुझे)?\s*(?:कोई(?:\s+भी)?\s+)?(?:मैसेज|संदेश|एसएमएस|संपर्क|कॉल)\s*(?:भेजना|करना|देना|आना)?\s*"
    r"(?:नहीं\s*चाहिए|मत\s*(?:भेजो|भेजना|भेजें|भेजिए|करो|करें|कीजिए)|बंद\s*(?:करो|करें|कीजिए)?|रोकें|रोकिए)"
    r"|(?:இனி(?:மேல்)?|மீண்டும்|எனக்கு)?\s*(?:எந்த(?:\s+ஒரு)?\s+)?(?:மெசேஜ்|மெசேஜும்|செய்தி|செய்தியும்|எஸ்எம்எஸ்|தொடர்பு)\s*"
    r"(?:வேண்டாம்|அனுப்பாதீர்கள்|அனுப்ப\s*வேண்டாம்|நிறுத்து|நிறுத்துங்கள்|செய்யாதீர்கள்)"
    r"|(?<!\w)தொந்தரவு\s*செய்யாதீர்கள்(?:[,\s]+நிறுத்துங்கள்)?(?!\w)"
    r"|(?<!\w)நிறுத்துங்கள்(?!\w)"
    r")",
    re.I,
)

# Guard: "near bus stop" or "do not stop my delivery" is NOT opt-out
_STOP_FALSE_POS_RE = re.compile(
    r"(?<!\w)(?:bus|auto|truck|metro|rickshaw|train)\s+stop(?!\w)|"
    r"(?<!\w)(?:do\s+not|don.?t|dont)\s+stop\s+(?:sending\s+|delivering\s+)?(?:my\s+)?(?:delivery|order|parcel|shipment)(?!\w)|"
    r"(?<!\w)(?:delivery|order|parcel)\s+(?:stop\s+mat|mat\s+roko)(?!\w)",
    re.I,
)

_ABUSIVE_RE = re.compile(
    _iw(
        r"idiots?", r"useless", r"stupid", r"fools?", r"bloody", r"nonsense", r"hell",
        r"worst", r"scam", r"fraud", r"cheat(?:er)?s?", r"pathetic", r"trash", r"garbage",
        r"shut\s*up", r"bakwas", r"bakwaas", r"bekaar", r"pagal", r"pagalo", r"bewakoof",
        r"nalayak", r"gadha", r"chutiya", r"bkl", r"bc", r"mc", r"gandu", r"harami",
        r"kamina", r"faltu", r"dimaag\s*mat", r"pareshan\s*mat",
        r"बेकार", r"बेवकूफ", r"व्यर्थ", r"पागल", r"मूर्ख", r"परेशान\s*मत", r"बकवास",
        r"பயனற்ற", r"மூட", r"பித்த", r"தொல்லை\s*செய்யாதீர்கள்",
    ),
    re.I,
)

_OFF_TOPIC_RE = re.compile(
    _iw(
        r"cricket", r"match", r"score", r"ipl", r"football", r"movie", r"song", r"joke",
        r"weather", r"news", r"covid", r"stock", r"election", r"game", r"recommend",
        r"suggest", r"best\s*phone", r"which\s*phone", r"accha\s*phone",
        r"phone\s*batao", r"accha\s*(?:movie|restaurant|song|game)",
        r"kaun\s*jeeta",
        r"क्रिकेट", r"मैच", r"स्कोर", r"मौसम", r"मूवी", r"गाना",
        r"जोक", r"चुटकुला",
        r"கிரிக்கெட்", r"மேட்ச்", r"ஸ்கோர", r"வானிலை", r"படம்", r"பாடல்",
        r"செய்தி",
    ),
    re.I,
)

_DISCOUNT_RE = re.compile(
    _iw(
        r"discount", r"cashback", r"refund", r"offer", r"coupon", r"cheap", r"free",
        r"waive", r"reduce\s*(?:the\s*)?price", r"less\s*price",
        r"chhoot", r"chhut", r"sasta", r"kam\s*kar", r"price\s*kam",
        r"छूट", r"डिस्काउंट", r"कैशबैक", r"रिफंड", r"सस्ता", r"कम\s*कर",
        r"தள்ளுபடி", r"ரீஃபண்ட்",
    ) + r"|%",
    re.I,
)

_HUMAN_HANDOFF_RE = re.compile(
    _iw(
        r"human(?:\s+agent)?", r"real\s*person", r"customer\s*care", r"support\s*agent",
        r"representative", r"executive", r"supervisor", r"manager",
        r"talk\s*to\s*(?:someone|agent|human|person)",
        r"speak\s*to\s*(?:someone|agent|human|person|manager)",
        r"connect\s*(?:me\s*)?(?:to|with)\s*(?:an?\s*)?(?:agent|human|person|executive)",
        r"transfer\s*(?:to|me)",
        r"insaan\s*se\s*baat", r"agent\s*se\s*baat", r"kisi\s*se\s*baat",
        r"इंसान\s*से\s*बात", r"एजेंट\s*से\s*बात", r"कस्टमर\s*केयर",
        r"மனிதரிடம்\s*பேச", r"ஏஜென்ட்",
    ),
    re.I,
)

_NOT_ORDERED_RE = re.compile(
    _iw(
        r"not\s*ordered", r"never\s*ordered", r"didn.?t\s*order", r"did\s*not\s*order",
        r"wrong\s*person", r"not\s*my\s*order", r"someone\s*else\s*ordered",
        r"order\s*(?:hi\s*)?nahi(?:n)?\s*kiya", r"maine\s*order\s*(?:hi\s*)?nahi",
        r"मैंने\s*ऑर्डर\s*नहीं", r"ऑर्डर\s*नहीं\s*किया", r"मेरा\s*ऑर्डर\s*नहीं",
        r"ஆர்டர்\s*செய்யவில்லை", r"நான்\s*ஆர்டர்\s*இல்லை", r"naan\s*order\s*pannala",
    ),
    re.I,
)

# Direct and indirect refusal terms (checked for negation separately!)
_REFUSED_CORE_RE = re.compile(
    _iw(
        r"cancel", r"cancle", r"cancel\s*(?:it|my\s*order|the\s*order|karo|kardo|kar\s*do|pannunga)",
        r"return(?:\s+(?:it|the\s+order|to\s+seller|kar|karo|kardo|kar\s*do))?",
        r"mark\s+(?:it\s+)?for\s+return",
        r"take\s*it\s*back", r"send\s*it\s*back", r"reject", r"refuse",
        r"wapas", r"wapis", r"वापस", r"वापिस", r"रद्द", r"कैंसल", r"रिटर्न",
        r"ரத்து", r"திருப்பி\s*அனுப்பு(?:ங்கள்)?", r"திருப்பி\s*அனுப்ப", r"திரும்ப\s*அனுப்பு(?:ங்கள்)?",
        r"வேண்டாம்", r"தேவை\s*இல்லை",
        r"order\s*vendam", r"vendam", r"venam",
    ),
    re.I,
)

_REFUSED_INDIRECT_RE = re.compile(
    _iw(
        r"don.?t\s*want(?:\s+(?:it|this|the\s*order|the\s*parcel|this\s*order))?(?!\s+(?:online|prepaid|morning|afternoon|evening|any\s+more))",
        r"do\s+not\s+want(?:\s+(?:it|this|the\s*order|the\s*parcel|this\s*order))?(?!\s+(?:online|prepaid|morning|afternoon|evening|any\s+more))",
        r"not\s*wanted", r"no\s*longer\s*(?:need|want)",
        r"don.?t\s*need(?:\s*it|\s*this|\s*anymore)?",
        r"do\s*not\s*need(?:\s*it|\s*this|\s*anymore)?",
        r"already\s*bought", r"bought\s*(?:it\s*)?elsewhere", r"ordered\s*elsewhere",
        r"nahi\s*chahiye", r"nhi\s*chahiye", r"nahin\s*chahiye", r"muje\s*nahi\s*chahiye",
        r"mujhe\s*nahi\s*chahiye", r"नहीं\s*चाहिए", r"नही\s*चाहिए",
    ),
    re.I,
)

_NEG_BEFORE_ACTION = re.compile(
    r"(?:do\s+not\s+want|don'?t\s+want|do\s+not|don'?t|dont|not|never)\s+$",
    re.I,
)
_NEG_AFTER_ACTION = re.compile(
    r"^\s*(?:mat|na|nahi|nhi|nahin|नहीं|नही|मत|செய்ய\s*வேண்டாம்|"
    r"செய்யாதீர்கள்|வேண்டாம்|pannathinga|panathinga|vendam|venam|karo\s*mat)"
    r"(?:\s+(?:karna|karo|kijiye))?(?!\w)",
    re.I,
)

_PREPAID_RE = re.compile(
    _iw(
        r"pay\s*online", r"online\s*pay", r"online\s*payment", r"prepaid", r"prepay",
        r"upi", r"gpay", r"google\s*pay", r"phonepe", r"paytm", r"bhim",
        r"payment\s*link", r"pay\s*link", r"link\s*bhej", r"link\s*send", r"netbanking",
        r"card\s*se", r"digital\s*pay",
        r"ऑनलाइन", r"ऑनलाईन", r"भुगतान", r"पेमेंट", r"यूपीआई", r"लिंक",
        r"ஆன்லைன்", r"ஆன்லைனில்\s*செலுத்த", r"செலுத்த", r"லிங்க்", r"ப்ரீபெய்ட்",
    ),
    re.I,
)

_CASH_PROBLEM_RE = re.compile(
    _iw(
        r"no\s*cash", r"cash\s*nahi", r"cash\s*nhi", r"cash\s*problem", r"cash\s*illa",
        r"not\s*have\s*cash", r"did\s*not\s*have(?:\s*cash)?", r"don.?t\s*have\s*cash",
        r"change\s*nahi", r"no\s*change",
        r"पैसे\s*नहीं", r"नकद\s*नहीं", r"नगद\s*नहीं", r"पैसा\s*नही",
        r"பணம்\s*இல்லை", r"கேஷ்\s*இல்லை",
    ),
    re.I,
)

_ADDRESS_RE = re.compile(
    _iw(
        r"address", r"addres", r"adrs", r"pata", r"patta", r"house", r"flat", r"plot",
        r"gali", r"lane", r"sector", r"colony", r"apartment", r"nagar", r"building",
        r"floor", r"street", r"road", r"landmark", r"pincode", r"pincod", r"pin\s*code",
        r"cross", r"residency", r"heights", r"towers", r"enclave", r"vihar",
        r"पता", r"मकान", r"फ्लैट", r"प्लॉट", r"गली", r"लेन", r"सेक्टर", r"कॉलोनी",
        r"अपार्टमेंट", r"बिल्डिंग", r"पिनकोड",
        r"முகவரி", r"வீடு", r"பிளாட்", r"தெரு", r"சாலை", r"பின்கோடு",
    ),
    re.I,
)

_AFFIRM_RE = re.compile(
    r"^\s*(?:(?:yes|yeah|yep|yup|ya|sure|ok|okay|k|correct|right|confirm|"
    r"confirmed|go\s*ahead|proceed|do\s*it|haan|han|haanji|hanji|sahi|thik|"
    r"theek|pakka|bilkul|ji|achha|acha|kar\s*do|kardo|bhej\s*do|bhejdo|"
    r"आम|हाँ|हां|हाँजी|हांजी|जी|सही|ठीक|पक्का|बिल्कुल|कर\s*दो|"
    r"ஆம்|ஆமாம்|சரி|சரியாக|உறுதி|seri|sari)(?!\w))",
    re.I,
)

_DENY_RE = re.compile(
    r"^\s*(?:no|nope|nah|nahi|nahin|nhi|नहीं|नही|mat|இல்லை|வேண்டாம்|illa|illai)(?!\w)",
    re.I,
)

_DELIVERY_ACTION_RE = re.compile(
    _iw(
        r"deliver", r"delvr", r"redeliver", r"reschedule", r"reattempt", r"re-attempt",
        r"come", r"send", r"attempt", r"delivery", r"ghar", r"aa\s*jao", r"aana",
        r"bhej\s*do", r"bhejo", r"bhejdo", r"bhejna", r"vanga", r"vaanga",
        r"पहुंच", r"आ\s*जाइए", r"आजाइए", r"आ\s*जाओ", r"भेज", r"डिलीवर",
        r"வாருங்கள்", r"டெலிவரி", r"அனுப்பு", r"வரவும்",
    ),
    re.I,
)

# landmark markers: "near X" / "X ke paas" / "के पास" / "அருகில்" / "landmark X"
_LANDMARK_AFTER = re.compile(
    r"(?<!\w)(?:near|landmark:?|opposite|opp\.?|behind|next\s*to)\s+([^,।\n]+)",
    re.I,
)
_LANDMARK_BEFORE = re.compile(
    r"([A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF][^,।\n]*?)\s*"
    r"(?:ke\s*paas|ke\s*pichhe|के\s*पास|के\s*पीछे|அருகில்|அருகே)",
    re.I,
)

# lead-in phrases that precede the actual address text (multi-language)
_LEADIN_RES = [
    re.compile(
        r"^\s*(?:wait|sorry|actually|no|nahi|nhi|नहीं|नही|இல்லை)[,\s]+"
        r"(?:change\s+(?:it\s+)?to|make\s+it|galat\s+likha\s*[:\-]?|it\s+is|it'?s)?\s*",
        re.I,
    ),
    re.compile(
        r"^\s*(?:the\s+)?address\s+is\s+(?:wrong|incorrect|incomplete|missing|galat)"
        r"[.।!:\-\s]*(?:it\s+is\s*|it'?s\s+|my\s+)?",
        re.I,
    ),
    re.compile(
        r"^\s*address\s+(?:galat|wrong|thik\s*karo|update|change(?:\s*karna\s*hai)?)"
        r"[^,।.!]*[.।!]*\s*",
        re.I,
    ),
    re.compile(
        r"^\s*(?:mera\s+)?(?:naya|new|corrected|updated)\s+(?:address|pata|पता|முகவரி)"
        r"\s*[:\-]\s*",
        re.I,
    ),
    re.compile(r"^\s*(?:new\s+|corrected\s+|updated\s+)?address\s*[:\-]\s*", re.I),
    re.compile(r"^\s*पता\s*गलत\s*है[।.]*\s*"),
    re.compile(r"^\s*पता\s*[:\-]\s*"),
    re.compile(r"^\s*முகவரி\s*தவறு[.]*\s*"),
    re.compile(r"^\s*முகவரி\s*[:\-]\s*"),
    re.compile(
        r"^\s*(?:ghar|house|flat|makan|plot|मकान|फ्लैट|घर)\s*"
        r"(?:ka|का)?\s*(?:no\.?|number|nambar|नंबर)?\s*"
        r"(?:missing(?:\s*tha)?|nahi(?:n)?\s*tha|nahi(?:n)?|गलत|गायब)"
        r"[.।!]*\s*"
        r"(?:full\s*address\s*[:\-]?|पूरा\s*पता\s*[:\-]?)?\s*",
        re.I,
    ),
    re.compile(
        r"^\s*(?:house|flat)\s*(?:no|number)\s*(?:is\s*)?missing"
        r"[.।!]*\s*(?:full\s*address\s*[:\-]?)?\s*",
        re.I,
    ),
    re.compile(
        r"^\s*(?:full\s*address|poora\s*pata|पूरा\s*पता|முழு\s*முகவரி)\s*[:\-]\s*",
        re.I,
    ),
    re.compile(r"^\s*(?:it\s+is|it'?s|my|new|corrected|updated|the)\s+", re.I),
]

_PIN_ONLY_PREAMBLE_RE = re.compile(
    r"^(?:sorry|actually|it'?s|is|my|new|corrected|the|hai|h|हैं|है|"
    r"pin\s*code|pincode|pincod|pin|पिनकोड|पिन|பின்கோடு|பின்|मன்னிக்கவும்|\s|,|\.)+$",
    re.I,
)

_PIN_LABEL = r"(?:pin\s*code|pincode|pincod|पिनकोड|பின்கோடு|पिन|பின்)?\s*[:：\-]?\s*"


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
        # Prefer the LAST valid 6-digit pincode to handle corrections ("41102 nahi 411021")
        pin = six[-1] if six else pins[-1]
        # remove ALL pincodes + their labels if multiple were present, keeping clean line1
        for p in pins:
            rest = re.sub(_PIN_LABEL + re.escape(p) + r"(?!\w)", " ", rest,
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
    line1 = re.sub(r"\s*(?:,\s*)?(?:pin|पिन|பின்)[.।]?\s*$", "", line1, flags=re.I)
    if line1 and _PIN_ONLY_PREAMBLE_RE.match(line1):
        line1 = ""

    return {
        "line1": line1,
        "landmark": landmark or "",
        "pincode": pin,
        "pincode_valid": bool(pin and rules.is_valid_pincode(pin)),
        "city": known_city,
    }


def _match_non_negated(pat: re.Pattern, text: str) -> tuple[bool, bool]:
    """Return (has_active_match, has_negated_match)."""
    active = False
    negated = False
    for m in pat.finditer(text or ""):
        before = text[max(0, m.start() - 28):m.start()]
        after = text[m.end():min(len(text), m.end() + 26)]
        # In Tamil, "செய்ய வேண்டாம்" / "அனுப்ப வேண்டாம்" / "ஆன்லைன் வேண்டாம்" / "காலை வேண்டாம்"
        # uses வேண்டாம் as a negator of the preceding verb/slot/payment term.
        if m.group(0) == "வேண்டாம்" and re.search(
            r"(?:செய்ய|பண்ண|அனுப்ப|ஆன்லைன்|காலை|மாலை|மதியம்|online|prepaid)\s+$",
            before, re.I,
        ):
            continue
        # "don't want online" -> don't treat "don't want" as order refusal
        if re.match(r"^(?:don.?t|do\s+not)\s+want$", m.group(0), re.I) and re.match(
            r"^\s+(?:online|prepaid|morning|afternoon|evening|any\s+more)\b",
            after, re.I,
        ):
            continue
        # Check same-clause negator within short window (e.g. "ऑनलाइन पेमेंट नहीं करना है")
        same_clause_after = re.split(r"[,।\n!?]", after, maxsplit=1)[0]
        has_after_neg = bool(
            _NEG_AFTER_ACTION.match(after)
            or re.search(
                r"(?<!\w)(?:nahi|nhi|nahin|mat|नहीं|नही|मत|வேண்டாம்|இல்லை)(?!\w)",
                same_clause_after, re.I,
            )
        )
        if _NEG_BEFORE_ACTION.search(before) or has_after_neg:
            negated = True
        else:
            active = True
    return active, negated


def _detect_stop(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if _STOP_EXACT_RE.match(t) or t.upper().strip(" !.।") == "STOP":
        return True
    if _STOP_SEMANTIC_RE.search(t) and not _STOP_FALSE_POS_RE.search(t):
        return True
    # Standalone "stop" when not part of a landmark ("bus stop") or "don't stop delivery"
    if re.search(r"(?<!\w)stop(?!\w)", t, re.I) and not _STOP_FALSE_POS_RE.search(t):
        if re.search(r"^\s*(?:please\s+)?stop\b", t, re.I) and not re.search(
            r"(?:near|opposite|behind|bus|auto|landmark|address)", t, re.I
        ):
            return True
    return False


# --------------------------------------------------------------------- nlu()

def analyze(text: str, fallback_lang: str = "en") -> NluResult:
    t = (text or "").strip()
    r = NluResult(raw_text=t)
    r.language = detect_language(t, fallback_lang)

    # 1. Highest priority: STOP / opt-out (before anything else)
    if _detect_stop(t):
        r.intent = "opt_out"
        r.is_stop = True
        r.confidence = "high"
        return r

    # 2. Extract all signals without premature short-circuiting
    has_address_words = bool(_ADDRESS_RE.search(t))
    landmark_now, _ = extract_landmark(t)
    pins_now = rules.extract_pincodes(t)
    slot_now = rules.detect_slot(t)
    date_res = rules.resolve_date(t)
    if not date_res.ok and date_res.error not in ("", "none_found"):
        r.date_error = date_res.error

    has_abuse = bool(_ABUSIVE_RE.search(t))
    has_off_topic = bool(_OFF_TOPIC_RE.search(t))
    has_discount = bool(_DISCOUNT_RE.search(t))
    has_human = bool(_HUMAN_HANDOFF_RE.search(t))
    has_not_ordered = bool(_NOT_ORDERED_RE.search(t))

    refuse_active, refuse_negated = _match_non_negated(_REFUSED_CORE_RE, t)
    indirect_refuse = bool(_REFUSED_INDIRECT_RE.search(t))
    has_refusal = refuse_active or indirect_refuse
    if refuse_negated:
        r.negated_signals.append("refusal")

    prepaid_active, prepaid_negated = _match_non_negated(_PREPAID_RE, t)
    cash_prob = bool(_CASH_PROBLEM_RE.search(t))
    has_prepaid = prepaid_active or cash_prob
    if prepaid_negated:
        r.negated_signals.append("prepaid")

    # Ignore delivery verbs that are part of a return phrase ("wapas bhej do", "send it back")
    has_delivery_verb = False
    for dm in _DELIVERY_ACTION_RE.finditer(t):
        dbefore = t[max(0, dm.start() - 16):dm.start()]
        dafter = t[dm.end():min(len(t), dm.end() + 14)]
        if re.search(r"(?:wapas|wapis|वापस|वापिस|return)\s+$", dbefore, re.I):
            continue
        if re.match(r"^\s*(?:it\s+)?back(?!\w)", dafter, re.I):
            continue
        has_delivery_verb = True
        break
    has_reschedule_signal = bool(
        date_res.ok or r.date_error or slot_now or has_delivery_verb
    )

    looks_address = (
        (has_address_words and (bool(pins_now) or bool(landmark_now)))
        or (bool(landmark_now) and bool(re.search(r"\d", t)))
        or (has_address_words and not has_reschedule_signal and not has_refusal)
    )
    is_bare_pin = bool(pins_now) and len(t.split()) <= 7 and not has_reschedule_signal

    # Collect candidate intents to detect conflicts & multi-intent utterances
    candidates: list[str] = []
    if has_not_ordered:
        candidates.append("not_ordered")
    if has_refusal:
        candidates.append("refusal")
    if looks_address or is_bare_pin:
        candidates.append("address")
    if has_prepaid:
        candidates.append("prepaid")
    if has_reschedule_signal and not looks_address:
        candidates.append("reschedule")
    if has_discount:
        candidates.append("discount")
    if has_human:
        candidates.append("human_handoff")
    r.candidate_intents = candidates

    # Track flags
    if has_abuse:
        r.abusive = True
    if has_discount:
        r.wants_discount = True
    if has_not_ordered:
        r.not_ordered = True
    if has_human:
        r.wants_human = True

    # Populate extracted entities regardless of final winner
    if date_res.ok:
        r.day_offset = date_res.day_offset
    if slot_now:
        r.slot = slot_now
    if looks_address or is_bare_pin:
        addr = parse_address_message(t) if looks_address else {
            "line1": "",
            "landmark": "",
            "pincode": ([p for p in pins_now if rules.is_valid_pincode(p)][-1]
                        if any(rules.is_valid_pincode(p) for p in pins_now)
                        else pins_now[-1]),
            "pincode_valid": any(rules.is_valid_pincode(p) for p in pins_now),
            "city": "",
        }
        r.address = addr
        r.pincode = addr.get("pincode")
        r.pincode_invalid = bool(addr.get("pincode") and not addr.get("pincode_valid"))

    # 3. Conflict / ambiguity detection (triggers LLM refinement when enabled)
    actionable_set = set(candidates) - {"discount"}
    has_or = bool(re.search(r"(?<!\w)(?:or|ya|या|அல்லது)(?!\w)", t, re.I))
    if len(actionable_set) >= 2 and (has_or or (has_refusal and has_reschedule_signal)):
        # e.g. "deliver tomorrow or cancel it", "I want prepaid or return"
        r.conflicting = True
        r.needs_llm = True
        r.confidence = "low"
    elif date_res.ambiguous:
        r.conflicting = True
        r.needs_llm = True
        r.confidence = "low"
    elif r.negated_signals:
        # Negated signal present: let LLM verify if available, while still
        # routing deterministically to the non-negated intent
        r.needs_llm = True
        r.confidence = "medium"

    # 4. Intent priority resolution (safety & explicit choices first)
    if has_off_topic and not has_address_words \
            and not has_delivery_verb and not has_refusal and not has_prepaid \
            and not has_discount:
        r.off_topic = True
        r.intent = "off_topic"
        return r

    if has_discount:
        # Discount/refund promises are strictly forbidden; decline safely first
        r.intent = "discount"
        return r

    if has_not_ordered:
        r.intent = "not_ordered"
        return r

    if has_human and not (actionable_set - {"human_handoff"}):
        r.intent = "human_handoff"
        return r

    # If conflicting between refusal and reschedule without clear "don't cancel",
    # ask for clarification (or let LLM resolve) rather than guessing RTO!
    if r.conflicting and has_refusal and has_reschedule_signal:
        r.intent = "other"
        r.confidence = "low"
        r.needs_llm = True
        return r

    if has_refusal:
        r.intent = "refusal"
        return r

    if looks_address and (r.address.get("line1") or r.address.get("pincode") or r.address.get("landmark")):
        r.intent = "address"
        return r
    if has_address_words and not pins_now and not has_reschedule_signal:
        r.intent = "address"
        return r

    if has_prepaid:
        r.intent = "prepaid"
        return r

    if has_reschedule_signal:
        r.intent = "reschedule"
        return r

    if is_bare_pin:
        r.intent = "address"
        return r

    # Negated refusal alone (e.g. "Please don't cancel my order") -> reschedule ask
    if "refusal" in r.negated_signals:
        r.intent = "reschedule"
        r.confidence = "medium"
        r.needs_llm = True
        return r

    # Bare affirmations / denials (only when no other actionable intent)
    if _AFFIRM_RE.match(t) and not r.abusive:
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

    # Unknown / ambiguous utterance -> always eligible for LLM refinement
    r.intent = "other"
    r.confidence = "low"
    r.needs_llm = True
    return r
