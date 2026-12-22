"""Normalization: raw extracted strings -> canonical typed values, plus candidate resolution/conflict detection.
Never invents values: unparseable input normalizes to None (and the validator reports it)."""
import re
from datetime import date, datetime, timedelta
from typing import Any
from dateutil import parser as dparser

US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
    "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME",
    "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO",
    "montana": "MT", "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
    "new york": "NY", "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", "tennessee": "TN",
    "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC",
}
CA_PROVINCES = {
    "alberta": "AB", "british columbia": "BC", "manitoba": "MB", "new brunswick": "NB", "newfoundland and labrador": "NL",
    "nova scotia": "NS", "ontario": "ON", "prince edward island": "PE", "quebec": "QC", "québec": "QC", "saskatchewan": "SK",
    "northwest territories": "NT", "nunavut": "NU", "yukon": "YT",
}
MX_STATES = {"aguascalientes": "AGU", "baja california": "BCN", "chihuahua": "CHH", "coahuila": "COA", "jalisco": "JAL",
             "nuevo leon": "NLE", "nuevo león": "NLE", "sonora": "SON", "tamaulipas": "TAM", "guanajuato": "GUA",
             "queretaro": "QUE", "querétaro": "QUE", "puebla": "PUE", "veracruz": "VER", "yucatan": "YUC"}
US_CODES = set(US_STATES.values())
CA_CODES = set(CA_PROVINCES.values())
MX_CODES = set(MX_STATES.values())
COUNTRIES = {"us": "US", "usa": "US", "united states": "US", "united states of america": "US", "u.s.": "US", "u.s.a.": "US",
             "ca": "CA", "can": "CA", "canada": "CA", "mx": "MX", "mex": "MX", "mexico": "MX", "méxico": "MX"}


