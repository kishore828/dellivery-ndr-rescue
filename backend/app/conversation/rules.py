"""Business rules: IST dates, Sunday restriction, slots, pincodes.

All rules are deterministic and unit-tested; the LLM never decides them.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

SLOTS = ("morning", "afternoon", "evening")
SLOT_ALIASES = {
    # english
    "morning": "morning", "afternoon": "afternoon", "evening": "evening",
    "noon": "afternoon", "night": "evening", "tonight": "evening",
    # hinglish / hindi (roman)
    "subah": "morning", "savere": "morning", "dopahar": "afternoon",
    "shaam": "evening", "sham": "evening", "raat": "evening",
    # devanagari
    "सुबह": "morning", "दोपहर": "afternoon", "शाम": "evening", "रात": "evening",
    # tamil
    "காலை": "morning", "மதியம்": "afternoon", "மாலை": "evening",
    "இரவு": "evening",
}

SLOT_HINTS_RE = {
    "morning": re.compile(
        r"morning|सुबह|subah|காலை|10\s*am|9\s*am|11\s*am|before\s+noon|savere", re.I),
    "afternoon": re.compile(
        r"after\s*noon|afternoon|दोपहर|dopahar|மதியம்|12\s*pm|1\s*pm|2\s*pm|3\s*pm|noon",
        re.I),
    "evening": re.compile(
        r"evening|शाम|shaam|sham|மாலை|4\s*pm|5\s*pm|6\s*pm|7\s*pm|raat|रात|night|tonight",
        re.I),
}

# Relative day words -> (day offset, priority). Higher priority beats a generic
# word that also matches *inside* a longer phrase ("tomorrow" inside
# "day after tomorrow"); equal priorities resolve by position (last mention wins,
# which handles corrections like "aaj nahi, kal").
DAY_PATTERNS: list[tuple[re.Pattern, int, int]] = [
    (re.compile(r"day\s*after\s*tomorrow", re.I), 2, 2),
    (re.compile(r"परसों|परसो|परसूं|\bparso\b|\bparsu\b", re.I), 2, 2),
    (re.compile(r"மறுநாள்", re.I), 2, 2),
    (re.compile(r"\btomorrow\b|कल|\bkal\b", re.I), 1, 1),
    (re.compile(r"நாளை(?!க்கு)(?!\s*மறுநாள்)", re.I), 1, 1),
    (re.compile(r"\btoday\b|\baaj\b|आज|இன்று", re.I), 0, 1),
]

WEEKDAY_NAMES = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
    "सोमवार": 0, "मंगलवार": 1, "बुधवार": 2, "गुरुवार": 3, "शुक्रवार": 4,
    "शनिवार": 5, "रविवार": 6,
    "திங்கள்": 0, "செவ்வாய்": 1, "புதன்": 2, "வியாழன்": 3,
    "வெள்ளி": 4, "சனி": 5, "ஞாயிறு": 6,
}

# explicit absolute dates: 2026-12-24 or 24/12 or 24-12-2026 or 24 Dec
_ISO_DATE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_DMY_DATE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](20\d{2}))?\b")
_DMONTH = re.compile(r"\b(\d{1,2})\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
                     r"[a-z]*\s*(20\d{2})?\b", re.I)

PIN_RE = re.compile(r"\b([0-9]{5,6})\b")
INJET_BIAS = dt.timedelta(hours=5, minutes=30)


@dataclass
class ResolvedDate:
    ok: bool
    date: dt.date | None = None
    day_offset: int | None = None
    error: str = ""  # sunday | out_of_range | past | none_found


def ist_now(now_utc: dt.datetime | None = None) -> dt.datetime:
    """Current time shifted to Indian Standard Time (UTC+5:30)."""
    base = now_utc or dt.datetime.now(dt.timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=dt.timezone.utc)
    return base.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30)))


def ist_today(now_utc: dt.datetime | None = None) -> dt.date:
    return ist_now(now_utc).date()


def resolve_day_offset(text: str) -> int | None:
    """Highest-priority day reference wins; ties go to the last mention.

    Candidates are ranked by (-priority, -position) and the minimum wins:
    higher priority first, then the latest occurrence in the text.
    """
    best: tuple[int, int] | None = None
    found = None
    for pat, off, prio in DAY_PATTERNS:
        for m in pat.finditer(text or ""):
            cand = (-prio, -m.start())
            if best is None or cand < best:
                best = cand
                found = off
    return found


def _clamp_to_window(date: dt.date, today: dt.date) -> ResolvedDate:
    delta = (date - today).days
    if delta < 0:
        return ResolvedDate(ok=False, error="past")
    if delta > 3:
        return ResolvedDate(ok=False, error="out_of_range")
    if date.weekday() == 6:  # Sunday
        return ResolvedDate(ok=False, date=date, error="sunday")
    return ResolvedDate(ok=True, date=date, day_offset=delta)


def resolve_date(text: str, now_utc: dt.datetime | None = None) -> ResolvedDate:
    """Resolve a customer date expression to an allowed delivery date (IST).

    Allowed: today .. today+3, never Sunday.
    """
    today = ist_today(now_utc)
    t = text or ""

    m = _ISO_DATE.search(t)
    if m:
        try:
            d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return ResolvedDate(ok=False, error="out_of_range")
        return _clamp_to_window(d, today)

    m = _DMONTH.search(t)
    if m:
        months = {mm: i + 1 for i, mm in enumerate(
            ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
             "nov", "dec"])}
        try:
            d = dt.date(int(m.group(3) or today.year), months[m.group(2).lower()],
                        int(m.group(1)))
        except ValueError:
            return ResolvedDate(ok=False, error="out_of_range")
        return _clamp_to_window(d, today)

    m = _DMY_DATE.search(t)
    if m:
        day, mon = int(m.group(1)), int(m.group(2))
        year = int(m.group(3)) if m.group(3) else today.year
        try:
            d = dt.date(year, mon, day)
        except ValueError:
            return ResolvedDate(ok=False, error="out_of_range")
        if (d - today).days < -1 and not m.group(3):
            d = d.replace(year=today.year + 1)
        return _clamp_to_window(d, today)

    # weekday names -> next occurrence within window
    for name, wd in WEEKDAY_NAMES.items():
        if re.search(rf"\b{name}\b", t, re.I):
            delta = (wd - today.weekday()) % 7
            if delta == 0:
                delta = 7  # "saturday" said on saturday -> next week (out of window)
            return _clamp_to_window(today + dt.timedelta(days=delta), today)

    off = resolve_day_offset(t)
    if off is None:
        return ResolvedDate(ok=False, error="none_found")
    return _clamp_to_window(today + dt.timedelta(days=off), today)


def detect_slot(text: str) -> str | None:
    t = (text or "").lower()
    for slot, pat in SLOT_HINTS_RE.items():
        if pat.search(t):
            return slot
    return None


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
