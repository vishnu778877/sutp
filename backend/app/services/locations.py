"""Place names Truckstop does not recognise ("The location PUNXSUTAWNY, PA, USA is invalid.").

Customer lists contain typos and local spellings. When Truckstop rejects a stop's city, the posting step asks here for
a corrected spelling and retries once (see orchestrator.post_load). First the common written variants
(Courthouse / Court House, Mt / Mount, Ft / Fort, St / Saint), then the AI model, whose answer is only accepted when it
is a close spelling of the original (a different town is never substituted)."""
import difflib
import re

INVALID_LOCATION = re.compile(r"The location (.+?), ([A-Z]{2}), [A-Z]{3} is invalid", re.I)

_VARIANTS = [
    (r"\bCOURTHOUSE\b", "COURT HOUSE"), (r"\bCOURT HOUSE\b", "COURTHOUSE"),
    (r"^MT\.?\s+", "MOUNT "), (r"^MOUNT\s+", "MT "), (r"^FT\.?\s+", "FORT "), (r"^FORT\s+", "FT "),
    (r"^ST\.?\s+", "SAINT "), (r"^SAINT\s+", "ST "), (r"^STE\.?\s+", "SAINTE "), (r"\bTWP\.?$", "TOWNSHIP"),
    (r"\bHTS\.?$", "HEIGHTS"), (r"\bSPGS\.?$", "SPRINGS"), (r"\bJCT\.?$", "JUNCTION"),
]
MIN_SIMILARITY = 0.75

SPELLING_SYSTEM = """You correct the spelling of a North American city or town name so a freight load board recognises
it. Answer with the official name of the SAME place in the given state/province, spelled as the postal service writes
it (e.g. "PUNXSUTAWNY", PA -> "Punxsutawney"). Never answer a different place. If you do not know the place, return the
name unchanged. Reply as JSON: {"city": "..."}"""


def _keep_case(original: str, fixed: str) -> str:
    return fixed.upper() if original.isupper() else fixed.title()


def written_variant(city: str) -> str | None:
    """The common alternative way of writing the same name, or None."""
    up = re.sub(r"\s+", " ", city.strip().upper())
    for pattern, repl in _VARIANTS:
        new = re.sub(pattern, repl, up)
        if new != up:
            return _keep_case(city.strip(), new)
    return None


def similar(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() >= MIN_SIMILARITY


def ai_spelling(llm, city: str, state: str) -> str | None:
    """The AI's spelling of the same place, accepted only when close to the original (never another town)."""
    try:
        res = llm.generate_json(SPELLING_SYSTEM, f'City: "{city}", state/province: {state}',
                                {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
                                max_tokens=400)
    except Exception:  # no AI available: the load stays failed for a person, nothing is guessed
        return None
    new = str((res.data or {}).get("city") or "").strip() if isinstance(getattr(res, "data", None), dict) else ""
    if not new or new.lower() == city.lower() or not similar(new, city):
        return None
    return _keep_case(city.strip(), new)


def corrected_city(llm, city: str, state: str) -> str | None:
    return written_variant(city) or (ai_spelling(llm, city, state) if llm is not None else None)
