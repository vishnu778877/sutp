"""Internal normalized load -> official Truckstop `POST /loadmanagement/v2/load` payload.

Property names/casing follow the documented request example exactly (note the documented mixed casing:
`postasuserID`, `Dimensional`, `LoadActionAttributes`, `LoadLabel`). Nothing is sent that is not in the docs.
Values that the docs do not define (stop `type` codes, loadActionId) come from the editable mapping config and are
flagged UNVERIFIED in the README until confirmed against the live account.
"""
import copy
import re
from datetime import date as _date, timedelta as _timedelta
from typing import Any
import jsonschema
from .reference import (COMMODITY_BY_ID, DEFAULT_COMMODITY_SYNONYMS, DEFAULT_EQUIPMENT_SYNONYMS, EQUIPMENT_BY_ID,
                        EQUIPMENT_OPTIONS)

DEFAULT_MAPPING = {
    "equipment_synonyms": DEFAULT_EQUIPMENT_SYNONYMS,
    "commodity_synonyms": DEFAULT_COMMODITY_SYNONYMS,
    # Used only when the load has no commodity text at all. null => commodity mandatory (review).
    "default_commodity_id": None,
    # The loadNumber carriers see on Truckstop. "auto": the organization's series digit + the last three digits of the
    # load number (series 1: LD-002318 -> 1318), or B4B4-LD-002318 for an organization without a series.
    # "four_digit": the same, but the last four digits when there is no series. "prefixed": always B4B4-LD-002318.
    "load_number_style": "auto",
    "transportation_mode_id": 1,  # 1 = TL (Transportation Modes table)
    "stop_type_ids": {"pickup": 1, "delivery": 2},  # docs show 1 and 2 in the example; confirm on your account
    "load_action": {"loadActionId": "4", "loadActionOption": "PostOnly"},  # from the documented example
    "default_pickup_window": {"early": "00:00", "late": "23:59"},  # used when a date has no times
    "dimension_unit": "feet",  # values are sent as-is in this unit; docs do not state units - confirm
    "default_currency": "USD",
    "send_load_label": True,
    # Truckstop's equipment options (reference table: 1 T Tarp, 2 Z Hazmat, 3 X Pallet Exchange, 5 2 Team, 11 ! Expedited).
    # A keyword also matches its plural / -ed / -ing form ("tarps", "tarped", "tarping"); "no tarps" does not count.
    "option_keywords": {"tarp": 1, "trp": 1, "hazmat": 2, "haz mat": 2, "haz-mat": 2, "haz": 2, "hazardous": 2,
                        "team": 5, "team driver": 5, "expedite": 11, "expedited": 11, "hot load": 11,
                        "pallet exchange": 3, "pallets exchange": 3, "pallet xchange": 3, "pallet xchg": 3,
                        "pallet exch": 3, "exchange pallet": 3},
}

def series_number(series: int, n: int) -> str:
    """Always four digits: a one-digit series keeps three digits of the counter (series 1 -> 1318), a two-digit agent
    code keeps two (code 22 -> 2218). The counter part repeats after 999 / 99; the daily clear keeps that safe."""
    if series >= 10:
        return f"{series}{n % 100:02d}"
    return f"{series}{n % 1000:03d}"


def truckstop_load_number(org_id, internal_load_id: str, mapping_cfg: dict | None = None, series: int | None = None) -> str:
    """The `loadNumber` we send to Truckstop, which is also what reconciliation searches for. Internal ids restart at
    LD-000001 per organization, but organizations (and a fresh database) can share one Truckstop account, so by default a
    short organization prefix keeps the number unique there. With load_number_style "four_digit" the number is just the
    last four digits (LD-002318 -> 2318). An organization with a load series gets its own numbers instead: series 1 ->
    1318, series 2 -> 2318 (the last three digits repeat after 999; the daily clear keeps that safe)."""
    style = (mapping_cfg or {}).get("load_number_style") or "auto"
    m = re.search(r"(\d+)$", internal_load_id or "")
    if m and style != "prefixed":
        n = int(m.group(1))
        if series:
            return series_number(series, n)
        if style == "four_digit":
            return f"{n % 10000:04d}"
    return f"{str(org_id).replace('-', '')[:4].upper()}-{internal_load_id}"


DIMENSION_INTEGER_FIELDS = ("palletCount", "pieceCount")  # Truckstop: "Input string '22.0' is not a valid integer"

