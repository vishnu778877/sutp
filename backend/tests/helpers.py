"""Test helpers: scripted fake LLM + pipeline runner. No real LLM / Truckstop / Gmail is ever contacted."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from sqlalchemy import select
from app.db import session_scope
from app.models import GmailMessage, Load
from app.services import orchestrator as orch
from app.services.llm.providers import LLMResult


class FakeLLM:
    def __init__(self, classification=None, extraction=None, transcription="", vision_error=None, review=None, city_fix=None):
        self.review = review or {"verdict": "approve", "problems": [], "summary": "all values match the email"}
        self.review_prompts = []
        self.classification = classification or {"category": "NEW_LOAD", "is_freight_related": True, "confidence": 0.95}
        self.extraction = extraction or {"loads": []}
        self.transcription, self.vision_error = transcription, vision_error
        self.city_fix = city_fix
        self.calls = []
        self.classify_prompts, self.image_calls = [], []

    def read_image(self, data, mime, max_tokens=4000):
        self.image_calls.append((mime, data))
        if self.vision_error:
            raise self.vision_error
        return self.transcription

    def generate_json(self, system, user, schema=None, max_tokens=8000):
        self.calls.append(user)
        if "You classify inbound emails" in system:
            self.classify_prompts.append(user)
            return LLMResult(self.classification, {}, "")
        if "correct the spelling of a North American city" in system:
            return LLMResult({"city": self.city_fix or ""}, {}, "")
        if "freight-load reviewer" in system:
            self.review_prompts.append(user)
            if isinstance(self.review, Exception):
                raise self.review
            return LLMResult(self.review, {}, "")
        return LLMResult(self.extraction, {}, "")


def cand(value, evidence=None, source="email_body", conf=0.95):
    return {"value": value, "confidence": conf, "source": source, "evidence": evidence or str(value)}


def future(days=5):
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%d")


def complete_fields(body_text):
    """Fields whose evidence quotes really occur in body_text."""
    return {
        "pickup_city": [cand("Dallas", "Dallas, TX")], "pickup_state": [cand("TX", "Dallas, TX")],
        "pickup_date": [cand(future(), future())],
        "delivery_city": [cand("Atlanta", "Atlanta, GA")], "delivery_state": [cand("GA", "Atlanta, GA")],
        "equipment_type": [cand("Dry Van", "Dry Van")], "weight": [cand("40,000 lbs", "40,000 lbs")],
        "commodity": [cand("general freight", "general freight")], "customer_load_reference": [cand("REF123", "REF123")],
        "rate": [cand("2500", "$2500")],
    }


def body_for_complete():
    return (f"New load REF123: Dallas, TX to Atlanta, GA. Pickup {future()}. Dry Van, 40,000 lbs, general freight. "
            f"Rate $2500.")


def add_message(ids, body, subject="Load REF123", thread="t1", mid="m1", attachments=None):
    with session_scope() as db:
        m = GmailMessage(org_id=ids["org_id"], account_id=ids["account_id"], gmail_message_id=mid, gmail_thread_id=thread,
                         sender="shipper@cust.test", subject=subject, body_text=body, received_at=datetime.now(timezone.utc))
        db.add(m)
        db.flush()
        for a in attachments or []:
            a.org_id, a.message_id = ids["org_id"], m.id
            db.add(a)
        return m.id


def run_pipeline(ids, msg_id, llm, *, post=True):
    """process -> validate -> post for every load created. Returns list of load ids."""
    orch_active = lambda db, org_id: (llm, SimpleNamespace(provider="fake", model="fake-1"))
    orch.active_llm = orch_active
    with session_scope() as db:
        orch.process_message(db, msg_id)
    with session_scope() as db:
        load_ids = [l.id for l in db.scalars(select(Load).where(Load.message_id == msg_id).order_by(Load.load_index))]
    for lid in load_ids:
        with session_scope() as db:
            orch.validate_and_route(db, lid)
        if post:
            orch.post_load(ids["org_id"], lid)
    return load_ids


def status_of(lid):
    with session_scope() as db:
        return db.get(Load, lid).status
