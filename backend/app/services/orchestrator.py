"""Automation orchestrator: message processing -> extraction -> validation -> automatic posting -> retries/reconciliation.

Posting is split into three phases so no DB transaction is held during the HTTP call and so concurrent workers can never
post the same load twice:
  1. lock the load row, verify status, move to POSTING_IN_PROGRESS, record an attempt (commit)
  2. call Truckstop (no transaction open)
  3. lock again, record the outcome (commit)
"""
import logging
import re
import uuid
from datetime import date, timedelta
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from ..db import session_scope
from ..fields import FIELD_KEYS, LoadStatus as S
from ..models import (GmailAttachment, GmailMessage, Load, LoadExtractionResult, LoadFieldSource, LoadValidationResult,
                      TruckstopIntegration, TruckstopPostedLoad, TruckstopPostingAttempt, utcnow)
from ..state_machine import transition
from ..timeutil import business_date, business_today
from . import ai, documents, locations
from .activity import log_activity, notify
from .duplicates import check_duplicate
from .jobs import enqueue
from .llm.factory import NoLLMConfigured, active_llm, classifier_llm, reviewer_llm as review_llm
from . import reviewer, screening
from .llm.providers import LLMError
from .load_repo import (apply_flat, compute_fingerprint, field_meta, load_by_id, new_load, set_field_source, to_flat)
from .normalization import afternoon_end, resolve_candidates
from .rules import get_rules
from .truckstop import service as ts_service
from .truckstop.numbers import load_number
from .truckstop.client import (TruckstopAuthError, TruckstopRejected, TruckstopRetryable, TruckstopUncertain, TruckstopError)
from .validation import validate_load
from ..policy import ai as policy_ai, engine as policy_engine, enrich as policy_enrich, settings as policy_settings

log = logging.getLogger(__name__)
RETRY_DELAYS = [60, 300, 900, 1800, 3600]
RECONCILE_RETRY_SECONDS = 300


class JobDeferred(Exception):
    """Handler asks the worker to run this job again later without consuming an attempt."""

    def __init__(self, delay: float, reason: str = ""):
        super().__init__(reason)
        self.delay = delay


# =============================================================== message processing
def process_message(db: Session, message_id) -> dict:
    msg = db.scalar(select(GmailMessage).where(GmailMessage.id == message_id).with_for_update())
    if msg is None or msg.status in ("PROCESSED", "IGNORED"):
        return {"skipped": True}
    org_id = msg.org_id
    rules = get_rules(db, org_id)
    if not rules.get("auto_extraction_enabled", True):
        raise JobDeferred(900, "automatic extraction disabled")
    try:
        llm, llm_cfg = active_llm(db, org_id)
    except NoLLMConfigured as e:
        notify(db, org_id, "integration", "AI provider not configured", str(e), dedupe_key="no_llm")
        raise JobDeferred(600, str(e))
    msg.status = "PROCESSING"

    # attachments -> text. Images and scanned PDFs have no text layer: documents.extract_text raises NeedsVision with
    # prepared page images, which the AI model (or its backup) transcribes through read_image.
    msg.body_text = documents.clean_text(msg.body_text)
    docs = [{"id": "email_body", "text": msg.body_text[:documents.MAX_TEXT_CHARS]}]
    vision = {"images_read": 0}
    # documents first, then images largest first: the AI image budget goes to real screenshots/scans before the small
    # signature logos that come with almost every email
    order = sorted(msg.attachments, key=lambda a: (documents.is_image(a.filename), -(a.size_bytes or 0)))
    for att in order:
        if att.extraction_status == "PENDING" and att.storage_key:
            if _reuse_earlier_read(db, att):
                continue
            try:
                att.extracted_text = documents.extract_text(att.filename, documents.get_storage().get(att.storage_key))
                att.extraction_status = "DONE"
            except documents.ImageTooSmall as e:
                att.extraction_status, att.extraction_error = "SKIPPED", str(e)[:500]
            except documents.NeedsVision as nv:
                _transcribe_attachment(llm, att, nv, vision)
            except Exception as e:
                att.extraction_status, att.extraction_error = "FAILED", str(e)[:500]
    for att in msg.attachments:
        if att.extraction_status == "DONE" and att.extracted_text:
            docs.append({"id": f"attachment:{att.filename}", "text": att.extracted_text})
    failed_atts = [a.filename for a in msg.attachments if a.extraction_status == "FAILED"]

    received = msg.received_at.isoformat()
    profile = rules.get("company_profile") or {}
    cls_llm = classifier_llm(llm, llm_cfg, rules.get("classification_model"))
    cls, cres = ai.classify_email(cls_llm, subject=msg.subject, sender=msg.sender, received=received, body=msg.body_text,
                                  attachment_names=[a.filename for a in msg.attachments],
                                  attachment_docs=docs[1:], company=screening.company_context(profile))
    screened = _screen(msg, cls, profile)
    msg.classification = cls.category
    msg.classification_meta = {"confidence": cls.confidence, "reasoning": cls.reasoning, "is_freight": cls.is_freight_related,
                               "refers_to": cls.refers_to_customer_reference, "forward_or_reply": cls.is_forward_or_reply}
    if screened:
        msg.classification_meta["screened"] = screened
    log_activity(db, org_id, "email_classified", "email", str(msg.id),
                 f"'{msg.subject[:80]}' -> {cls.category}" + (f" ({screened['why']})" if screened else ""),
                 meta={"confidence": cls.confidence, **({"screened": screened} if screened else {})})
    _log_ai_fallback(db, msg, cls_llm)

    if cls.category in ai.NOT_A_LOAD or not cls.is_freight_related:
        msg.status = "IGNORED"
        return {"classification": cls.category, "loads": 0}
    if cls.category in ("LOAD_CANCELLATION", "RATE_CONFIRMATION"):
        _handle_event_email(db, msg, cls)
        msg.status = "PROCESSED"
        return {"classification": cls.category, "loads": 0}
    if cls.category == "LOAD_UPDATE":
        # an update changes a load that already exists; it never creates (and so can never post) a new one. Updates to
        # loads we never received (carrier replies, check calls, appointment changes) are recorded and shown, not posted.
        existing = _find_existing_loads(db, msg, cls)
        _handle_event_email(db, msg, cls, existing)
        msg.status = "PROCESSED"
        return {"classification": cls.category, "loads": 0, "matched": [l.internal_load_id for l in existing]}

    # extraction
    if cls.category == "UNKNOWN_NEEDS_REVIEW":
        ext, eres, dropped = ai.Extraction(), None, []
    else:
        # the subject is a source too: "Hot shot option Coaldale AB to franklin MN" may be the only place the route is written
        subj = [{"id": "email_subject", "text": msg.subject}] if (msg.subject or "").strip() else []
        ext, eres, dropped = ai.extract_loads(llm, subject=msg.subject, sender=msg.sender, received=received,
                                              docs=docs[:1] + subj + docs[1:])
        ai.share_email_wide_values(ext)
        ai.merge_pickup_window(ext, docs[:1] + subj + docs[1:])
    _log_ai_fallback(db, msg, llm)
    used_cfg = getattr(llm, "last_cfg", llm_cfg)  # the provider that really answered (differs from llm_cfg after a fallback)
    created = []
    loads_data = ext.loads or [ai.ExtractedLoad()]  # never lose a freight email silently
    for idx, ld in enumerate(loads_data):
        created.append(_create_load_from_extraction(db, msg, idx, ld, cls, failed_atts, empty=not ext.loads,
                                                    llm_cfg=used_cfg, raw=eres.data if eres else {}, dropped=dropped,
                                                    usage=eres.usage if eres else {}))
    msg.status = "PROCESSED"
    for load in created:
        enqueue(db, "validate_load", {"load_id": str(load.id)}, org_id=org_id, dedupe_key=f"validate:{load.id}")
    return {"classification": cls.category, "loads": len(created)}


