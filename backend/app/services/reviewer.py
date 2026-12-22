"""Second-opinion review agent.

A load that passed every rule check is, before it is posted automatically, handed to a second AI agent (preferably a
different model from the one that extracted it) together with the original email and attachment text. The agent checks
each value against the source and reports problems. It never changes data: an error-level problem sends the load to
Needs Human Review with the agent's explanation and suggested value; warnings are shown but do not block.

Safety: the source documents are untrusted (same prompt-injection guard as extraction), and an error-level problem must
quote evidence that really occurs in the source, otherwise it is downgraded to a warning, so a hallucinating reviewer
cannot block loads with invented claims."""
import json
from typing import Any, Literal
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..fields import FIELD_BY_KEY
from ..models import GmailMessage, Load
from . import ai
from .load_repo import field_meta, to_flat
from .llm.providers import LLMError

MAX_DOC_CHARS = 40_000


class ReviewProblem(BaseModel):
    field: str | None = None
    severity: Literal["error", "warning"]
    problem: str
    suggested_value: Any = None
    evidence: str = ""


class Review(BaseModel):
    verdict: Literal["approve", "flag"]
    problems: list[ReviewProblem] = Field(default_factory=list)
    summary: str = ""


REVIEW_SYSTEM = f"""You are a meticulous freight-load reviewer (second check) at a freight brokerage. {ai.INJECTION_GUARD}
Another AI extracted a load from the email below; it is about to be posted automatically to the Truckstop load board, where
carriers will book it. Check the EXTRACTED LOAD against the source documents and report real mistakes only.
Check especially:
- every value is supported by the documents (no invented values); pickup = origin, delivery = destination (not swapped)
- weight unit: the extracted weight is in POUNDS; kg or tons in the source must have been converted (1 kg = 2.20462 lbs)
- dates: right month/day/year; pickup date is the pickup, not the delivery or the email date. A pickup WINDOW ("Pickup
  Window Start" / "Pickup Window End") is posted as its start date, or as today's date while the window is open (started
  but not ended): that is correct, not a problem
- rate: right amount, and flat vs per-mile not mixed up; rate belongs to this load
- truck count, equipment type, and special requirements (TWIC, tarps, hazmat, temperature) match the source
- in an email with several loads: every value comes from THIS load's row/section, not from another load
- the email really offers a load to be hauled (not a rate confirmation, carrier capacity offer, invoice, or status update)
Severity "error" = a value is wrong or contradicted by the documents, or this is not a postable load: it must not be posted
as is. Severity "warning" = worth a look but not wrong. A value the documents state for THIS load but the extracted load
lacks is a "warning", except the number of trucks/loads when the documents say more than 1: that is an "error" (carriers would
book only one truck). Other missing optional information is NOT a problem. "field" must be one of these keys (or null for
the load as a whole): {", ".join(FIELD_BY_KEY)}. Formatting
differences (e.g. "Flat bed" vs "Flatbed", "CT" vs "Connecticut", 2026-12-07 vs 12/7/26) are NOT problems.
For each problem give the field key, a short explanation, the corrected value if the documents state it, and "evidence": a
short exact quote from the documents. verdict = "flag" if there is any error, else "approve"."""


def _docs(msg: GmailMessage) -> list[dict]:
    docs = [{"id": "email_body", "text": msg.body_text[:MAX_DOC_CHARS]}]
    if (msg.subject or "").strip():  # "Hot shot option Coaldale AB to Franklin MN": the route can be only in the subject
        docs.append({"id": "email_subject", "text": msg.subject})
    for a in msg.attachments:
        if a.extraction_status == "DONE" and a.extracted_text:
            docs.append({"id": f"attachment:{a.filename}", "text": a.extracted_text[:MAX_DOC_CHARS]})
    return docs


def _supported(p: ReviewProblem, source: str) -> bool:
    """An error must be backed by the email: its quote occurs there, or the corrected value it suggests does (models often
    paraphrase quotes from tables, e.g. "48000 lbs" for a '48000' cell under a 'Wght' header)."""
    if p.evidence and ai.evidence_in_source(p.evidence, source):
        return True
    v = p.suggested_value
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if v in (None, "") or isinstance(v, bool):
        return not p.evidence  # e.g. "this is a rate confirmation, not a load": nothing to quote or suggest
    s = str(v)
    if isinstance(v, int) and len(s) > 3:  # 48000 also matches "48,000"
        return ai.evidence_in_source(s, source) or ai.evidence_in_source(f"{v:,}", source)
    return ai.evidence_in_source(s, source)