def _s(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def norm_text(v):
    s = _s(v)
    return re.sub(r"\s+", " ", s) if s else None


def norm_country(v):
    s = _s(v)
    if not s:
        return None
    return COUNTRIES.get(s.lower().rstrip("."), s.upper() if len(s) == 2 else None)


def norm_state(v):
    s = _s(v)
    if not s:
        return None
    k = s.lower().rstrip(".")
    for table in (US_STATES, CA_PROVINCES, MX_STATES):
        if k in table:
            return table[k]
    up = s.upper().rstrip(".")
    if up in US_CODES | CA_CODES | MX_CODES:
        return up
    return None  # unknown -> validator reports invalid


def state_country(state: str | None) -> str | None:
    if not state:
        return None
    if state in US_CODES:
        return "US"
    if state in CA_CODES:
        return "CA"
    if state in MX_CODES:
        return "MX"
    return None


def norm_zip(v):
    s = _s(v)
    if not s:
        return None
    s = s.upper().replace(" ", "")
    m = re.fullmatch(r"(\d{5})(?:-?(\d{4}))?", s)
    if m:
        return m.group(1) + (f"-{m.group(2)}" if m.group(2) else "")
    if re.fullmatch(r"[A-Z]\d[A-Z]\d[A-Z]\d", s):
        return s[:3] + " " + s[3:]
    return None


def norm_phone(v):
    s = _s(v)
    if not s:
        return None
    digits = re.sub(r"\D", "", s)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return None


def norm_number(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().lower()
    if not s:
        return None
    mult = 1.0
    if re.search(r"\d\s*k\b", s) and "lb" not in s.replace("k", "", 1)[:0]:
        mult = 1000.0
    # thousands may be grouped with commas or spaces ("40,000", "3 831.80 Lbs" from a European packing list)
    m = re.search(r"-?\d{1,3}(?:[   ]\d{3})+(?:\.\d+)?(?![\d,])", s) or re.search(r"-?\d[\d,]*\.?\d*", s)
    if not m:
        return None
    try:
        val = float(re.sub(r"[,\s  ]", "", m.group(0)))
    except ValueError:
        return None
    return val * mult


def norm_weight(v) -> float | None:
    """-> pounds. Handles '40,000 lbs', '40k', '18 tons', '18000 kg'."""
    n = norm_number(v)
    if n is None:
        return None
    s = str(v).lower() if not isinstance(v, (int, float)) else ""
    if re.search(r"\b(kg|kgs|kilo)", s):
        return round(n * 2.20462, 2)
    if re.search(r"\bton", s) and not re.search(r"\blb", s):
        return n * 2000.0
    return n


def norm_dimension(v) -> float | None:
    """-> feet (the unit documented for load length; configurable in mapping config). Accepts inches/feet notation."""
    if isinstance(v, (int, float)):
        return float(v)
    s = _s(v)
    if not s:
        return None
    s = s.lower()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:'|ft|feet|foot)\s*(?:(\d+(?:\.\d+)?)\s*(?:\"|in|inch|inches))?", s)
    if m:
        return round(float(m.group(1)) + (float(m.group(2)) / 12 if m.group(2) else 0), 2)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:\"|in|inch|inches)", s)
    if m:
        return round(float(m.group(1)) / 12, 2)
    return norm_number(s)


def norm_int(v):
    n = norm_number(v)
    if n is None:
        return None
    return int(round(n))


_RELATIVE_DAY = re.compile(r"(?:pick\s*up\s+|pu\s+)?(today|tonight|asap|now|ready(?:\s+now|\s+today)?|tomorrow|tmrw|tmr)[.!]*")


_RANGE = re.compile(r"\s+(?:-|–|—|to|thru|through|until)\s+", re.I)  # "A - B": a date window
_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_WEEKDAY = re.compile(r"\b(mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?|sat(?:urday)?"
                      r"|sun(?:day)?)\b\.?", re.I)
_MONTH_WORD = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\b", re.I)


def norm_date(v, ref: date | None = None) -> str | None:
    """-> ISO date. Missing year -> next occurrence on/after the email's received date (`ref`)."""
    s = _s(v)
    if not s:
        return None
    from ..timeutil import business_today
    ref = ref or business_today()
    low = s.strip().lower()
    alts = re.split(r"\s+or\s+", low)
    if len(alts) > 1:  # "Ready today or tomorrow": the earliest day it can load
        for a in alts:
            d = norm_date(re.sub(r"^ready\s+", "", a), ref)
            if d:
                return d
        return None
    win = _RANGE.split(s.strip(), maxsplit=1)
    if len(win) == 2:  # a pickup window "12/17/2026 00:00 - 12/24/2026 00:00" (shipper portals, bid boards)
        a, b = norm_date(win[0], ref), norm_date(win[1], ref)
        if a and b and b >= a:
            today = business_today().isoformat()
            # not open yet: its first day; open now: today (the truck can load today); already closed: its first day
            # (then flagged as a pickup in the past)
            return a if a >= today else (today if b >= today else a)
    if re.fullmatch(r"(?:pu\s+|pick\s*up\s+)?(?:by\s+)?(?:the\s+)?(?:end\s+of\s+(?:the\s+)?week|eow)[.!]*", low):
        return (ref + timedelta(days=(4 - ref.weekday()) % 7)).isoformat()  # "PU by end of week": that Friday
    rel = _RELATIVE_DAY.fullmatch(low)
    if rel:  # "today", "tonight", "Ready" (= ready to load now), "tomorrow": relative to the day the email arrived
        return (ref + timedelta(days=1 if rel.group(1) in ("tomorrow", "tmrw", "tmr") else 0)).isoformat()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return date.fromisoformat(s).isoformat()
        except ValueError:
            return None
    has_year = bool(re.search(r"\b(19|20)\d{2}\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{2}\b", s))
    has_month = bool(_MONTH_WORD.search(s) or re.search(r"\b\d{1,2}[/.-]\d{1,2}\b", s))
    wd = _WEEKDAY.search(s)
    if wd and not has_month and not re.search(r"\d", s):  # "Monday", "pickup Wed": the next such day from the email date
        target = _WEEKDAYS.index(wd.group(1).lower()[:3])
        return (ref + timedelta(days=(target - ref.weekday()) % 7)).isoformat()
    try:  # no month written ("week of the 14th"): the email's month, not January
        d = dparser.parse(s, default=datetime(ref.year, ref.month, 1), dayfirst=False, fuzzy=True).date()
    except (ValueError, OverflowError, TypeError):
        return None
    if not has_month and not has_year and d < ref:  # "the 3rd" written on Dec 7 = Jan 3
        nxt = date(ref.year + (ref.month == 12), ref.month % 12 + 1, 1)
        try:
            return nxt.replace(day=d.day).isoformat()
        except ValueError:
            return None
    if not has_year and d < ref:
        try:
            d = d.replace(year=d.year + 1)
        except ValueError:
            return None
    return d.isoformat()


def norm_time(v):
    s = _s(v)
    if not s:
        return None
    s = s.strip().lower()
    if s in ("fcfs", "asap", "anytime", "any time"):
        return None
    m = re.fullmatch(r"(\d{1,2})(?::?(\d{2}))?\s*(am|pm|a|p)?(?:\s*[a-z]{2,4})?", s)
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap:
        if h > 12 or h == 0:
            return None
        if ap.startswith("p") and h != 12:
            h += 12
        if ap.startswith("a") and h == 12:
            h = 0
    if h > 23 or mi > 59:
        return None
    return f"{h:02d}:{mi:02d}"


def is_overnight(early: str | None, late: str | None) -> bool:
    """'UNLOAD 10 PM - 5 AM ONLY': a window that starts in the evening and ends the next morning (HH:MM strings)."""
    return bool(early and late and late < early and early >= "18:00" and late <= "09:00")


def afternoon_end(early: str | None, late: str | None, late_raw: str | None) -> str | None:
    """Business hours written without AM/PM ('8-4', '6:30 - 4:30') end in the afternoon. When the end time is earlier
    than the start, has no explicit AM, and adding 12 hours makes a sensible window, return the PM end time
    ('04:00' -> '16:00'); otherwise None (leave it for a person)."""
    if not early or not late or late >= early:
        return None
    if re.search(r"\d\s*a\.?m?\b|\d\s*a\b", (late_raw or "").lower()):
        return None
    h, m = int(late[:2]), late[3:]
    if not 1 <= h <= 11:
        return None
    pm = f"{h + 12:02d}:{m}"
    return pm if pm > early else None


def norm_currency(v):
    s = _s(v)
    if not s:
        return None
    s = s.upper()
    if s in ("$", "USD", "US$", "US DOLLAR", "DOLLARS"):
        return "USD"
    if s in ("CAD", "C$", "CA$"):
        return "CAD"
    if s in ("MXN", "MX$"):
        return "MXN"
    return None


def norm_rate_type(v):
    s = _s(v)
    if not s:
        return None
    s = s.lower()
    if "mile" in s or "/mi" in s or "rpm" in s:
        return "per_mile"
    # one price for the whole truck, however the customer's system words it ("Truckload based", "Bid", "Line Haul")
    if any(w in s for w in ("flat", "all", "total", "truckload", "per load", "load based", "line haul", "linehaul",
                            "bid", "spot", "contract", "lump", "ftl", "fixed")):
        return "flat"
    if "mile" in s or "/mi" in s or "per mile" in s:
        return "per_mile"
    return s[:40]


_STREET_WORDS = {"street": "St", "avenue": "Ave", "road": "Rd", "drive": "Dr", "boulevard": "Blvd", "lane": "Ln",
                 "highway": "Hwy", "parkway": "Pkwy", "court": "Ct", "place": "Pl", "suite": "Ste"}


def norm_address(v):
    """'150 Pulaski Street,,' and '150 Pulaski St' are the same address: tidy punctuation, abbreviate street words."""
    s = norm_text(v)
    if not s:
        return None
    s = re.sub(r"\s*,\s*(,\s*)+", ", ", s).strip(" ,.;")
    s = re.sub(r"\b(" + "|".join(_STREET_WORDS) + r")\b\.?", lambda m: _STREET_WORDS[m.group(1).lower()], s, flags=re.I)
    return re.sub(r"\b(St|Ave|Rd|Dr|Blvd|Ln|Hwy|Pkwy|Ct|Pl|Ste)\.", r"\1", s) or None


def norm_equipment(v, synonyms: dict[str, int] | None = None) -> str | None:
    """Keep the cleaned text; ID mapping is done in the Truckstop mapping layer (never a free string at the API)."""
    return norm_text(v)


NORMALIZERS = {
    "weight": norm_weight, "length": norm_dimension, "width": norm_dimension, "height": norm_dimension,
    "truck_quantity": norm_int, "pallet_count": norm_int, "piece_count": norm_int,
    "rate": norm_number, "all_in_rate": norm_number, "currency": norm_currency, "rate_type": norm_rate_type,
    "equipment_type": norm_equipment,
}
for _p in ("pickup", "delivery"):
    NORMALIZERS.update({
        f"{_p}_state": norm_state, f"{_p}_zip": norm_zip, f"{_p}_country": norm_country,
        f"{_p}_early_time": norm_time, f"{_p}_late_time": norm_time, f"{_p}_contact_phone": norm_phone,
        f"{_p}_address": norm_address,
    })


def normalize_value(key: str, raw: Any, ref: date | None = None):
    if key.endswith("_date"):
        return norm_date(raw, ref)
    fn = NORMALIZERS.get(key, norm_text)
    return fn(raw)


def raw_present(raw: Any) -> bool:
    return raw is not None and str(raw).strip() != ""


# several values are a list, not a disagreement: contacts to call, and a load's several reference numbers
# ("Shipment ID FBA1B0BMG0V1 / Amazon Reference 2J8ELY2I", "PTMX # 61419335 / Load ID 180-2026-27849-0")
_ALTERNATIVES = re.compile(r"_contact_(name|phone|email)$|^customer_load_reference$|_reference$")
# free-text fields where every statement applies ("NO TARP!!" + "ALL LOADS REQUIRE DRIVER TO BRING DUNNAGE!"): join them
_COMBINE = {"equipment_requirements", "special_instructions", "load_notes", "rate_notes"}


# flatbed-family trailers a carrier can swap for one another: flatbed, step deck, conestoga, double drop, maxi,
# flatbed-or-step-deck, flatbed air-ride, flatbed with sides, step deck conestoga, landoll, extendable flatbed
OPEN_DECK_IDS = {12, 37, 78, 9, 27, 16, 59, 18, 72, 22, 13}


def _open_deck_alternatives(values: list) -> bool:
    from .truckstop.mapping import map_equipment, merged_mapping
    m = merged_mapping(None)
    ids = [map_equipment(str(v), m) for v in values]
    return all(i in OPEN_DECK_IDS for i in ids)


def resolve_candidates(key: str, candidates: list[dict], ref: date | None = None) -> dict:
    """candidates: [{value, source, confidence, evidence}] -> resolved field.
    Conflict = two or more candidates whose *normalized* values differ. We never pick a winner on conflict."""
    normed = []
    for c in candidates:
        if not raw_present(c.get("value")):
            continue
        nv = normalize_value(key, c["value"], ref)
        normed.append({**c, "raw": c["value"], "value": nv})
    usable = [c for c in normed if c["value"] is not None]
    unparseable = [c for c in normed if c["value"] is None]
    if not normed:
        return {"value": None, "confidence": None, "source": None, "evidence": None, "conflict": False, "candidates": []}
    distinct = {}
    for c in usable:
        distinct.setdefault(str(c["value"]).lower(), []).append(c)
    if len(distinct) > 1 and key in _COMBINE:
        parts = []
        for c in usable:  # in the order given: the load's own line first, then the email-wide statements
            if not any(str(c["value"]).lower() in p.lower() for p in parts):
                parts = [p for p in parts if p.lower() not in str(c["value"]).lower()] + [str(c["value"])]
        cl = [{"value": c["value"], "source": c.get("source"), "confidence": c.get("confidence"), "evidence": c.get("evidence")}
              for c in usable]
        return {"value": "; ".join(parts), "confidence": min(c.get("confidence") or 0 for c in usable),
                "source": usable[0].get("source"), "evidence": usable[0].get("evidence"), "conflict": False, "candidates": cl}
    if len(distinct) > 1 and key == "equipment_type" and _open_deck_alternatives([c["value"] for c in usable]):
        # "ALL LOADS FIT A STANDARD 48 FOOT FLATBED" + this row's "S - STEPDECK" option: the load accepts either trailer,
        # which Truckstop has as one type ("Flatbed or Step Deck"). Van vs reefer etc. stays a conflict for a person.
        vals = list(dict.fromkeys(str(c["value"]) for c in usable))
        cl = [{"value": c["value"], "source": c.get("source"), "confidence": c.get("confidence"), "evidence": c.get("evidence")}
              for c in usable]
        ev = " / ".join(dict.fromkeys(str(c.get("evidence")) for c in usable if c.get("evidence")))
        return {"value": " or ".join(vals), "confidence": min(c.get("confidence") or 0 for c in usable),
                "source": usable[0].get("source"), "evidence": ev[:2000] or None, "conflict": False, "candidates": cl}
    if len(distinct) > 1 and _ALTERNATIVES.search(key):
        # "Contact: Luis 949-835-0242 / Flavio 949-835-0246" lists people to call, not a disagreement: use the first, keep all
        cl = [{"value": c["value"], "source": c.get("source"), "confidence": c.get("confidence"), "evidence": c.get("evidence")}
              for c in usable]
        return {"value": usable[0]["value"], "confidence": usable[0].get("confidence"), "source": usable[0].get("source"),
                "evidence": usable[0].get("evidence"), "conflict": False, "candidates": cl}
    if len(distinct) > 1:
        return {"value": None, "confidence": min(c.get("confidence") or 0 for c in usable), "source": None, "evidence": None,
                "conflict": True, "candidates": [{"value": c["value"], "source": c.get("source"),
                                                  "confidence": c.get("confidence"), "evidence": c.get("evidence")} for c in usable]}
    if usable:
        best = max(usable, key=lambda c: c.get("confidence") or 0)
        # agreement across independent sources slightly boosts confidence
        conf = best.get("confidence") or 0
        if len(usable) > 1:
            conf = min(1.0, conf + 0.05)
        return {"value": best["value"], "confidence": conf, "source": best.get("source"), "evidence": best.get("evidence"),
                "conflict": False, "candidates": [{"value": c["value"], "source": c.get("source"),
                                                   "confidence": c.get("confidence"), "evidence": c.get("evidence")} for c in usable]}
    # only unparseable values: keep the raw text so the reviewer sees it, flagged invalid by the validator
    c = unparseable[0]
    return {"value": None, "confidence": c.get("confidence"), "source": c.get("source"), "evidence": c.get("evidence"),
            "conflict": False, "invalid_raw": c["raw"], "candidates": [{"value": c["raw"], "source": c.get("source"),
                                                                         "confidence": c.get("confidence"), "evidence": c.get("evidence")}]}