# 402 = the AI account is out of credit: emails wait (nothing is lost) until it is topped up
_TRANSIENT_LLM = re.compile(r"HTTP (402|408|409|429|5\d\d)\b|request failed|credits are depleted|billing", re.I)


def is_transient_llm_error(e: Exception) -> bool:
    """Rate limit / quota / timeout / provider outage: worth retrying later rather than failing the email."""
    return isinstance(e, LLMError) and bool(_TRANSIENT_LLM.search(str(e)))


_REUSABLE_SKIPS = ("no readable text", "image is only")


def _reuse_earlier_read(db, att) -> bool:
    """The very same file (same SHA-256) was read before in this organization: reuse that result instead of reading it
    again. Signature logos come with every email from a sender; without this each copy was sent to the AI again."""
    if not att.sha256:
        return False
    prev = db.scalar(select(GmailAttachment).where(
        GmailAttachment.org_id == att.org_id, GmailAttachment.sha256 == att.sha256, GmailAttachment.id != att.id,
        GmailAttachment.extraction_status.in_(("DONE", "SKIPPED"))).order_by(GmailAttachment.created_at.desc()).limit(1))
    if prev is None:
        return False
    if prev.extraction_status == "DONE" and prev.extracted_text:
        att.extracted_text, att.extraction_status, att.extraction_error = prev.extracted_text, "DONE", None
        return True
    if prev.extraction_status == "SKIPPED" and (prev.extraction_error or "").startswith(_REUSABLE_SKIPS):
        att.extraction_status, att.extraction_error = "SKIPPED", prev.extraction_error
        return True
    return False  # e.g. skipped only because the earlier email had too many images: read it now


def _transcribe_attachment(llm, att, nv: "documents.NeedsVision", vision: dict) -> None:
    """Image or scanned-PDF pages -> text through the AI model (read_image, which also falls back to the backup provider).
    At most documents.MAX_IMAGES_PER_EMAIL images are read per email. A temporary provider error (rate limit, outage,
    network) is re-raised so the whole message is retried later; any other error fails only this attachment."""
    pages = []
    for i, (mime, data) in enumerate(nv.images, 1):
        if vision["images_read"] >= documents.MAX_IMAGES_PER_EMAIL:
            break
        vision["images_read"] += 1
        try:
            text = (llm.read_image(data, mime) or "").strip()
        except LLMError as e:
            if _TRANSIENT_LLM.search(str(e)):
                raise
            att.extraction_status = "FAILED"
            att.extraction_error = f"the AI model could not read this {nv} (does the selected model support images?): {e}"[:500]
            return
        if text:
            pages.append(f"--- page {i} ---\n{text}" if len(nv.images) > 1 else text)
    if not pages:
        reason = "too many images in this email; not read" if vision["images_read"] >= documents.MAX_IMAGES_PER_EMAIL \
            else f"no readable text in this {nv}"
        att.extraction_status, att.extraction_error = "SKIPPED", reason
        return
    att.extracted_text = documents.clean_text("\n\n".join(pages))[:documents.MAX_TEXT_CHARS]
    att.extraction_status, att.extraction_error = "DONE", None


def _log_ai_fallback(db, msg, llm) -> None:
    """Record (once per event) that the backup AI provider handled part of this email."""
    events, llm_events = [], getattr(llm, "events", None)
    while llm_events:
        events.append(llm_events.pop(0))
    for ev in events:
        text = f"Main AI provider {ev['from']} failed, so {ev['to']} handled '{msg.subject[:60]}' ({ev['reason'][:120]})"
        log_activity(db, msg.org_id, "ai_fallback_used", "email", str(msg.id), text, meta=ev)
        notify(db, msg.org_id, "integration", "AI backup provider used", text[:300], dedupe_key=f"ai_fallback:{msg.org_id}")


def _screen(msg, cls, profile: dict) -> dict | None:
    """Deterministic guard after the AI classification: carrier replies to our postings and our own staff's coordination
    emails are never loads, whatever the AI said. Changes cls in place; returns what was overridden (for the log)."""
    names = [a.filename for a in msg.attachments]
    if (cls.category in ai.NOT_A_LOAD and screening.is_internal(msg.sender, profile)
            and screening.has_list_file(names)):
        # our staff mailing a spreadsheet to the load inbox ("Loads" + .xlsx, body only a signature) is a list to post,
        # even when the AI read it as internal chat
        out = {"from": cls.category, "to": "MULTIPLE_LOADS", "why": "load list spreadsheet sent by our own staff"}
        cls.category, cls.is_freight_related = "MULTIPLE_LOADS", True
        cls.reasoning = f"[screened: {out['why']}] {cls.reasoning}"[:2000]
        return out
    if cls.category not in ai.EXTRACTABLE and cls.category != "UNKNOWN_NEEDS_REVIEW":
        return None
    new, why = None, ""
    if screening.is_internal(msg.sender, profile):
        if not screening.internal_wants_posting(msg.subject, msg.body_text, names):
            new, why = "GENERAL_FREIGHT_COMMUNICATION", "internal email from our own staff"
    else:
        phrase = screening.carrier_reply_reason(msg.subject, msg.body_text)
        if phrase:
            new, why = "CARRIER_RESPONSE", f"carrier reply to our posting: \"{phrase}\""
    if new is None:
        return None
    out = {"from": cls.category, "to": new, "why": why}
    cls.category = new
    cls.reasoning = f"[screened: {why}] {cls.reasoning}"[:2000]
    return out


def _find_existing_loads(db, msg, cls) -> list[Load]:
    q = select(Load).where(Load.org_id == msg.org_id)
    ids = select(GmailMessage.id).where(GmailMessage.org_id == msg.org_id, GmailMessage.gmail_thread_id == msg.gmail_thread_id,
                                        GmailMessage.id != msg.id)
    res = list(db.scalars(q.where(Load.message_id.in_(ids))))
    ref = cls.refers_to_customer_reference
    if not res and ref:
        res = list(db.scalars(q.where(Load.customer_load_reference == ref)))
    return res


