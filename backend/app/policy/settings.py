"""Read and save the Posting Policy (kept inside the organization's automation rules under "policy")."""
import copy
from pydantic import ValidationError
from sqlalchemy.orm import Session
from ..services.rules import get_rules, save_rules
from .defaults import POLICY_DEFAULTS
from .schema import Rule


def from_rules(rules: dict) -> dict:
    return rules.get("policy") or copy.deepcopy(POLICY_DEFAULTS)


def get_policy(db: Session, org_id) -> dict:
    return from_rules(get_rules(db, org_id))


def clean_rules(raw: list) -> list[dict]:
    """Validate a rule list (raises ValueError with a readable message). Ids must be unique."""
    out, seen = [], set()
    for i, r in enumerate(raw or []):
        try:
            rule = Rule.model_validate(r).model_dump()
        except ValidationError as e:
            name = (r or {}).get("name") if isinstance(r, dict) else None
            msgs = "; ".join(x["msg"].removeprefix("Value error, ") for x in e.errors())
            raise ValueError(f"Rule {i + 1}{f' ({name})' if name else ''}: {msgs}")
        if rule["id"] in seen:
            raise ValueError(f"Rule {i + 1}: duplicate id")
        seen.add(rule["id"])
        out.append(rule)
    return out


def save_policy(db: Session, org_id, changes: dict) -> dict:
    return save_rules(db, org_id, {"policy": changes})["policy"]
