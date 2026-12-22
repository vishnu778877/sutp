"""The AI account ran out of credit (Gemini prepayment depleted, HTTP 402): emails wait in the queue, nothing is lost, but nothing
is read or posted either. Recorded once in the rules ("ai_outage") so every page can show a red banner, with one notification
(and email, if email notifications are on) pointing at the billing page; cleared on the first email the AI reads again."""
import re
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from .activity import log_activity, notify
from .rules import get_rules, save_rules

KEY = "ai_outage"
_CREDIT = re.compile(r"HTTP 402\b|credits are depleted|prepayment|payment required|billing|insufficient[_ ](?:credit|balance|funds|quota)",
                     re.I)


def is_credit_error(e: Exception | str) -> bool:
    return bool(_CREDIT.search(str(e)))


def current(rules: dict) -> dict | None:
    return rules.get(KEY) or None


def mark_out_of_credit(db: Session, org_id, err: Exception | str) -> None:
    if current(get_rules(db, org_id)):
        return  # already recorded: keep the time it started
    since = datetime.now(timezone.utc).isoformat()
    save_rules(db, org_id, {KEY: {"kind": "credit", "since": since, "detail": str(err)[:300]}})
    log_activity(db, org_id, "ai_out_of_credit", "system", None,
                 "The AI account is out of credit: emails are waiting and nothing is posted until it is topped up")
    notify(db, org_id, "integration", "AI credit ran out - emails are waiting",
           "The AI provider (Google Gemini) says the prepaid credit is used up, so emails cannot be read and no loads are "
           "posted. Top it up in Google AI Studio (aistudio.google.com > your project > Billing); turning on auto-reload "
           "stops this from happening again. Waiting emails are processed automatically once there is credit; nothing is lost.",
           dedupe_key="ai_credit")


def clear_if_set(db: Session, org_id) -> None:
    o = current(get_rules(db, org_id))
    if not o:
        return
    save_rules(db, org_id, {KEY: None})
    log_activity(db, org_id, "ai_credit_restored", "system", None,
                 f"The AI is reading emails again (it was out of credit since {o.get('since', '?')[:16].replace('T', ' ')} UTC)")