def _handle_event_email(db, msg, cls, loads: list[Load] | None = None) -> None:
    loads = loads or _find_existing_loads(db, msg, cls)
    ids = ", ".join(l.internal_load_id for l in loads) or "no matching load found"
    kind_txt = {"LOAD_CANCELLATION": "cancellation", "LOAD_UPDATE": "update", "RATE_CONFIRMATION": "rate confirmation"}[cls.category]
    text = f"Received a load {kind_txt} email '{msg.subject[:80]}' ({ids}). Truckstop postings are not changed automatically."
    log_activity(db, msg.org_id, "email_event", "email", str(msg.id), text)
    if cls.category != "RATE_CONFIRMATION":
        notify(db, msg.org_id, "review", f"Load {kind_txt} received", text, load_id=loads[0].id if loads else None,
               dedupe_key=f"event:{msg.id}")


def _create_load_from_extraction(db, msg, idx, ld, cls, failed_atts, *, empty, llm_cfg, raw, dropped, usage) -> Load:
    existing = db.scalar(select(Load).where(Load.org_id == msg.org_id, Load.message_id == msg.id, Load.load_index == idx))
    if existing:  # job retry after partial failure
        return existing
    load = new_load(db, msg.org_id, msg.id, idx)
    transition(db, load, S.PROCESSING)
    ref = business_date(msg.received_at)  # "pickup 3/5" is read relative to the business-local date the email arrived
    flat, notes, raw_of = {}, [], {}
    for key in FIELD_KEYS:
        cands = [c.model_dump() for c in ld.fields.get(key, [])]
        if key == "customer_load_reference":  # a carrier's "MC 1238363" is not the customer's load number
            cands = [c for c in cands if not screening.looks_like_carrier_id(c.get("value"))]
        r = resolve_candidates(key, cands, ref)
        if not cands:
            continue
        flat[key] = r["value"]
        raw_of[key] = " ".join(str(c.get("value") or "") for c in cands)
        cand_list = r["candidates"]
        set_field_source(db, load, key, value=r["value"], source=r["source"], confidence=r["confidence"],
                         evidence=r["evidence"], conflict=r["conflict"], candidates=cand_list)
    for p in ("pickup", "delivery"):  # "8-4 Monday to Friday" = 8 AM to 4 PM, not 8 AM to 4 AM
        pm = afternoon_end(flat.get(f"{p}_early_time"), flat.get(f"{p}_late_time"), raw_of.get(f"{p}_late_time"))
        if pm:
            flat[f"{p}_late_time"] = pm
            src = db.scalar(select(LoadFieldSource).where(LoadFieldSource.load_id == load.id,
                                                          LoadFieldSource.field_key == f"{p}_late_time"))
            if src is not None:
                src.value = pm
                src.evidence = f"{src.evidence or ''} (read as {pm}: hours without AM/PM end in the afternoon)"[:2000]
    apply_flat(db, load, flat)
    db.add(LoadExtractionResult(org_id=msg.org_id, message_id=msg.id, load_id=load.id, provider=llm_cfg.provider,
                                model=llm_cfg.model, usage=usage,
                                raw_response={"load": ld.model_dump(), "dropped": dropped, "full": raw if idx == 0 else None}))
    load.extraction_status = "COMPLETED" if not empty else "FAILED"
    extra = []
    if not empty:  # Posting Policy step 1: customer recognition, profile defaults, same-day pickup (no-op when switched off)
        extra += policy_enrich.enrich_new_load(db, load, msg, policy_settings.get_policy(db, msg.org_id))
        policy_enrich.roll_ready_date(db, load, msg)  # "ready since 12/08" on a list sent today = available now
    load.fingerprint = compute_fingerprint(to_flat(load))
    transition(db, load, S.EXTRACTION_COMPLETED)
    if empty:
        why = str((raw or {}).get("notes") or "").strip() if isinstance(raw, dict) else ""
        extra.append({"code": "no_extraction", "kind": "extraction", "severity": "error", "field": None,
                      "message": ("The email looks freight-related but no load details could be extracted. "
                                  + (f"The AI's reason: \"{why[:300]}\" " if why else "")
                                  + "Enter the details manually.")
                      if cls.category != "UNKNOWN_NEEDS_REVIEW" else
                      "The AI could not classify this email with confidence. Review the email and enter load details if it is a load."})
    for fn in failed_atts:
        extra.append({"code": "attachment_failed", "kind": "extraction", "severity": "warning", "field": None,
                      "message": f"Attachment '{fn}' could not be read; its data was not used."})
    if extra:  # persisted so the (separate) validation job can carry extraction-stage issues forward
        _save_validation(db, load, False, extra)
    return load


# =============================================================== validation
def validate_and_route(db: Session, load_id, *, actor: str = "system") -> Load:
    """Validate a load and move it to READY_TO_POST / NEEDS_HUMAN_REVIEW / DUPLICATE_DETECTED. Never posts."""
    load = db.scalar(select(Load).where(Load.id == load_id).with_for_update())
    if load is None:
        raise LookupError("load not found")
    if load.status in (S.POSTED_SUCCESSFULLY, S.POSTING_IN_PROGRESS):
        return load
    if load.status != S.VALIDATION_IN_PROGRESS:
        transition(db, load, S.VALIDATION_IN_PROGRESS, actor=actor)
    rules = get_rules(db, load.org_id)
    integ = ts_service.get_integration(db, load.org_id)
    _apply_known_location_fixes(db, load)
    load.fingerprint = compute_fingerprint(to_flat(load))
    outcome = validate_load(db, load, rules, integ.mapping_config if integ else None,
                            post_as_user_id=integ.post_as_user_id if integ else None)
    issues = list(outcome.issues)
    prev = latest_validation(db, load)
    prev_extra = [i for i in (prev.issues if prev else []) if i.get("kind") == "extraction"
                  or i.get("code") == "profile_mismatch"]  # enrichment warnings carry forward; rule results are recomputed
    if load.extraction_status == "FAILED":
        prev_extra = prev_extra or [{"code": "no_extraction", "kind": "extraction", "severity": "error", "field": None,
                                     "message": "No load details were extracted; enter them manually."}]
        if to_flat(load).get("pickup_city") is None:
            issues.extend(prev_extra)
    else:
        issues.extend(x for x in prev_extra if x["severity"] != "error")

    dup = check_duplicate(db, load, rules)
    if dup.kind in ("exact", "update") and not load.duplicate_confirmed:
        _mark_duplicate(db, load, dup, issues, actor)
        return load
    if dup.kind == "uncertain" and not load.duplicate_confirmed:
        issues.append({"code": "possible_duplicate", "kind": "duplicate", "severity": "error", "field": None, "message": dup.reason})

    valid = not any(i["severity"] == "error" for i in issues)
    if valid and actor == "system" and rules.get("ai_review_enabled", True) and load.message_id is not None:
        # automatic path only: a load a person has edited/approved is not second-guessed again
        issues += _ai_review(db, load)
        valid = not any(i["severity"] == "error" for i in issues)
    if valid and actor == "system":
        issues += _policy_rules(db, load, rules)  # Posting Policy step 3: the plain-English rules from Operations
        valid = not any(i["severity"] == "error" for i in issues)
    _save_validation(db, load, valid, issues, outcome.payload if valid else None)
    if valid:
        transition(db, load, S.READY_TO_POST, actor=actor)
    else:
        transition(db, load, S.NEEDS_HUMAN_REVIEW, actor=actor, reason=issues_summary(issues))
        notify(db, load.org_id, "review", "Load needs human review", f"{load.internal_load_id}: {issues_summary(issues)}",
               load_id=load.id, dedupe_key=f"review:{load.id}")
    return load