# JSON Schema for the request body, derived from the documented example/structure.
PAYLOAD_SCHEMA = {
    "type": "object",
    "required": ["equipmentAttributes", "commodityId", "loadStops"],
    "additionalProperties": False,
    "properties": {
        "postasuserID": {"type": "string"},
        "equipmentAttributes": {
            "type": "object", "required": ["equipmentTypeId", "transportationModeId"], "additionalProperties": False,
            "properties": {
                "equipmentTypeId": {"type": "integer"},
                "equipmentOptions": {"type": "array", "items": {"type": "integer"}},
                "transportationModeId": {"type": "integer"},
                "otherEquipmentNeeds": {"type": "string"},
            }},
        "commodityId": {"type": "integer"},
        "freightClassId": {"type": "integer"},
        "loadStops": {
            "type": "array", "minItems": 2, "maxItems": 20,
            "items": {
                # dates are optional per stop: the posting policy may keep the delivery date internal (verified on
                # staging: Truckstop accepts a delivery stop without dates). The pickup date is a hard requirement upstream.
                "type": "object", "required": ["type", "sequence", "location"],
                "additionalProperties": False,
                "properties": {
                    "type": {"type": "integer"}, "sequence": {"type": "integer", "minimum": 1},
                    "earlyDateTime": {"type": "string"}, "lateDateTime": {"type": "string"},
                    "location": {
                        "type": "object", "required": ["city", "state", "countryCode"], "additionalProperties": False,
                        "properties": {**{k: {"type": "string"} for k in
                                          ("locationName", "city", "state", "streetAddress1", "streetAddress2", "postalCode")},
                                       "countryCode": {"enum": ["USA", "MEX", "CAN"]}}},
                    "contactName": {"type": "string"}, "contactPhone": {"type": "string"},
                    "stopNotes": {"type": "string"}, "referenceNumbers": {"type": "array", "items": {"type": "string"}},
                }}},
        "note": {"type": "string"},
        "loadNumber": {"type": "string"},
        "loadTrackingRequired": {"type": "boolean"},
        "rateAttributes": {
            "type": "object", "additionalProperties": False,
            "properties": {"postedAllInRate": {
                "type": "object", "required": ["amount", "currencyCode"], "additionalProperties": False,
                "properties": {"amount": {"type": "number", "minimum": 0}, "currencyCode": {"type": "string"}}}}},
        "Dimensional": {"type": "object", "additionalProperties": False,
                        "properties": {**{k: {"type": "number", "minimum": 0} for k in
                                          ("length", "width", "height", "weight", "cube")},
                                       **{k: {"type": "integer", "minimum": 0} for k in DIMENSION_INTEGER_FIELDS}}},
        "LoadActionAttributes": {"type": "object", "required": ["loadActionId", "loadActionOption"],
                                 "additionalProperties": False,
                                 "properties": {"loadActionId": {"type": "string"}, "loadActionOption": {"type": "string"}}},
        "LoadLabel": {"type": "string"},
        "tenderNotes": {"type": "string"},
        "loadReferenceNumbers": {"type": "array", "items": {"type": "string"}},
    },
}


