"""The rule format. One definition shared by the API, the screens, the engine and the "Build with AI" helper.

A rule:  WHEN  [applies to these customers]  AND every condition matches  [AND the AI condition is true]
         THEN  run the actions, in order.   "stop" = later rules are not applied to the load.
Rules run top to bottom; every matching rule applies (rate rules accumulate), unless one says stop."""
import re
import uuid
from datetime import date
from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator
from ..fields import FIELD_BY_KEY, FIELD_KEYS

# ------------------------------------------------------------------ conditions
VIRTUAL_FIELDS = {
    "email_text": "Email subject + body text",
    "email_received_time": "Time the email arrived (HH:MM, business timezone)",
    "email_received_day": "Day the email arrived: weekday / weekend / monday ... sunday",
    "sender": "Sender email address",
}
CONDITION_FIELDS = {**{k: FIELD_BY_KEY[k].label for k in FIELD_KEYS}, **VIRTUAL_FIELDS}
OPS = {
    "equals": "is", "not_equals": "is not", "in": "is one of (comma separated)", "not_in": "is not one of",
    "contains": "contains", "not_contains": "does not contain",
    "gt": "is greater than", "gte": "is at least", "lt": "is less than", "lte": "is at most",
    "is_empty": "is empty / missing", "is_not_empty": "is filled in",
}
NO_VALUE_OPS = {"is_empty", "is_not_empty"}
NUMBER_OPS = {"gt", "gte", "lt", "lte"}


class Condition(BaseModel):
    field: str
    op: str
    value: str | float | int | list[str] | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.field not in CONDITION_FIELDS:
            raise ValueError(f"unknown condition field '{self.field}'")
        if self.op not in OPS:
            raise ValueError(f"unknown operator '{self.op}'")
        if self.op not in NO_VALUE_OPS and self.value in (None, "", []):
            raise ValueError(f"condition on '{self.field}' needs a value")
        if self.op in NUMBER_OPS and self.field != "email_received_time":
            try:
                float(self.value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                raise ValueError(f"'{OPS[self.op]}' needs a number for '{self.field}'")
        if self.field == "email_received_time" and self.op not in NO_VALUE_OPS:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(self.value)):
                raise ValueError("email_received_time needs a time like 14:00")
        return self


# ------------------------------------------------------------------ actions
RATE_OPS = {"minus_pct": "minus %", "plus_pct": "plus %", "minus_amount": "minus $", "plus_amount": "plus $",
            "set": "set to $", "min": "at least $", "max": "at most $"}
ROUND_MODES = {"down": "round down", "up": "round up", "nearest": "round to nearest"}
PUBLIC_ITEMS = {
    "delivery_date": "Delivery date", "street_address": "Street addresses", "contacts": "Contact names & phones",
    "company_names": "Facility / company names", "references": "Customer & PO reference numbers",
    "email_notes": "Notes from the customer's email (cleaned)", "rate_notes": "Rate notes",
}
DATE_TOKENS = {"same_day": "the day the email arrived", "next_business_day": "the next business day after the email",
               "next_available": "the same day if the email arrived before 12 PM (business time), else the next business day"}
ACTION_TYPES = {
    "rate": "Adjust the carrier rate", "rate_round": "Round the carrier rate",
    "fill": "Fill a field if the email left it empty", "public": "Show / hide in the public posting",
    "note": "Add a note for carriers", "review": "Send to review", "warning": "Show a warning", "block": "Block posting",
}
CONTROL_TYPES = {"review", "warning", "block"}


