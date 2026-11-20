import copy
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..fields import DEFAULT_REQUIRED
from ..models import AutomationRule

DEFAULT_RULES = {
    "gmail_monitoring_enabled": True,
    "auto_extraction_enabled": True,
    "auto_posting_enabled": True,  # global kill switch
    "sender_filters": [],
    "subject_filters": [],
    "label_filters": ["INBOX"],
    "processing_start_date": None,
    "trusted_senders": [],
    "required_fields": DEFAULT_REQUIRED,
    "min_confidence": 0.7,
    "duplicate_detection": {"enabled": True,
                            "strict_match_fields": ["customer_load_reference", "origin", "destination", "pickup_date", "equipment_type"]},
    "max_post_retries": 5,
    "notify_in_app": {"posted": True, "review": True, "failed": True, "integration": True, "duplicate": True},
    "notify_email": {"enabled": False, "recipients": []},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def get_rules(db: Session, org_id) -> dict:
    row = db.scalar(select(AutomationRule).where(AutomationRule.org_id == org_id))
    return _merge(DEFAULT_RULES, row.config if row else {})


def save_rules(db: Session, org_id, config: dict) -> dict:
    merged = _merge(DEFAULT_RULES, config)
    row = db.scalar(select(AutomationRule).where(AutomationRule.org_id == org_id))
    if row is None:
        db.add(AutomationRule(org_id=org_id, config=merged))
    else:
        row.config = merged
    db.flush()
    return merged