def merged_mapping(cfg: dict | None) -> dict:
    out = copy.deepcopy(DEFAULT_MAPPING)
    for k, v in (cfg or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


def _clean(s: str | None) -> str:
    return re.sub(r"[^a-z0-9 /'-]", "", (s or "").lower()).strip()


# Truckstop's own "either" equipment types: a load that accepts a flatbed or a step deck is posted as "Flatbed or Step
# Deck" (FSD) so both kinds of carrier see it, instead of picking one of them.
EQUIPMENT_COMBOS = {
    frozenset({12, 37}): 16,       # Flatbed or Step Deck
    frozenset({12, 43}): 48,       # Flatbed or Van
    frozenset({43, 31}): 53,       # Van or Reefer
    frozenset({12, 43, 31}): 17,   # Flatbed, Van, or Reefer
    frozenset({12, 37, 43}): 62,   # Flatbed, Step Deck, or Van
    frozenset({37, 32}): 66,       # Step Deck or Removable Gooseneck
}
_ALT_SPLIT = re.compile(r"\s+or\s+|\s*,\s*|\s+and\s+|\s*&\s*|\s*\+\s*")


def _map_single(t: str, syn: dict) -> int | None:
    if t in syn:
        return syn[t]
    for i, (code, desc) in EQUIPMENT_BY_ID.items():
        if t == code.lower() or t == _clean(desc):
            return i
    return None


def _whole_word(s: str, syn: dict) -> int | None:
    for k in sorted(syn, key=len, reverse=True):
        if len(k) > 2 and re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", s):
            return syn[k]
    return None


def combine_equipment(ids: list[int]) -> int | None:
    """Several accepted trailer types -> one Truckstop type: an exact 'either' type, else the best 'either' type for
    the first two, else the first type named (the customer's main choice)."""
    uniq = list(dict.fromkeys(ids))
    if not uniq:
        return None
    if len(uniq) == 1:
        return uniq[0]
    exact = EQUIPMENT_COMBOS.get(frozenset(uniq))
    if exact:
        return exact
    for size in range(len(uniq) - 1, 1, -1):  # FB/SD/Conestoga/Curtainside -> the combo of the ones Truckstop has together
        for combo, cid in EQUIPMENT_COMBOS.items():
            if len(combo) == size and combo <= set(uniq):
                return cid
    return uniq[0]


def map_equipment(text: str | None, mapping: dict) -> int | None:
    """Text -> official equipmentTypeId; matches a synonym, an official code, or an official description. Alternatives
    ("48' FLATBED or STEPDECK", "FB/SD/C/CS") become Truckstop's matching 'either' type."""
    t = _clean(text)
    if not t:
        return None
    syn = {k.lower(): v for k, v in mapping["equipment_synonyms"].items()}
    hit = _map_single(t, syn)
    if hit is not None:
        return hit
    coded, _ = code_options(text)  # 'FT' = Flatbed with Tarp, 'VZ' = Van hazmat
    if coded is not None:
        return coded
    # ocean-container codes from drayage emails: "1X40HQ", "40HC", "20GP", "45' HQ"
    if _CONTAINER_CODE.search(t):
        return syn.get("container", 8)
    # real wording: "53ft flatbed", "Reefer 53'", "dry van/reefer", "Flatbed w/ tarps": drop the trailer length, the
    # count and accessories, then try again
    s = re.sub(r"\bw/.*$", "", t)
    s = re.sub(r"(?<![a-z0-9])\d+\s*x\s*", "", s)
    s = re.sub(r"(?<![a-z0-9])\d{1,2}\s*(?:ft|foot|feet|')?(?![a-z0-9])", " ", s)
    s = re.sub(r"\s+", " ", s.replace("/", " or ")).strip(" -'")
    hit = _map_single(s, syn)
    if hit is not None:
        return hit
    parts = [p.strip(" -'") for p in _ALT_SPLIT.split(s) if p.strip(" -'")]
    if len(parts) > 1:  # alternatives: every part that names a trailer type counts
        ids = [i for i in (_map_single(p, syn) or _whole_word(p, syn) for p in parts) if i is not None]
        if ids:
            return combine_equipment(ids)
    return _whole_word(s, syn)


_CONTAINER_CODE = re.compile(r"(?<![a-z0-9])(?:\d+\s*x\s*)?(?:20|40|45)\s*'?\s*(?:ft\s*)?(?:hq|hc|gp|dv|st|rf|ot|fr)(?![a-z0-9])")


def map_commodity(text: str | None, mapping: dict) -> int | None:
    t = _clean(text)
    if not t:
        return mapping.get("default_commodity_id")
    syn = {k.lower(): v for k, v in mapping["commodity_synonyms"].items()}
    if t in syn:
        return syn[t]
    for i, name in COMMODITY_BY_ID.items():
        if t == _clean(name):
            return i
    # whole-word synonym inside a longer description ("paper products", "Paper rolls", "palletized auto parts");
    # the longest synonym wins so "steel coils" beats "steel"
    for k in sorted(syn, key=len, reverse=True):
        if re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", t) and len(k) > 2:
            return syn[k]
    return None


OPTION_CODES = {"T": 1, "Z": 2, "X": 3, "2": 5, "!": 11}  # Truckstop's option codes, as load boards write them
_CODE_LIST = re.compile(r"[TZX2!](?:[\s,/+&]*[TZX2!])*")


def code_options(text: str | None) -> tuple[int | None, list[int]]:
    """Load-board shorthand: a trailer code followed by option codes, e.g. 'FT' = Flatbed + Tarp, 'VZ' = Van + Hazmat,
    'F2' = Flatbed + Team, 'SDT' = Step Deck + Tarp. Only the whole field counts, and an official equipment code always
    wins (so 'SD' stays Step Deck). Returns (equipmentTypeId or None, option ids)."""
    from .reference import EQUIPMENT_TYPES
    t = (text or "").strip().upper()
    codes = {c: i for i, c, _ in EQUIPMENT_TYPES}
    if not t or t in codes:
        return None, []
    m = re.fullmatch(r"([A-Z]{1,4})([TZX2!]{1,3})", t)
    if not m or m.group(1) not in codes:
        return None, []
    return codes[m.group(1)], list(dict.fromkeys(OPTION_CODES[c] for c in m.group(2)))


def map_options(*texts: str | None, mapping: dict) -> list[int]:
    blob = " ".join(_clean(t) for t in texts if t)
    ids = []
    for kw, oid in mapping["option_keywords"].items():
        # a keyword counts (also as "tarps", "tarped", "tarping") unless negated right before it ("no tarps needed",
        # "not hazmat", "without team")
        if oid not in ids and re.search(rf"(?<!\bno )(?<!\bnot )(?<!\bwithout )(?<!\bnon )(?<!\bnon-)\b{re.escape(kw)}"
                                        rf"(?:s|es|d|ed|ing)?\b", blob):
            ids.append(oid)
    return ids


def requirement_codes(text: str | None) -> list[int]:
    """An equipment-requirements field that is only option codes ('T', 'T, Z', 'TZ') -> those options."""
    t = (text or "").strip().upper()
    if not t or not _CODE_LIST.fullmatch(t):
        return []
    return list(dict.fromkeys(OPTION_CODES[c] for c in t if c in OPTION_CODES))


COUNTRY_CODES = {"US": "USA", "USA": "USA", "CA": "CAN", "CAN": "CAN", "MX": "MEX", "MEX": "MEX"}


def state_country(state: str | None) -> str | None:
    """'AB' (Alberta) is in Canada: an email that names only the province must not be posted as 'AB, USA'."""
    from ..normalization import state_country as _sc
    return _sc((state or "").strip().upper() or None)


def country_code(value: str | None) -> str:
    """Truckstop accepts only USA / MEX / CAN (3 letters); internal data uses ISO-2. Blank defaults to USA."""
    return COUNTRY_CODES.get((value or "US").strip().upper(), (value or "").strip().upper())


def _dt(date: str, t: str) -> str:
    return f"{date}T{t}:00"


def build_payload(flat: dict, *, internal_load_id: str, mapping_cfg: dict | None, post_as_user_id: str | None = None
                  ) -> tuple[dict | None, list[dict]]:
    """Returns (payload|None, issues). Issues are `unmapped` / `missing` problems preventing a faithful payload."""
    m = merged_mapping(mapping_cfg)
    issues: list[dict] = []

    def issue(code, field, msg, kind="unmapped"):
        issues.append({"code": code, "kind": kind, "severity": "error", "field": field, "message": msg})

    eq_id = map_equipment(flat.get("equipment_type"), m)
    if eq_id is None:
        issue("equipment_unmapped", "equipment_type",
              f"Equipment '{flat.get('equipment_type')}' is not mapped to a supported Truckstop equipment type ID.")
    com_id = map_commodity(flat.get("commodity"), m)
    warnings: list[dict] = []
    if com_id is None and flat.get("commodity") and m.get("default_commodity_id"):
        # a named commodity with no Truckstop equivalent ("canned goods", "dairy") is posted under the configured default
        # commodity instead of stopping the load; the original text still goes out in the load notes
        com_id = m["default_commodity_id"]
        warnings.append({"code": "commodity_defaulted", "kind": "unmapped", "severity": "warning", "field": "commodity",
                         "message": f"Commodity '{flat.get('commodity')}' has no exact Truckstop match; posted as "
                                    f"'{COMMODITY_BY_ID.get(com_id, com_id)}' (the default commodity)."})
    if com_id is None:
        if flat.get("commodity"):
            issue("commodity_unmapped", "commodity",
                  f"Commodity '{flat.get('commodity')}' is not mapped to a supported Truckstop commodity ID.")
        else:
            issue("commodity_missing", "commodity",
                  "Truckstop requires a commodity ID; none was found and no default commodity is configured.", "missing")
    if issues:
        return None, issues

    p_date, d_date = flat.get("pickup_date"), flat.get("delivery_date")
    win = m["default_pickup_window"]
    p_early = flat.get("pickup_early_time") or win["early"]
    p_late = flat.get("pickup_late_time") or flat.get("pickup_early_time") or win["late"]
    stops = []
    for seq, kind, date, early, late in (
        (1, "pickup", p_date, p_early, p_late),
        (2, "delivery", d_date or p_date, flat.get("delivery_early_time") or win["early"],
         flat.get("delivery_late_time") or flat.get("delivery_early_time") or win["late"]),
    ):
        pre = kind + "_"
        loc: dict[str, Any] = {"city": flat.get(pre + "city"), "state": flat.get(pre + "state"),
                               "countryCode": country_code(flat.get(pre + "country") or state_country(flat.get(pre + "state")))}
        for k, src in (("locationName", "company"), ("streetAddress1", "address"), ("postalCode", "zip")):
            if flat.get(pre + src):
                loc[k] = flat[pre + src]
        late_date = date
        if date and early and late and late < early and early >= "18:00" and late <= "09:00":
            late_date = (_date.fromisoformat(date) + _timedelta(days=1)).isoformat()  # overnight: ends next morning
        stop: dict[str, Any] = {"type": m["stop_type_ids"][kind], "sequence": seq,
                                "earlyDateTime": _dt(date, early) if date else None,
                                "lateDateTime": _dt(late_date, late) if date else None, "location": loc}
        if flat.get(pre + "contact_name"):
            stop["contactName"] = flat[pre + "contact_name"]
        if flat.get(pre + "contact_phone"):
            stop["contactPhone"] = flat[pre + "contact_phone"]
        if flat.get(pre + "reference"):
            stop["referenceNumbers"] = [str(flat[pre + "reference"])]
        stops.append(stop)

    eq_attr: dict[str, Any] = {"equipmentTypeId": eq_id, "transportationModeId": m["transportation_mode_id"]}
    opts = map_options(flat.get("equipment_type"), flat.get("equipment_requirements"), flat.get("special_instructions"),
                       mapping=m)
    for extra in code_options(flat.get("equipment_type"))[1] + requirement_codes(flat.get("equipment_requirements")):
        if extra not in opts:
            opts.append(extra)
    if opts:
        eq_attr["equipmentOptions"] = opts
    if flat.get("equipment_requirements"):
        eq_attr["otherEquipmentNeeds"] = str(flat["equipment_requirements"])[:500]

    payload: dict[str, Any] = {"equipmentAttributes": eq_attr, "commodityId": com_id, "loadStops": stops,
                               "loadNumber": internal_load_id,
                               "LoadActionAttributes": dict(m["load_action"])}
    if post_as_user_id:
        payload["postasuserID"] = post_as_user_id
    rate = flat.get("all_in_rate") if flat.get("all_in_rate") is not None else flat.get("rate")
    if rate is not None:
        payload["rateAttributes"] = {"postedAllInRate": {"amount": float(rate),
                                                         "currencyCode": flat.get("currency") or m["default_currency"]}}
    dim = {}
    for src, dst in (("weight", "weight"), ("length", "length"), ("width", "width"), ("height", "height"),
                     ("pallet_count", "palletCount"), ("piece_count", "pieceCount")):
        if flat.get(src) is not None:
            dim[dst] = int(flat[src]) if dst in DIMENSION_INTEGER_FIELDS else float(flat[src])  # Truckstop rejects 22.0 for counts
    if dim:
        payload["Dimensional"] = dim
    trucks = flat.get("truck_quantity")  # the documented request has no quantity field: carriers see it in the note
    notes = "\n".join(x for x in (f"Trucks needed: {trucks}" if trucks and trucks > 1 else None,
                                   f"Commodity: {flat['commodity']}" if warnings else None, flat.get("load_notes"),
                                   flat.get("special_instructions")) if x)
    if notes:
        payload["note"] = notes[:1000]
    if flat.get("customer_load_reference"):
        payload["loadReferenceNumbers"] = [str(flat["customer_load_reference"])]
        if m.get("send_load_label"):
            payload["LoadLabel"] = str(flat["customer_load_reference"])[:50]
    if flat.get("rate_notes"):
        payload["tenderNotes"] = str(flat["rate_notes"])[:1000]
    return payload, warnings


def validate_payload(payload: dict) -> list[dict]:
    """Validate against the documented structure. Returns issues (empty if valid)."""
    out = []
    for e in sorted(jsonschema.Draft202012Validator(PAYLOAD_SCHEMA).iter_errors(payload), key=lambda e: list(e.path)):
        path = ".".join(str(x) for x in e.path) or "(root)"
        out.append({"code": "payload_schema", "kind": "invalid", "severity": "error", "field": None,
                    "message": f"Truckstop payload invalid at {path}: {e.message}"})
    return out