class Action(BaseModel):
    type: Literal["rate", "rate_round", "fill", "public", "note", "review", "warning", "block"]
    op: str | None = None          # rate: one of RATE_OPS
    value: float | str | None = None  # rate amount / fill value
    mode: str | None = None        # rate_round: down | up | nearest
    to: float | None = None        # rate_round: 1, 5, 10 ...
    field: str | None = None       # fill: field key
    item: str | None = None        # public: one of PUBLIC_ITEMS
    show: bool | None = None       # public: True = include, False = withhold
    text: str | None = None        # note / review / warning / block message

    @model_validator(mode="after")
    def _check(self):
        t = self.type
        if t == "rate":
            if self.op not in RATE_OPS:
                raise ValueError(f"rate action needs op: {', '.join(RATE_OPS)}")
            try:
                v = float(self.value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                raise ValueError("rate action needs a number")
            if v < 0 or (self.op == "minus_pct" and v >= 100):
                raise ValueError("rate percentage must be 0-99 and amounts not negative")
            self.value = v
        elif t == "rate_round":
            if self.mode not in ROUND_MODES:
                raise ValueError("rounding mode must be down, up or nearest")
            if not self.to or self.to <= 0:
                raise ValueError("round to must be a positive amount, e.g. 1, 5 or 10")
        elif t == "fill":
            if self.field not in FIELD_KEYS:
                raise ValueError(f"cannot fill unknown field '{self.field}'")
            if self.value in (None, ""):
                raise ValueError("fill action needs a value")
            if self.field in ("pickup_date", "delivery_date") and str(self.value) not in DATE_TOKENS:
                try:
                    date.fromisoformat(str(self.value))
                except ValueError:
                    raise ValueError("a date fill needs same_day, next_business_day, next_available or a date YYYY-MM-DD")
        elif t == "public":
            if self.item not in PUBLIC_ITEMS or self.show is None:
                raise ValueError(f"public action needs item ({', '.join(PUBLIC_ITEMS)}) and show true/false")
        elif t == "note":
            if not (self.text or "").strip():
                raise ValueError("note action needs text")
        else:  # review / warning / block
            if not (self.text or "").strip():
                self.text = ACTION_TYPES[t]
        return self


# ------------------------------------------------------------------ rule
class Rule(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = Field(min_length=1, max_length=200)
    enabled: bool = True
    customer_ids: list[str] = Field(default_factory=list)  # empty = all customers
    conditions: list[Condition] = Field(default_factory=list)
    ai_condition: str | None = Field(default=None, max_length=1000)
    actions: list[Action] = Field(min_length=1)
    stop: bool = False

    @field_validator("ai_condition")
    @classmethod
    def _blank(cls, v):
        return (v or "").strip() or None

    @model_validator(mode="after")
    def _check(self):
        if self.ai_condition:
            bad = [a.type for a in self.actions if a.type not in ("review", "warning")]
            if bad:
                raise ValueError("a rule with an AI condition can only send to review or show a warning "
                                 "(the AI judges; it never changes rates, fields or the posting)")
            if self.stop:
                raise ValueError("'stop here' is not available on a rule with an AI condition")
        return self


def catalog() -> dict:
    """Everything the rule editor and the AI builder may use."""
    return {"condition_fields": CONDITION_FIELDS, "ops": OPS, "no_value_ops": sorted(NO_VALUE_OPS),
            "action_types": ACTION_TYPES, "rate_ops": RATE_OPS, "round_modes": ROUND_MODES,
            "public_items": PUBLIC_ITEMS, "date_tokens": DATE_TOKENS,
            "fill_fields": {k: FIELD_BY_KEY[k].label for k in FIELD_KEYS}}


def _val(v) -> str:
    return ", ".join(map(str, v)) if isinstance(v, list) else str(v)


def describe(rule: dict, customer_names: dict | None = None) -> str:
    """One readable sentence: 'For Pinecrest: when Pickup Date is empty and ... then pickup date = same day; stop.'"""
    names = customer_names or {}
    who = (", ".join(names.get(c, "unknown customer") for c in rule.get("customer_ids") or []) or "all customers")
    conds = [f"{CONDITION_FIELDS.get(c['field'], c['field'])} {OPS.get(c['op'], c['op'])}"
             + ("" if c["op"] in NO_VALUE_OPS else f" {_val(c.get('value'))}") for c in rule.get("conditions") or []]
    if rule.get("ai_condition"):
        conds.append(f"AI judges: \"{rule['ai_condition']}\"")
    acts = []
    for a in rule.get("actions") or []:
        t = a["type"]
        if t == "rate":
            acts.append(f"carrier rate {RATE_OPS[a['op']]}{a['value']:g}" if isinstance(a.get("value"), (int, float))
                        else f"carrier rate {RATE_OPS.get(a.get('op'), '')}{a.get('value')}")
        elif t == "rate_round":
            acts.append(f"{ROUND_MODES.get(a['mode'], a['mode'])} to ${a['to']:g}")
        elif t == "fill":
            v = DATE_TOKENS.get(str(a["value"]), a["value"])
            acts.append(f"if empty, {FIELD_BY_KEY[a['field']].label} = {v}")
        elif t == "public":
            acts.append(f"{'show' if a['show'] else 'hide'} {PUBLIC_ITEMS[a['item']].lower()}")
        elif t == "note":
            acts.append(f"add carrier note \"{a['text']}\"")
        else:
            acts.append(f"{ACTION_TYPES[t].lower()}: {a.get('text')}")
    s = f"For {who}: " + (("when " + " and ".join(conds) + ", ") if conds else "") + "; ".join(acts)
    return s + ("; then stop." if rule.get("stop") else ".")