def _mark_duplicate(db: Session, load: Load, dup, issues: list[dict], actor: str) -> None:
    """The load is one already live. When the customer re-sent it with a new rate, the live load takes that rate (on
    Truckstop too, through the update_rate job) so carriers never see a stale price."""
    load.duplicate_of_id = dup.other.id
    _save_validation(db, load, False, issues + [{"code": "duplicate", "kind": "duplicate", "severity": "error", "field": None,
                                                 "message": dup.reason}])
    transition(db, load, S.DUPLICATE_DETECTED, actor=actor, reason=dup.reason[:200])
    if dup.kind == "update":
        enqueue(db, "update_rate", {"load_id": str(dup.other.id), "rate": dup.new_rate, "from_load": load.internal_load_id},
                org_id=load.org_id, dedupe_key=f"rate:{dup.other.id}:{dup.new_rate}")
        log_activity(db, load.org_id, "rate_change_detected", "load", str(dup.other.id), dup.reason[:500],
                     meta={"from_load": load.internal_load_id, "old_rate": dup.old_rate, "new_rate": dup.new_rate})
    else:
        notify(db, load.org_id, "duplicate", "Duplicate load detected", f"{load.internal_load_id}: {dup.reason}", load_id=load.id)


def apply_rate_change(org_id, load_id, rate: float, from_load: str) -> str:
    """The customer re-sent a live load with a new rate. Posted: update it on Truckstop. Not yet posted: change the
    rate and re-check it. Gone (deleted, ignored): nothing to do."""
    actor = f"system (new rate from {from_load})"
    with session_scope() as db:
        load = load_by_id(db, org_id, load_id)
        if load is None:
            return "MISSING"
        status = load.status
        if status not in (S.POSTED_SUCCESSFULLY,):
            if status in (S.NEEDS_HUMAN_REVIEW, S.READY_TO_POST, S.POSTING_FAILED, S.RETRY_PENDING):
                apply_user_edits(db, load, {"rate": rate}, actor)
                load.fingerprint = compute_fingerprint(to_flat(load))
                transition(db, load, S.VALIDATION_IN_PROGRESS, actor=actor, reason=f"new rate ${rate:,.2f}")
                enqueue(db, "validate_load", {"load_id": str(load.id)}, org_id=org_id, dedupe_key=f"validate:{load.id}:rate")
                return "REVALIDATING"
            return status
    try:
        update_posted(org_id, load_id, {"rate": rate}, actor)
        return "UPDATED"
    except (UpdateRejected, LookupError, TruckstopError) as e:
        with session_scope() as db:
            load = load_by_id(db, org_id, load_id)
            notify(db, org_id, "failed", "Rate change not sent to Truckstop",
                   f"{load.internal_load_id}: the customer's new rate ${rate:,.2f} (from {from_load}) could not be "
                   f"sent: {str(e)[:300]}", load_id=load.id)
        return "FAILED"


def _ai_review(db: Session, load: Load) -> list[dict]:
    """Second-opinion agent. A temporary AI outage is re-raised (the validate job waits and retries; the load is not posted
    unchecked). Any other failure sends the load to a person rather than posting it unreviewed."""
    try:
        llm, cfg = review_llm(db, load.org_id)
        issues, rec = reviewer.review_load(db, load, llm, cfg)
    except LLMError as e:
        if is_transient_llm_error(e):
            raise
        log_activity(db, load.org_id, "ai_review_failed", "load", str(load.id), f"{load.internal_load_id}: {str(e)[:200]}")
        return [{"code": "ai_review_unavailable", "kind": "ai_review", "severity": "error", "field": None,
                 "message": f"The AI reviewer could not check this load ({str(e)[:160]}). Check it and approve it manually."}]
    text = (f"{load.internal_load_id}: AI reviewer ({rec.get('model')}) "
            + ("approved" if not rec.get("errors") else f"flagged {rec['errors']} problem(s)")
            + (f" - {rec['summary']}" if rec.get("summary") else ""))
    log_activity(db, load.org_id, "ai_review", "load", str(load.id), text[:500], meta=rec)
    return issues


def _policy_rules(db: Session, load: Load, rules: dict) -> list[dict]:
    """Posting Policy 'review' / 'warning' rules, including AI-condition rules. Automatic path only. AI failures are
    handled like the AI reviewer: a temporary outage waits and retries, anything else goes to a person."""
    policy = policy_settings.from_rules(rules)
    if not policy.get("enabled"):
        return []
    integ = ts_service.get_integration(db, load.org_id)
    from .truckstop.mapping import merged_mapping
    mapping = merged_mapping(integ.mapping_config if integ else None)
    ctx = policy_engine.load_context(load, to_flat(load))
    matched = policy_engine.matched_rules(policy.get("rules") or [], ctx, mapping)
    issues = policy_engine.controls(matched, {"review", "warning"})
    stopped = any(r.get("stop") for r in matched)
    ai_rules = [] if stopped else policy_engine.ai_candidates(policy.get("rules") or [], ctx, mapping)
    if ai_rules:
        try:
            llm, _cfg = active_llm(db, load.org_id)
            issues += policy_ai.ai_issues(policy_ai.judge(db, load, ai_rules, llm))
        except (LLMError, NoLLMConfigured) as e:
            if isinstance(e, LLMError) and is_transient_llm_error(e):
                raise
            log_activity(db, load.org_id, "policy_rules_failed", "load", str(load.id), f"{load.internal_load_id}: {str(e)[:200]}")
            issues.append({"code": "policy_ai_unavailable", "kind": "policy", "severity": "error", "field": None,
                           "message": f"The AI could not check the policy rules ({str(e)[:160]}). Check this load and approve it manually."})
    if matched or ai_rules:
        broken = [i for i in issues if i["severity"] == "error"]
        log_activity(db, load.org_id, "policy_rules", "load", str(load.id),
                     f"{load.internal_load_id}: rules applied: " + (", ".join(r["name"] for r in matched) or "none")
                     + (f"; {len(ai_rules)} AI-checked" if ai_rules else "")
                     + (f"; {len(broken)} sent to review" if broken else "")
                     + (f"; {len(issues) - len(broken)} warning(s)" if len(issues) > len(broken) else ""),
                     meta={"matched": [r["id"] for r in matched], "issues": [i["message"] for i in issues]})
    return issues