# sources whose values were chosen by the company, not read from the email
RULE_SOURCES = {"customer_profile", "policy_rule", "ready_date_rule", "user_edit", "location_fix"}


def _states_other_value(p: "ReviewProblem", value, source: str) -> bool:
    """The reviewer quotes a different value for the field that really is in the email (e.g. the email does give a
    weight and the customer default was used by mistake): that still blocks the load."""
    v = p.suggested_value
    if v in (None, "") or isinstance(v, bool) or str(v).strip().lower() == str(value).strip().lower():
        return False
    try:
        if float(v) == float(value):
            return False
    except (TypeError, ValueError):
        pass
    return bool(p.evidence) and ai.evidence_in_source(p.evidence, source) and _supported(p, source)


def review_load(db: Session, load: Load, llm, llm_cfg=None) -> tuple[list[dict], dict]:
    """Returns (validation issues, record for the activity log). Raises LLMError when no AI could do the review."""
    msg = db.get(GmailMessage, load.message_id)
    if msg is None:
        return [], {"skipped": "no source email"}
    flat = {k: v for k, v in to_flat(load).items() if v not in (None, "", [], {})}
    siblings = db.scalar(select(Load.load_index).where(Load.message_id == msg.id).order_by(Load.load_index.desc()).limit(1))
    total = (siblings or 0) + 1
    labelled = {f"{k} ({FIELD_BY_KEY[k].label})" if k in FIELD_BY_KEY else k: v for k, v in flat.items()}
    docs = _docs(msg)
    user = ai._build_user(msg.subject, msg.sender, msg.received_at.isoformat(), docs)
    from ..timeutil import business_today
    user += (f"\n\nTODAY (business date): {business_today().isoformat()}"
             f"\n\nEXTRACTED LOAD (load {load.load_index + 1} of {total} found in this email; weight in lbs, dates ISO):\n"
             + json.dumps(labelled, default=str, indent=1))
    rule_set = {k: m for k, m in field_meta(db, load).items()
                if m.get("source") in RULE_SOURCES and k in flat}  # values our own rules (or a person) chose
    if rule_set:
        user += ("\n\nVALUES SET BY THE COMPANY'S OWN RULES, NOT TAKEN FROM THE EMAIL (correct by policy: do NOT report "
                 "them as unsupported, invented or missing from the documents; report one only if the documents "
                 "clearly state a DIFFERENT value for this load):\n"
                 + "\n".join(f"- {k}: {flat[k]} ({(m.get('evidence') or m.get('source'))[:200]})" for k, m in rule_set.items()))
    review, res = ai._call_validated(llm, REVIEW_SYSTEM, user, Review)

    source = "\n".join(d["text"] for d in docs)
    issues = []
    for p in review.problems:
        key = (p.field or "").split(" (")[0].strip().lower()  # the model may echo the "key (Label)" form it was shown
        field = key if key in FIELD_BY_KEY else next((k for k, f in FIELD_BY_KEY.items() if f.label.lower() == key), None)
        sev = p.severity
        if field is None and rule_set:  # "The document does not state a weight..." with no field named
            named = [k for k in rule_set if k.replace("_", " ") in p.problem.lower()]
            field = named[0] if len(named) == 1 else None
        if sev == "error" and not _supported(p, source):
            sev = "warning"  # neither the quote nor the suggested value is in the email: an unsupported claim cannot block
        if sev == "error" and field in rule_set and not _states_other_value(p, flat.get(field), source):
            sev = "warning"  # a rule's value (customer default, ready-date rule, a person's edit) is not a mistake
        msg_txt = f"AI reviewer: {p.problem}"
        if p.suggested_value not in (None, ""):
            msg_txt += f" Suggested: {p.suggested_value}."
        issues.append({"code": "ai_review", "kind": "ai_review", "severity": sev, "field": field, "message": msg_txt[:500],
                       "suggested_value": p.suggested_value, "evidence": p.evidence[:300]})
    cfg = getattr(llm, "last_cfg", None) or llm_cfg
    record = {"verdict": review.verdict, "summary": review.summary[:500], "problems": len(issues),
              "errors": sum(1 for i in issues if i["severity"] == "error"),
              "model": f"{cfg.provider}/{cfg.model}" if cfg is not None else None}
    return issues, record


__all__ = ["review_load", "Review", "ReviewProblem", "LLMError"]
