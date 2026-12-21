"""Business rules: IST dates, Sunday restriction, slots, pincodes.

All rules are deterministic and unit-tested; the LLM never decides them.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

SLOTS = ("morning", "afternoon", "evening")
SLOT_CUTOFF_HOUR_IST = {
    "morning": 12,
    "afternoon": 17,
    "evening": 21,
}

SLOT_ALIASES = {
    # english + common abbreviations/typos
    "morning": "morning", "mrng": "morning", "morn": "morning", "mornin": "morning",
    "afternoon": "afternoon", "afternun": "afternoon", "aftrnoon": "afternoon",
    "aftnoon": "afternoon", "noon": "afternoon",
    "evening": "evening", "evng": "evening", "eve": "evening", "evn": "evening",
    "night": "evening", "tonight": "evening",
    # hinglish / hindi (roman)
    "subah": "morning", "subha": "morning", "savere": "morning",
    "dopahar": "afternoon", "dopehar": "afternoon",
    "shaam": "evening", "sham": "evening", "raat": "evening",
    # devanagari
    "सुबह": "morning", "दोपहर": "afternoon", "शाम": "evening", "रात": "evening",
    # tamil + tanglish
    "காலை": "morning", "kaalai": "morning", "kalai": "morning",
    "மதியம்": "afternoon", "madhiyam": "afternoon", "mathiyam": "afternoon",
    "மாலை": "evening", "இரவு": "evening", "maalai": "evening", "malai": "evening",
}

SLOT_HINTS_RE = {
    "morning": re.compile(
        r"(?<!\w)(?:morning|mrng|mornin|morn|सुबह|subah|subha|savere|காலை|"
        r"kaalai|kalai|9\s*am|10\s*am|11\s*am|before\s+noon)(?!\w)",
        re.I,
    ),
    "afternoon": re.compile(
        r"(?<!\w)(?:after\s*noon|afternoon|afternun|aftrnoon|aftnoon|दोपहर|"
        r"dopahar|dopehar|மதியம்|madhiyam|mathiyam|12\s*pm|1\s*pm|2\s*pm|3\s*pm|"
        r"noon)(?!\w)",
        re.I,
    ),
    "evening": re.compile(
        r"(?<!\w)(?:evening|evng|eve|evn|शाम|shaam|sham|மாலை|maalai|malai|"
        r"4\s*pm|5\s*pm|6\s*pm|7\s*pm|8\s*pm|raat|रात|night|tonight|இரவு|iravu)(?!\w)",
        re.I,
    ),
}

# Relative day words -> (day offset, priority). Higher priority beats a generic
# word that also matches *inside* a longer phrase ("tomorrow" inside
# "day after tomorrow"); equal priorities resolve by position (last non-negated
# mention wins, which handles corrections like "aaj nahi, kal").
DAY_PATTERNS: list[tuple[re.Pattern, int, int]] = [
    (re.compile(r"(?<!\w)day\s*after\s*(?:tomorrow|tomorow|tommorow|tmrw|tmr)(?!\w)", re.I), 2, 2),
    (re.compile(r"(?<!\w)(?:परसों|परसो|परसूं|parso|parsu|parson)(?!\w)", re.I), 2, 2),
    (re.compile(r"(?<!\w)(?:நாளைக்கு\s*மறுநாள்|மறுநாள்|nalaikku\s*marunal|naliku\s*marunal|marunal)(?!\w)", re.I), 2, 2),
    (re.compile(r"(?<!\w)(?:tomorrow|tomorow|tommorow|tommorrow|tmrw|tmr|2mrw|कल|kal|kall|naliku|nalaiku|naalai|naalaiku)(?!\w)", re.I), 1, 1),
    (re.compile(r"நாளை(?!க்கு)(?!\s*மறுநாள்)", re.I), 1, 1),
    (re.compile(r"(?<!\w)(?:today|2day|tdy|aaj|आज|இன்று|inru|inniku|innaiku)(?!\w)", re.I), 0, 1),
]

_PAST_DAY_RE = re.compile(
    r"(?<!\w)(?:yesterday|yday|बीता\s*कल|நேற்று|nethu)(?!\w)", re.I
)

# English pre-negators precede the negated word ("not today", "don't want morning").
# Indic negators ("nahi", "mat", "नहीं", "வேண்டாம்") follow the negated word ("aaj nahi, kal"),
# so they must NOT negate the following word!
_NEG_BEFORE_RE = re.compile(
    r"(?:not|don'?t|do\s+not|never)\s+$",
    re.I,
)
_NEG_AFTER_RE = re.compile(
    r"^\s*(?:nahi|nhi|nahin|mat|नहीं|नही|मत|இல்லை|வேண்டாம்|not)(?!\w)",
    re.I,
)

WEEKDAY_NAMES = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2, "thursday": 3, "thu": 3, "thur": 3,
    "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
    "सोमवार": 0, "मंगलवार": 1, "बुधवार": 2, "गुरुवार": 3, "शुक्रवार": 4,
    "शनिवार": 5, "रविवार": 6,
    "திங்கள்": 0, "செவ்வாய்": 1, "புதன்": 2, "வியாழன்": 3,
    "வெள்ளி": 4, "சனி": 5, "ஞாயிறு": 6,
}

# explicit absolute dates: 2026-12-24 or 24/12 or 24-12-2026 or 24 Dec
_ISO_DATE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_DMY_DATE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](20\d{2}))?\b")
_DMONTH = re.compile(
    r"\b(\d{1,2})\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
    r"[a-z]*\s*(20\d{2})?\b",
    re.I,
)

PIN_RE = re.compile(r"\b([0-9]{5,6})\b")
INJET_BIAS = dt.timedelta(hours=5, minutes=30)


@dataclass
class ResolvedDate:
    ok: bool
    date: dt.date | None = None
    day_offset: int | None = None
    error: str = ""  # sunday | out_of_range | past | none_found
    ambiguous: bool = False


def ist_now(now_utc: dt.datetime | None = None) -> dt.datetime:
    """Current time shifted to Indian Standard Time (UTC+5:30)."""
    base = now_utc or dt.datetime.now(dt.timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=dt.timezone.utc)
    return base.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30)))


def ist_today(now_utc: dt.datetime | None = None) -> dt.date:
    return ist_now(now_utc).date()


def _is_negated_span(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 20):start]
    after = text[end:min(len(text), end + 18)]
    return bool(_NEG_BEFORE_RE.search(before) or _NEG_AFTER_RE.match(after))


def resolve_day_offset_detail(text: str) -> tuple[int | None, bool]:
    """Return (day_offset, has_multiple_distinct_non_negated).

    Highest-priority day reference wins (unless negated); ties go to the last
    non-negated mention, which handles corrections like 'aaj nahi, kal'.
    """
    t = text or ""
    matches: list[tuple[int, int, int, int]] = []  # (start, end, off, prio)
    for pat, off, prio in DAY_PATTERNS:
        for m in pat.finditer(t):
            if _is_negated_span(t, m.start(), m.end()):
                continue
            matches.append((m.start(), m.end(), off, prio))
    if not matches:
        return None, False

    # Drop inner span matches (e.g. 'tomorrow' inside 'day after tomorrow')
    filtered: list[tuple[int, int, int, int]] = []
    for s, e, off, prio in matches:
        covered = any(
            (os <= s and e <= oe and (os, oe) != (s, e) and op > prio)
            for os, oe, _o, op in matches
        )
        if not covered:
            filtered.append((s, e, off, prio))

    # Last non-negated mention wins for corrections ("tomorrow or day after tomorrow,
    # actually day after tomorrow"); flag ambiguity only if there's an unresolved "or"/"ya"
    filtered.sort(key=lambda x: x[0])
    chosen_off = filtered[-1][2]
    distinct_offs = {x[2] for x in filtered}
    has_or = bool(re.search(r"(?<!\w)(?:or|ya|या|அல்லது)(?!\w)", t, re.I))
    has_correction = bool(re.search(
        r"(?<!\w)(?:actually|instead|nahi|nhi|sorry|wait|make\s+it|change|"
        r"नहीं|अरे|सॉरी|இல்லை)(?!\w)",
        t, re.I,
    ))
    ambiguous = len(distinct_offs) > 1 and has_or and not has_correction
    return chosen_off, ambiguous


def resolve_day_offset(text: str) -> int | None:
    off, _ = resolve_day_offset_detail(text)
    return off


def _clamp_to_window(date: dt.date, today: dt.date, ambiguous: bool = False) -> ResolvedDate:
    delta = (date - today).days
    if delta < 0:
        return ResolvedDate(ok=False, error="past")
    if date.weekday() == 6:  # Sunday (check before range so explicit "Sunday" gets Sunday message)
        return ResolvedDate(ok=False, date=date, error="sunday")
    if delta > 3:
        return ResolvedDate(ok=False, error="out_of_range")
    return ResolvedDate(ok=True, date=date, day_offset=delta, ambiguous=ambiguous)


def resolve_date(text: str, now_utc: dt.datetime | None = None) -> ResolvedDate:
    """Resolve a customer date expression to an allowed delivery date (IST).

    Allowed: today .. today+3, never Sunday.
    """
    today = ist_today(now_utc)
    t = text or ""

    m = _ISO_DATE.search(t)
    if m and not _is_negated_span(t, m.start(), m.end()):
        try:
            d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return ResolvedDate(ok=False, error="out_of_range")
        return _clamp_to_window(d, today)

    m = _DMONTH.search(t)
    if m and not _is_negated_span(t, m.start(), m.end()):
        months = {
            mm: i + 1
            for i, mm in enumerate(
                ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
            )
        }
        try:
            d = dt.date(int(m.group(3) or today.year), months[m.group(2).lower()], int(m.group(1)))
        except ValueError:
            return ResolvedDate(ok=False, error="out_of_range")
        return _clamp_to_window(d, today)

    m = _DMY_DATE.search(t)
    if m and not _is_negated_span(t, m.start(), m.end()):
        day, mon = int(m.group(1)), int(m.group(2))
        year = int(m.group(3)) if m.group(3) else today.year
        try:
            d = dt.date(year, mon, day)
        except ValueError:
            return ResolvedDate(ok=False, error="out_of_range")
        if (d - today).days < -1 and not m.group(3):
            d = d.replace(year=today.year + 1)
        return _clamp_to_window(d, today)

    # weekday names -> last non-negated mention wins
    wd_matches: list[tuple[int, int]] = []
    for name, wd in WEEKDAY_NAMES.items():
        for wm in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", t, re.I):
            if not _is_negated_span(t, wm.start(), wm.end()):
                wd_matches.append((wm.start(), wd))
    if wd_matches:
        wd_matches.sort(key=lambda x: x[0])
        wd = wd_matches[-1][1]
        delta = (wd - today.weekday()) % 7
        if delta == 0:
            delta = 7  # "saturday" said on saturday -> next week (out of window)
        return _clamp_to_window(today + dt.timedelta(days=delta), today)

    off, ambiguous = resolve_day_offset_detail(t)
    if off is not None:
        return _clamp_to_window(today + dt.timedelta(days=off), today, ambiguous=ambiguous)

    if _PAST_DAY_RE.search(t):
        return ResolvedDate(ok=False, error="past")
    return ResolvedDate(ok=False, error="none_found")


def is_slot_available(
    date: dt.date, slot: str, now_utc: dt.datetime | None = None
) -> tuple[bool, str]:
    """Check whether the requested slot is still open on `date` in IST."""
    now = ist_now(now_utc)
    if date < now.date():
        return False, "past_date"
    if date > now.date():
        return True, ""
    cutoff = SLOT_CUTOFF_HOUR_IST.get(slot)
    if cutoff is not None and now.hour >= cutoff:
        return False, "slot_passed"
    return True, ""


def detect_slot(text: str) -> str | None:
    """Return the last non-negated slot mentioned in text."""
    t = text or ""
    hits: list[tuple[int, str]] = []
    for slot, pat in SLOT_HINTS_RE.items():
        for m in pat.finditer(t):
            if not _is_negated_span(t, m.start(), m.end()):
                hits.append((m.start(), slot))
    if not hits:
        return None
    hits.sort(key=lambda x: x[0])
    return hits[-1][1]


def normalize_slot(raw: str | None) -> str | None:
    if not raw:
        return None
    return SLOT_ALIASES.get(str(raw).strip().lower())


def is_valid_pincode(pin: str | None) -> bool:
    """Indian pincodes: exactly 6 digits, first digit 1-9."""
    return bool(re.fullmatch(r"[1-9][0-9]{5}", (pin or "").strip()))


def extract_pincodes(text: str) -> list[str]:
    return [m.group(1) for m in PIN_RE.finditer(text or "")]


# ------------------------------------------------------------------ serviceability

_pincode_cache: dict[str, dict] = {}
_pincode_fail: dict[str, int] = {}


def pincode_serviceable(client, pincode: str) -> tuple[bool | None, dict]:
    """Check TMS serviceability. Returns (tri_state, raw). None = unknown (TMS down).
    Results cached (serviceability rarely changes within a pilot)."""
    pin = (pincode or "").strip()
    if not is_valid_pincode(pin):
        return False, {"valid": False, "serviceable": False}
    cached = _pincode_cache.get(pin)
    if cached is not None and _pincode_fail.get(pin, 0) < 2:
        return bool(cached.get("serviceable")), cached
    try:
        data = client.get_pincode(pin)
        _pincode_cache[pin] = data
        _pincode_fail[pin] = 0
        return bool(data.get("serviceable")), data
    except Exception:
        _pincode_fail[pin] = _pincode_fail.get(pin, 0) + 1
        # fail-open with 'unknown' after repeated TMS errors: we ask customer to
        # confirm and let the TMS validate at write time.
        return None, {}