def issues_summary(issues: list[dict], n: int = 3) -> str:
    errs = [i["message"] for i in issues if i["severity"] == "error"]
    return "; ".join(errs[:n]) + (f" (+{len(errs) - n} more)" if len(errs) > n else "")


def _save_validation(db, load, valid, issues, payload=None) -> None:
    db.add(LoadValidationResult(org_id=load.org_id, load_id=load.id, is_valid=valid, issues=issues, payload_snapshot=payload))


def latest_validation(db: Session, load: Load) -> LoadValidationResult | None:
    return db.scalar(select(LoadValidationResult).where(LoadValidationResult.load_id == load.id)
                     .order_by(LoadValidationResult.created_at.desc()).limit(1))


# =============================================================== posting
def _posting_allowed(db, load) -> tuple[bool, str]:
    rules = get_rules(db, load.org_id)
    if not rules.get("auto_posting_enabled", True):
        return False, "automatic posting is disabled globally"
    if load.owner_user_id is not None:
        from ..models import OrganizationMember
        held = db.scalar(select(OrganizationMember.auto_post).where(OrganizationMember.org_id == load.org_id,
                                                                    OrganizationMember.user_id == load.owner_user_id))
        if held is False:
            return False, "posting is held for this person (an admin can turn it on in Settings, Users)"
    if not ts_service.is_configured(ts_service.get_integration(db, load.org_id)) and ts_service._client_override is None:
        return False, "Truckstop integration is not configured"
    return True, ""


def post_load(org_id, load_id, *, retry_attempt: bool = False) -> str:
    """Post one load. Safe to call concurrently / repeatedly. Returns the resulting status."""
    # ---- phase 1
    with session_scope() as db:
        load = load_by_id(db, org_id, load_id, for_update=True)
        if load is None:
            return "MISSING"
        if load.status not in (S.READY_TO_POST, S.RETRY_PENDING):
            return load.status
        if db.scalar(select(TruckstopPostedLoad.id).where(TruckstopPostedLoad.load_id == load.id,
                                                         TruckstopPostedLoad.deleted_at.is_(None))):
            transition(db, load, S.POSTED_SUCCESSFULLY, reason="already posted")
            return load.status
        ok, why = _posting_allowed(db, load)
        if not ok:
            if load.status == S.READY_TO_POST:
                log_activity(db, load.org_id, "post_deferred", "load", str(load.id), f"{load.internal_load_id}: not posted - {why}")
            return load.status
        last = db.scalar(select(TruckstopPostingAttempt).where(TruckstopPostingAttempt.load_id == load.id)
                         .order_by(TruckstopPostingAttempt.attempt_no.desc()).limit(1))
        needs_reconcile = last is not None and last.status in ("UNCERTAIN", "STARTED")
    if needs_reconcile:
        res = reconcile_load(org_id, load_id)
        if res != "NOT_FOUND":
            return res
    with session_scope() as db:
        load = load_by_id(db, org_id, load_id, for_update=True)
        if load.status not in (S.READY_TO_POST, S.RETRY_PENDING):
            return load.status
        # re-validate against current data right before posting (edits, rule changes)
        rules = get_rules(db, load.org_id)
        integ = ts_service.get_integration(db, load.org_id)
        outcome = validate_load(db, load, rules, integ.mapping_config if integ else None,
                                post_as_user_id=integ.post_as_user_id if integ else None)
        if not outcome.is_valid or outcome.payload is None:
            _save_validation(db, load, False, outcome.issues)
            if load.status == S.RETRY_PENDING:
                transition(db, load, S.VALIDATION_IN_PROGRESS)
                transition(db, load, S.NEEDS_HUMAN_REVIEW, reason=issues_summary(outcome.issues))
            else:
                transition(db, load, S.NEEDS_HUMAN_REVIEW, reason=issues_summary(outcome.issues))
            notify(db, load.org_id, "review", "Load needs human review", f"{load.internal_load_id}: {issues_summary(outcome.issues)}",
                   load_id=load.id, dedupe_key=f"review:{load.id}")
            return load.status
        payload = outcome.payload
        attempt_no = (db.scalar(select(func.max(TruckstopPostingAttempt.attempt_no)).where(
            TruckstopPostingAttempt.load_id == load.id)) or 0) + 1
        transition(db, load, S.POSTING_IN_PROGRESS)
        att = TruckstopPostingAttempt(org_id=load.org_id, load_id=load.id, attempt_no=attempt_no, status="STARTED")
        db.add(att)
        db.flush()
        attempt_id, internal_id = att.id, load.internal_load_id
        client = ts_service.get_client(db, load.org_id)
    # ---- phase 2: network call, no open transaction
    outcome_kind, http_status, result, err = "ok", None, None, None
    try:
        result = client.create_load(payload, load_id=load_id)
        http_status = result.status
    except TruckstopAuthError as e:
        outcome_kind, http_status, err = "auth", e.status, str(e)
    except TruckstopRejected as e:
        outcome_kind, http_status, err = "rejected", e.status, f"{e} {e.body or ''}"
    except TruckstopRetryable as e:
        outcome_kind, http_status, err = "retry", e.status, str(e)
    except TruckstopUncertain as e:
        outcome_kind, http_status, err = "uncertain", e.status, str(e)
    except Exception as e:  # unknown failure after a send attempt => treat as uncertain, never blind-retry
        log.exception("unexpected posting error")
        outcome_kind, err = "uncertain", f"unexpected error: {e}"
    # ---- phase 3
    retry_fixed = False
    with session_scope() as db:
        load = load_by_id(db, org_id, load_id, for_update=True)
        att = db.get(TruckstopPostingAttempt, attempt_id)
        att.http_status, att.finished_at = http_status, utcnow()
        rules = get_rules(db, load.org_id)
        if outcome_kind == "ok":
            ts_id = (result.body or {}).get("loadId") if isinstance(result.body, dict) else None
            if not ts_id:
                loc = result.headers.get("Location") or result.headers.get("location") or ""
                ts_id = loc.rstrip("/").split("/")[-1] if "loadid" in loc.lower() or "/load/" in loc.lower() else None
            if not ts_id:
                att.status, att.error_message = "UNCERTAIN", "201 without a load id"
                _schedule_retry(db, load, rules, att, "201 response without a load id; reconciling")
                return load.status
            _record_posted(db, load, ts_id, payload, result.body or {}, reconciled=False)
            att.status = "SUCCEEDED"
            return load.status
        att.error_message = (err or "")[:2000]
        if outcome_kind == "rejected":
            att.status = "FAILED"
            transition(db, load, S.POSTING_FAILED, reason=f"Truckstop rejected the load (HTTP {http_status})")
            fixes = _fix_invalid_locations(db, load, err)
            if fixes:  # a misspelt town in the customer's list ("PUNXSUTAWNY"): corrected, posted again once
                load.fingerprint = compute_fingerprint(to_flat(load))
                dup = check_duplicate(db, load, rules)  # "Hosuton" -> "Houston" may be a load that is already live
                if dup.kind in ("exact", "update") and not load.duplicate_confirmed:
                    transition(db, load, S.VALIDATION_IN_PROGRESS, reason="; ".join(fixes)[:200])
                    _mark_duplicate(db, load, dup, [], "system")
                else:
                    transition(db, load, S.READY_TO_POST, reason="; ".join(fixes))
                    retry_fixed = True
            else:
                notify(db, load.org_id, "failed", "Truckstop rejected a load", f"{internal_id}: {err}"[:500], load_id=load.id)
        elif outcome_kind in ("retry", "auth"):
            att.status = "RETRYABLE"
            if outcome_kind == "auth":
                notify(db, load.org_id, "truckstop_auth", "Truckstop authentication failure", err or "", dedupe_key="ts_auth")
            _schedule_retry(db, load, rules, att, err or "")
        else:  # uncertain
            att.status = "UNCERTAIN"
            _schedule_retry(db, load, rules, att, err or "")
        status = load.status
    if retry_fixed:
        return post_load(org_id, load_id)  # once: a city corrected before is never corrected again
    return status


