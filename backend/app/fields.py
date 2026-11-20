"""Flat field catalogue shared by extraction, normalization, validation, UI."""
from dataclasses import dataclass


@dataclass(frozen=True)
class FieldDef:
    key: str
    label: str
    group: str  # General | Pickup | Delivery | Rate
    type: str  # text | number | date | time | textarea


FIELDS: list[FieldDef] = [
    FieldDef("customer_load_reference", "Customer Load Reference", "General", "text"),
    FieldDef("commodity", "Commodity", "General", "text"),
    FieldDef("equipment_type", "Equipment Type", "General", "text"),
    FieldDef("equipment_requirements", "Equipment Requirements", "General", "text"),
    FieldDef("weight", "Weight (lbs)", "General", "number"),
    FieldDef("truck_quantity", "Quantity of Trucks", "General", "number"),
    FieldDef("length", "Length", "General", "number"),
    FieldDef("width", "Width", "General", "number"),
    FieldDef("height", "Height", "General", "number"),
    FieldDef("pallet_count", "Pallet Count", "General", "number"),
    FieldDef("piece_count", "Piece Count", "General", "number"),
    FieldDef("special_instructions", "Special Instructions", "General", "textarea"),
    FieldDef("load_notes", "Load Notes", "General", "textarea"),
]
for _p, _g in (("pickup", "Pickup"), ("delivery", "Delivery")):
    FIELDS += [
        FieldDef(f"{_p}_company", f"{_g} Company", _g, "text"),
        FieldDef(f"{_p}_address", f"{_g} Address", _g, "text"),
        FieldDef(f"{_p}_city", f"{_g} City", _g, "text"),
        FieldDef(f"{_p}_state", f"{_g} State", _g, "text"),
        FieldDef(f"{_p}_zip", f"{_g} ZIP Code", _g, "text"),
        FieldDef(f"{_p}_country", f"{_g} Country", _g, "text"),
        FieldDef(f"{_p}_date", f"{_g} Date", _g, "date"),
        FieldDef(f"{_p}_early_time", f"{_g} Early Time", _g, "time"),
        FieldDef(f"{_p}_late_time", f"{_g} Late Time", _g, "time"),
        FieldDef(f"{_p}_contact_name", f"{_g} Contact Name", _g, "text"),
        FieldDef(f"{_p}_contact_phone", f"{_g} Contact Phone", _g, "text"),
        FieldDef(f"{_p}_reference", f"{_g} Reference Number", _g, "text"),
    ]
FIELDS += [
    FieldDef("rate", "Offered Rate", "Rate", "number"),
    FieldDef("currency", "Currency", "Rate", "text"),
    FieldDef("rate_type", "Rate Type", "Rate", "text"),
    FieldDef("all_in_rate", "All-In Rate", "Rate", "number"),
    FieldDef("rate_notes", "Rate Notes", "Rate", "textarea"),
]

FIELD_KEYS = [f.key for f in FIELDS]
FIELD_BY_KEY = {f.key: f for f in FIELDS}

# Required for a Truckstop posting. The public Truckstop docs do not publish required flags, so this is the
# minimum the posting needs to be meaningful (route, date, equipment) plus weight per the business spec.
# Org-configurable via Automation Rules -> required_fields.
DEFAULT_REQUIRED = [
    "pickup_city", "pickup_state", "pickup_date",
    "delivery_city", "delivery_state",
    "equipment_type", "weight",
]

# Hard requirements: the Truckstop adapter cannot build a payload without these regardless of org config.
HARD_REQUIRED = ["pickup_city", "pickup_state", "pickup_date", "delivery_city", "delivery_state", "equipment_type"]


class LoadStatus:
    EMAIL_RECEIVED = "EMAIL_RECEIVED"
    PROCESSING = "PROCESSING"
    EXTRACTION_COMPLETED = "EXTRACTION_COMPLETED"
    VALIDATION_IN_PROGRESS = "VALIDATION_IN_PROGRESS"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    READY_TO_POST = "READY_TO_POST"
    POSTING_IN_PROGRESS = "POSTING_IN_PROGRESS"
    POSTED_SUCCESSFULLY = "POSTED_SUCCESSFULLY"
    POSTING_FAILED = "POSTING_FAILED"
    RETRY_PENDING = "RETRY_PENDING"
    DUPLICATE_DETECTED = "DUPLICATE_DETECTED"
    IGNORED = "IGNORED"


ALL_STATUSES = [v for k, v in vars(LoadStatus).items() if not k.startswith("_")]
