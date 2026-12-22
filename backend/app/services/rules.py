import copy
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..fields import DEFAULT_REQUIRED
from ..models import AutomationRule
from ..policy.defaults import POLICY_DEFAULTS

DEFAULT_RULES = {
    "gmail_monitoring_enabled": True,
    "auto_extraction_enabled": True,
    "auto_posting_enabled": True,  # global kill switch
    "ai_review_enabled": True,  # second AI agent re-checks every load against the email before it is posted automatically
    # who "we" are: carrier replies to our postings and our own staff's emails never become loads (services/screening.py)
    "company_profile": {"name": "", "mc_number": "", "email_domains": []},
    "classification_model": "",  # optional cheaper model of the main provider for classifying emails (e.g. a Flash-Lite)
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
    # pause/resume email processing (services/pause.py): edited through /api/processing, not /api/rules
    "processing": {"paused": False, "paused_at": None, "paused_by": None, "resume_from": None},
    "policy": POLICY_DEFAULTS,  # Posting Policy module (app/policy): edited through /api/policy, not /api/rules
    "notify_in_app": {"posted": True, "review": True, "failed": True, "integration": True, "duplicate": True},
    "notify_email": {"enabled": False, "recipients": []},
    # End-of-day clear (services/daily_clear.py): every load live on Truckstop is removed daily at this local time
    "daily_clear": {"enabled": False, "time": "15:30", "timezone": "America/Phoenix", "include_manual": True},
    "daily_clear_last_cutoff": None,  # state written by the scheduler only, never by the settings page
    "ai_outage": None,  # set while the AI account is out of credit (services/ai_status.py), never by the settings page
    "dashboard_since": None,
    "ai_prices": {},  # USD per 1M tokens by model, set by the platform owner on the AI Usage page (services/ai_usage.py)  # set by "Erase all load data": the dashboard counts emails and activity from this time on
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
    """Partial update: keys not in config keep their saved values (a page that saves only its own settings must not
    reset the others, e.g. the company profile)."""
    row = db.scalar(select(AutomationRule).where(AutomationRule.org_id == org_id))
    merged = _merge(_merge(DEFAULT_RULES, row.config if row else {}), config)
    if row is None:
        db.add(AutomationRule(org_id=org_id, config=merged))
    else:
        row.config = merged
    db.flush()
    return merged