def _fix_invalid_locations(db, load, err: str | None) -> list[str]:
    """Truckstop did not recognise a stop's city: write it the way Truckstop knows it (see services.locations). Each
    stop's city is corrected at most once; the original spelling stays in the field's history."""
    found = locations.INVALID_LOCATION.findall(err or "")
    if not found:
        return []
    flat, meta = to_flat(load), field_meta(db, load)
    llm = None
    try:
        llm, _ = active_llm(db, load.org_id)
    except Exception:  # no AI configured: only the written variants are tried
        pass
    fixes = []
    for city, state in dict.fromkeys(found):
        for pre in ("pickup", "delivery"):
            key, cur = f"{pre}_city", flat.get(f"{pre}_city")
            if not cur or cur.strip().upper() != city.strip().upper() or (flat.get(f"{pre}_state") or "").upper() != state.upper():
                continue
            if (meta.get(key) or {}).get("source") == "location_fix":
                continue  # corrected once already and still rejected: a person decides
            new = locations.corrected_city(llm, cur, state)
            if not new:
                continue
            apply_flat(db, load, {key: new})
            set_field_source(db, load, key, value=new, source="location_fix", confidence=0.9,
                             evidence=f"Truckstop does not recognise '{cur}, {state}' as written in the email; "
                                      f"posted as '{new}'")
            fixes.append(f"{pre} city '{cur}' -> '{new}' (Truckstop did not recognise the spelling)")
    if fixes:
        log_activity(db, load.org_id, "location_corrected", "load", str(load.id),
                     f"{load.internal_load_id}: " + "; ".join(fixes), meta={"fixes": fixes})
    return fixes


def _apply_known_location_fixes(db, load) -> None:
    """A spelling Truckstop already rejected once for this company ('Hosuton, TX' -> 'Houston') is corrected before the
    duplicate check and the post, so the re-sent list matches the load that is already live."""
    flat, meta = to_flat(load), field_meta(db, load)
    for pre in ("pickup", "delivery"):
        key, cur, st = f"{pre}_city", flat.get(f"{pre}_city"), flat.get(f"{pre}_state")
        if not cur or not st or (meta.get(key) or {}).get("source") in ("location_fix",) \
                or str((meta.get(key) or {}).get("source") or "").startswith("user_edit"):
            continue
        prev = db.scalar(select(LoadFieldSource).join(Load, Load.id == LoadFieldSource.load_id)
                         .where(Load.org_id == load.org_id, LoadFieldSource.source == "location_fix",
                                LoadFieldSource.field_key.in_(("pickup_city", "delivery_city")),
                                LoadFieldSource.evidence.ilike(f"%recognise '{cur}, {st}'%"))
                         .order_by(LoadFieldSource.updated_at.desc()).limit(1))
        if prev is None or not prev.value or str(prev.value).strip().lower() == cur.strip().lower():
            continue
        new = str(prev.value)
        apply_flat(db, load, {key: new})
        set_field_source(db, load, key, value=new, source="location_fix", confidence=0.9,
                         evidence=f"Truckstop does not recognise '{cur}, {st}' as written in the email; posted as '{new}' "
                                  f"(corrected before on another load)")
        log_activity(db, load.org_id, "location_corrected", "load", str(load.id),
                     f"{load.internal_load_id}: {pre} city '{cur}' -> '{new}' (known spelling fix)")


def _schedule_retry(db, load, rules, att, reason: str) -> None:
    max_retries = int(rules.get("max_post_retries", 5))
    load.retry_count += 1
    if load.retry_count > max_retries:
        transition(db, load, S.POSTING_FAILED, reason=f"gave up after {max_retries} retries: {reason}")
        notify(db, load.org_id, "failed", "Posting failed", f"{load.internal_load_id}: {reason}"[:500], load_id=load.id)
        return
    delay = RETRY_DELAYS[min(load.retry_count - 1, len(RETRY_DELAYS) - 1)]
    load.next_retry_at = utcnow() + timedelta(seconds=delay)
    att.retry_at = load.next_retry_at
    transition(db, load, S.RETRY_PENDING, reason=reason[:200])
    enqueue(db, "post_load", {"load_id": str(load.id), "retry": True}, org_id=load.org_id, delay_seconds=delay,
            dedupe_key=f"post:{load.id}")


def _record_posted(db, load, ts_id: str, payload: dict, response: dict, *, reconciled: bool) -> None:
    state = (response.get("loadState") or {}).get("loadStateDescription") if isinstance(response, dict) else None
    integ = ts_service.get_integration(db, load.org_id)
    env = integ.environment if integ else None
    existing = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == load.id))
    if existing is not None and existing.deleted_at is not None:
        # re-posted after "delete from Truckstop": point the record at the new posting (load_id is unique per load)
        existing.truckstop_load_id, existing.state, existing.payload, existing.response = str(ts_id), state, payload, response
        existing.reconciled, existing.deleted_at, existing.environment = reconciled, None, env
        db.flush()
    elif existing is None:
        try:
            with db.begin_nested():
                db.add(TruckstopPostedLoad(org_id=load.org_id, load_id=load.id, truckstop_load_id=str(ts_id), state=state,
                                           payload=payload, response=response, reconciled=reconciled, environment=env))
                db.flush()
        except IntegrityError:
            pass  # recorded concurrently (unique load_id) - never double count
    load.posted_at = utcnow()
    load.next_retry_at = None
    transition(db, load, S.POSTED_SUCCESSFULLY, reason="reconciled with Truckstop" if reconciled else "")
    log_activity(db, load.org_id, "load_posted", "load", str(load.id), f"{load.internal_load_id} posted to Truckstop ({ts_id})",
                 meta={"truckstop_load_id": str(ts_id), "reconciled": reconciled})
    notify(db, load.org_id, "posted", "Load posted to Truckstop", f"{load.internal_load_id} -> {ts_id}", load_id=load.id)


def reconcile_load(org_id, load_id) -> str:
    """After an uncertain create: ask Truckstop whether the load exists (documented search) before any retry.
    Returns POSTED_SUCCESSFULLY | NOT_FOUND | UNKNOWN (search itself failed -> stay in RETRY_PENDING)."""
    with session_scope() as db:
        load = load_by_id(db, org_id, load_id)
        client = ts_service.get_client(db, org_id)
        number = load_number(db, load)
    try:
        found = client.find_load_by_number(number)
    except TruckstopError as e:
        with session_scope() as db:
            load = load_by_id(db, org_id, load_id, for_update=True)
            log_activity(db, org_id, "reconcile_failed", "load", str(load_id), f"{number}: could not reconcile ({e}); will retry later")
            # The running post_load job holds the dedupe key, so a delayed job cannot be queued from here. Park the load until
            # next_retry_at instead; sweep_ready_loads only re-queues it once that time has passed (no tight retry loop).
            load.next_retry_at = utcnow() + timedelta(seconds=RECONCILE_RETRY_SECONDS)
        return "UNKNOWN"
    with session_scope() as db:
        load = load_by_id(db, org_id, load_id, for_update=True)
        last = db.scalar(select(TruckstopPostingAttempt).where(TruckstopPostingAttempt.load_id == load.id)
                         .order_by(TruckstopPostingAttempt.attempt_no.desc()).limit(1))
        if found:
            ts_id = found.get("loadId") or found.get("id")
            if load.status == S.READY_TO_POST:
                transition(db, load, S.POSTING_IN_PROGRESS)
            if load.status == S.POSTING_IN_PROGRESS or load.status == S.RETRY_PENDING:
                _record_posted(db, load, ts_id, {}, found, reconciled=True)
            if last:
                last.status = "RECONCILED_POSTED"
            return load.status
        if last and last.status in ("UNCERTAIN", "STARTED"):
            last.status = "FAILED"
            last.error_message = (last.error_message or "") + " | reconciled: not found on Truckstop"
        if load.status == S.POSTING_IN_PROGRESS:
            transition(db, load, S.RETRY_PENDING, reason="reconciled: not found, safe to retry")
    return "NOT_FOUND"


def recover_stuck_posts(db: Session) -> int:
    """Worker crash between phase 1 and 3 leaves POSTING_IN_PROGRESS. Mark attempt UNCERTAIN so we reconcile first."""
    n = 0
    cutoff = utcnow() - timedelta(minutes=10)
    for load in db.scalars(select(Load).where(Load.status == S.POSTING_IN_PROGRESS, Load.updated_at < cutoff)
                           .with_for_update(skip_locked=True)):
        att = db.scalar(select(TruckstopPostingAttempt).where(TruckstopPostingAttempt.load_id == load.id)
                        .order_by(TruckstopPostingAttempt.attempt_no.desc()).limit(1))
        if att and att.status == "STARTED":
            att.status, att.error_message = "UNCERTAIN", "worker interrupted during request"
        transition(db, load, S.RETRY_PENDING, reason="recovered stuck posting")
        enqueue(db, "post_load", {"load_id": str(load.id), "retry": True}, org_id=load.org_id, dedupe_key=f"post:{load.id}")
        n += 1
    return n


def sweep_ready_loads(db: Session) -> int:
    """Queue posting for READY_TO_POST loads (e.g. after Truckstop got configured or auto-posting re-enabled) and due retries."""
    n = 0
    for load in db.scalars(select(Load).where(Load.status == S.READY_TO_POST,
                                              (Load.next_retry_at.is_(None)) | (Load.next_retry_at <= utcnow()))):
        if _posting_allowed(db, load)[0]:
            if enqueue(db, "post_load", {"load_id": str(load.id)}, org_id=load.org_id, dedupe_key=f"post:{load.id}"):
                n += 1
    for load in db.scalars(select(Load).where(Load.status == S.RETRY_PENDING, Load.next_retry_at <= utcnow())):
        if enqueue(db, "post_load", {"load_id": str(load.id), "retry": True}, org_id=load.org_id, dedupe_key=f"post:{load.id}"):
            n += 1
    return n


# =============================================================== user corrections
def apply_user_edits(db: Session, load: Load, fields: dict, actor: str) -> None:
    """Persist reviewer corrections with provenance, then the caller revalidates (-> auto-post when valid)."""
    from .normalization import normalize_value, raw_present
    flat: dict = {}
    for key, raw in fields.items():
        if key not in FIELD_KEYS:
            raise ValueError(f"unknown field {key}")
        val = normalize_value(key, raw, business_today()) if raw_present(raw) else None
        if raw_present(raw) and val is None:
            raise ValueError(f"'{raw}' is not a valid value for {key}")
        flat[key] = val
        set_field_source(db, load, key, value=val, source=f"user_edit:{actor}", confidence=1.0 if val is not None else None,
                         evidence=None, conflict=False, candidates=[])
    apply_flat(db, load, flat)
    load.fingerprint = compute_fingerprint(to_flat(load))
    log_activity(db, load.org_id, "fields_edited", "load", str(load.id),
                 f"{load.internal_load_id}: edited {', '.join(sorted(flat))}", actor=actor, meta={"fields": sorted(flat)})


def revalidate_and_post(org_id, load_id, *, actor: str = "system") -> str:
    """validate -> (valid) post immediately. Used by the API after corrections and by retry actions."""
    with session_scope() as db:
        load = validate_and_route_locked(db, org_id, load_id, actor)
        status = load.status
    if status == S.READY_TO_POST:
        return post_load(org_id, load_id)
    return status


def validate_and_route_locked(db, org_id, load_id, actor):
    if load_by_id(db, org_id, load_id) is None:
        raise LookupError("load not found")
    return validate_and_route(db, load_id, actor=actor)


# =============================================================== Truckstop operations on posted loads
# Truckstop "Load State Reason Codes" (developer.truckstop.com/reference/load-states-and-reason-codes)
DELETE_REASONS = {"0": "Not specified", "1": "Expired", "2": "Cancelled", "3": "Shipper change", "4": "Delivered",
                  "5": "Dropped", "6": "Revoked", "7": "Duplicate"}


class UpdateRejected(ValueError):
    def __init__(self, message: str, issues: list[dict] | None = None):
        super().__init__(message)
        self.issues = issues or []


def _with_stop_ids(payload: dict, current: dict | None) -> dict:
    """PUT replaces the whole load ("values not supplied will be overwritten as null"). Send back the ids Truckstop gave
    the existing stops (matched by position) so the stops are updated, not replaced."""
    body = dict(payload)
    old = (current or {}).get("loadStops") or []
    if old and body.get("loadStops"):
        old = sorted(old, key=lambda s: s.get("sequence") or 0)
        stops = []
        for i, st in enumerate(body["loadStops"]):
            st = dict(st)
            if i < len(old) and old[i].get("id") and old[i].get("type") == st.get("type"):
                st["id"] = old[i]["id"]
            stops.append(st)
        body["loadStops"] = stops
    return body


ENV_LABEL = {"integration": "Truckstop staging (test)", "production": "Truckstop production", "mock": "the mock Truckstop"}


def _same_environment(db, org_id, posted) -> None:
    """A posting can only be changed in the Truckstop environment it was made in: after switching from staging to
    production, a staging load id means nothing to production (and the other way round)."""
    integ = ts_service.get_integration(db, org_id)
    now_env = integ.environment if integ else None
    if posted.environment and now_env and posted.environment != now_env:
        raise LookupError(f"This load was posted on {ENV_LABEL.get(posted.environment, posted.environment)}, not on "
                          f"{ENV_LABEL.get(now_env, now_env)}, so it cannot be changed or deleted from here.")


def update_posted(org_id, load_id, fields: dict, actor: str) -> None:
    """Edit a load that is live on Truckstop and send the change (PUT, full load). The edit is saved only when Truckstop
    accepts it; an invalid edit or a rejected update leaves both our copy and the posting unchanged."""
    with session_scope() as db:
        load = load_by_id(db, org_id, load_id, for_update=True)
        if load is None:
            raise LookupError("load not found")
        posted = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.org_id == org_id, TruckstopPostedLoad.load_id == load.id,
                                                             TruckstopPostedLoad.deleted_at.is_(None)))
        if load.status != S.POSTED_SUCCESSFULLY or posted is None:
            raise LookupError("load is not posted on Truckstop")
        _same_environment(db, org_id, posted)
        apply_user_edits(db, load, fields, actor)
        db.flush()
        integ = ts_service.get_integration(db, org_id)
        outcome = validate_load(db, load, get_rules(db, org_id), integ.mapping_config if integ else None,
                                post_as_user_id=integ.post_as_user_id if integ else None)
        if not outcome.is_valid or outcome.payload is None:
            db.rollback()
            raise UpdateRejected("The change was not sent: " + issues_summary(outcome.issues), outcome.issues)
        payload, guid, internal = outcome.payload, posted.truckstop_load_id, load.internal_load_id
        client = ts_service.get_client(db, org_id)
        try:
            current = client.get_load(guid).body
        except TruckstopError:
            current = None
        body = _with_stop_ids(payload, current if isinstance(current, dict) else None)
        res = client.update_load(guid, body)  # a TruckstopError propagates; the session rolls back our edit
        posted.payload, posted.response = body, res.body if isinstance(res.body, dict) else posted.response
        if isinstance(res.body, dict):
            posted.state = (res.body.get("loadState") or {}).get("loadStateDescription") or posted.state
        _save_validation(db, load, True, outcome.issues, payload)
        log_activity(db, org_id, "truckstop_updated", "load", str(load.id),
                     f"{internal} updated on Truckstop ({', '.join(sorted(fields))})", actor=actor,
                     meta={"truckstop_load_id": guid, "fields": sorted(fields)})


_LEGACY_REASONS = {"load covered": "0", "booked": "0", "load booked": "0", "load cancelled": "2", "cancelled": "2",
                   "posted in error": "7", "duplicate": "7", "other": "0"}


def delete_reason_code(reason) -> str:
    """Truckstop wants a numeric reason code (as a string). Older clients sent words ('Load covered')."""
    r = str(reason if reason is not None else "0").strip()
    if r in DELETE_REASONS:
        return r
    code = _LEGACY_REASONS.get(r.lower())
    if code is None:
        raise ValueError(f"unknown delete reason '{r}'")
    return code


def delete_posted(org_id, load_id, reason: str, comment: str, actor: str) -> None:
    reason = delete_reason_code(reason)
    with session_scope() as db:
        posted = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.org_id == org_id,
                                                             TruckstopPostedLoad.load_id == load_id,
                                                             TruckstopPostedLoad.deleted_at.is_(None)))
        if posted is None:
            raise LookupError("load is not posted on Truckstop")
        _same_environment(db, org_id, posted)
        client = ts_service.get_client(db, org_id)
        guid = posted.truckstop_load_id
    client.delete_load(guid, reason, comment)
    with session_scope() as db:
        posted = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.load_id == load_id))
        posted.deleted_at = utcnow()
        load = load_by_id(db, org_id, load_id, for_update=True)
        why = f"{DELETE_REASONS[reason]}" + (f": {comment}" if comment else "")
        transition(db, load, S.IGNORED, actor=actor, reason=f"deleted from Truckstop ({why})"[:200])
        log_activity(db, org_id, "truckstop_deleted", "load", str(load_id),
                     f"{load.internal_load_id} deleted from Truckstop - {why}"[:500], actor=actor,
                     meta={"reason": reason, "reason_label": DELETE_REASONS[reason], "comment": comment})


def posted_guid(db, org_id, load_id) -> str:
    p = db.scalar(select(TruckstopPostedLoad).where(TruckstopPostedLoad.org_id == org_id, TruckstopPostedLoad.load_id == load_id,
                                                    TruckstopPostedLoad.deleted_at.is_(None)))
    if p is None:
        raise LookupError("load is not posted on Truckstop")
    _same_environment(db, org_id, p)
    return p.truckstop_load_id


# ---- AI cost tracking: charge the AI calls to the person the email / load belongs to
def _charged(fn, purpose, who):
    import functools
    from . import ai_usage

    @functools.wraps(fn)
    def run(db, *a, **k):
        try:
            uid = who(db, *a)
        except Exception:
            uid = None
        with ai_usage.scope(uid, purpose):
            return fn(db, *a, **k)
    return run


def _mail_owner(db, message_id, *a):
    from ..models import ConnectedEmailAccount
    return db.scalar(select(ConnectedEmailAccount.user_id).join(GmailMessage, GmailMessage.account_id == ConnectedEmailAccount.id)
                     .where(GmailMessage.id == message_id))


def _load_owner(db, load, *a):
    if isinstance(load, Load):
        return load.owner_user_id
    return db.scalar(select(Load.owner_user_id).where(Load.id == load))


process_message = _charged(process_message, "reading emails", _mail_owner)
validate_and_route = _charged(validate_and_route, "checking loads", _load_owner)
_ai_review = _charged(_ai_review, "AI review", _load_owner)
_fix_invalid_locations = _charged(_fix_invalid_locations, "fixing locations", _load_owner)
