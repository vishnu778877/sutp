"""Edge cases found in the real inbox (Dec 2026): customer defaults vs the AI reviewer, 'either' trailers, overnight
windows, daily ready lists, several trucks on one lane, repeated signature logos, and file formats."""
import io
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import select
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import CustomerProfile, GmailAttachment, Load, LoadValidationResult
from app.policy import customers as cust
from app.policy.settings import save_policy
from app.services import documents as d
from app.services import orchestrator as orch
from app.services.load_repo import apply_flat, compute_fingerprint, field_meta, to_flat
from app.services.normalization import is_overnight, resolve_candidates
from app.services.truckstop.mapping import build_payload, map_equipment, merged_mapping
from app.timeutil import business_today
from .helpers import *  # noqa

M = merged_mapping(None)


def issues_of(lid):
    with session_scope() as db:
        return db.scalar(select(LoadValidationResult).where(LoadValidationResult.load_id == lid)
                         .order_by(LoadValidationResult.created_at.desc()).limit(1)).issues


def fields_with(body, **extra):
    f = complete_fields(body)
    for k, v in extra.items():
        if v is None:
            f.pop(k, None)
        else:
            f[k] = [cand(v, v)]
    return f


def policy_on(org):
    with session_scope() as db:
        save_policy(db, org["org_id"], {"enabled": True, "rules": []})


def add_customer(org, **kw):
    with session_scope() as db:
        c = CustomerProfile(org_id=org["org_id"], name=kw.pop("name", "Pinecrest"), **kw)
        db.add(c)
        db.flush()
        return c.id


# ---------------------------------------------------------------- equipment wording
@pytest.mark.parametrize("text,eid", [
    ("48' FLATBED or STEPDECK", 16), ("FB/SD/C/CS", 16), ("FLATBED 48/53 or STEPDECK 53", 16),
    ("Tandem", 12), ("TRI-AXLE", 12), ("8' tarps or conestoga", 12), ("OVER THE ROAD VAN", 43),
    ("FULL DRYVAN", 43), ("dry van/reefer", 53), ("Flatbed or Van", 48), ("Reefer 53'", 31), ("stepdeck", 37),
    ("FLAT BED TRUCKS", 12), ("Flatbed w/ tarps", 12), ("1X40HQ", 8), ("hot shot or box truck", 20), ("MAXI", 27),
    ("53ft flatbed", 12), ("Flatbed", 12)])
def test_equipment_wording_from_real_emails(text, eid):
    assert map_equipment(text, M) == eid


def test_open_deck_alternatives_are_one_value_but_van_vs_reefer_stays_a_conflict():
    r = resolve_candidates("equipment_type", [cand("48' FLATBED"), cand("STEPDECK")])
    assert not r["conflict"] and map_equipment(r["value"], M) == 16  # Truckstop "Flatbed or Step Deck"
    assert resolve_candidates("equipment_type", [cand("Dry Van"), cand("Reefer")])["conflict"]


def test_lumber_list_with_stepdeck_option_posts_as_flatbed_or_step_deck(org, mock_ts):
    body = body_for_complete() + " ALL LOADS FIT A STANDARD 48 FOOT FLATBED. S - STEPDECK"
    f = complete_fields(body)
    f["equipment_type"] = [cand("48 FOOT FLATBED", "48 FOOT FLATBED"), cand("STEPDECK", "S - STEPDECK")]
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    assert list(mock_ts.loads.values())[-1]["equipmentAttributes"]["equipmentTypeId"] == 16


# ---------------------------------------------------------------- time windows
def test_overnight_unload_window_is_valid_and_ends_the_next_morning(org, mock_ts):
    assert is_overnight("22:00", "05:00") and not is_overnight("08:00", "04:00") and not is_overnight("10:00", "09:00")
    body = body_for_complete() + f" Deliver {future(6)}, unload 22:00 - 05:00 ONLY"
    f = fields_with(body, delivery_early_time="22:00", delivery_late_time="05:00", delivery_date=future(6))
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    stop = list(mock_ts.loads.values())[-1]["loadStops"][1]
    assert stop["earlyDateTime"] == f"{future(6)}T22:00:00" and stop["lateDateTime"] == f"{future(7)}T05:00:00"


def test_missing_equipment_is_reported_once_not_as_none_unmapped(org, mock_ts):
    body = body_for_complete()
    (lid,) = run_pipeline(org, add_message(org, body),
                          FakeLLM(extraction={"loads": [{"fields": fields_with(body, equipment_type=None)}]}))
    msgs = [i["message"] for i in issues_of(lid)]
    assert any("Equipment Type is required" in m for m in msgs) and not any("'None'" in m for m in msgs)


# ---------------------------------------------------------------- duplicates
def test_three_bookings_on_one_lane_in_one_list_are_three_trucks(org, mock_ts):
    body = body_for_complete() + " Bookings 400101 400102 400103"
    loads = [{"fields": fields_with(body, customer_load_reference=r)} for r in ("400101", "400102", "400103")]
    lids = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": loads}))
    assert [status_of(l) for l in lids] == [S.POSTED_SUCCESSFULLY] * 3 and mock_ts.create_calls == 3


def test_identical_rows_in_one_email_are_separate_trucks(org, mock_ts):
    body = body_for_complete()
    loads = [{"fields": complete_fields(body)}, {"fields": complete_fields(body)}]
    lids = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": loads}))
    assert [status_of(l) for l in lids] == [S.POSTED_SUCCESSFULLY] * 2


def test_daily_list_repeat_of_a_live_booking_is_not_posted_twice(org, mock_ts):
    body = body_for_complete()
    run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    f = fields_with(body, pickup_date=future(6))  # tomorrow's copy of the list moved the date: same booking, same lane
    (lid,) = run_pipeline(org, add_message(org, body, mid="m2", thread="t2"), FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.DUPLICATE_DETECTED and mock_ts.create_calls == 1


def test_relist_after_the_earlier_posting_date_passed_is_posted(org, mock_ts):
    body = body_for_complete()
    (first,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    with session_scope() as db:
        l = db.get(Load, first)
        apply_flat(db, l, {"pickup_date": (business_today() - timedelta(days=2)).isoformat()})
        l.fingerprint = compute_fingerprint(to_flat(l))
    (lid,) = run_pipeline(org, add_message(org, body, mid="m2", thread="t2"),
                          FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY and mock_ts.create_calls == 2


def test_different_booking_numbers_on_the_same_lane_are_not_possible_duplicates(org, mock_ts):
    body = body_for_complete() + " 400101 400102"
    run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [
        {"fields": fields_with(body, customer_load_reference="400101")}]}))
    (lid,) = run_pipeline(org, add_message(org, body, mid="m2", thread="t2"), FakeLLM(extraction={"loads": [
        {"fields": fields_with(body, customer_load_reference="400102")}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY


# ---------------------------------------------------------------- ready lists
def test_ready_since_date_before_the_email_means_available_now(org, mock_ts):
    stated = (business_today() - timedelta(days=7)).isoformat()
    body = body_for_complete() + f" Date Ready {stated}"
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": fields_with(body, pickup_date=stated)}]}))
    with session_scope() as db:
        l = db.get(Load, lid)
        expected, _ = cust.next_available(l.message.received_at, "12:00")
        assert to_flat(l)["pickup_date"] == expected and expected >= business_today().isoformat()
        assert field_meta(db, l)["pickup_date"]["source"] == "ready_date_rule"
    assert status_of(lid) == S.POSTED_SUCCESSFULLY


def test_ready_rule_leaves_stale_and_very_old_dates_for_a_person(org, mock_ts):
    old = (business_today() - timedelta(days=90)).isoformat()
    body = body_for_complete() + f" {old}"
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": fields_with(body, pickup_date=old)}]}))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW and any(i["code"] == "date_in_past" for i in issues_of(lid))
    past = (business_today() - timedelta(days=3)).isoformat()
    body = body_for_complete() + f" {past} delivered {past}"
    f = fields_with(body, pickup_date=past, delivery_date=past)
    (lid,) = run_pipeline(org, add_message(org, body, mid="m2", thread="t2"), FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW  # delivery day gone too: stale


def test_late_processing_never_gives_a_day_that_is_over():
    received = datetime.now(timezone.utc) - timedelta(days=4)
    day, why = cust.next_available(received, "12:00")
    assert day >= business_today().isoformat() and "processed" in why


def test_next_available_date_token_in_a_rule():
    from app.policy import engine
    from app.policy.schema import Rule
    Rule.model_validate({"id": "x", "name": "x", "actions": [{"type": "fill", "field": "pickup_date", "value": "next_available"}]})
    ctx = engine.context({}, received_at=datetime.now(timezone.utc))
    assert engine.date_value("next_available", ctx) >= business_today().isoformat()


# ---------------------------------------------------------------- AI reviewer vs company rules
FLAG_WEIGHT = {"verdict": "flag", "summary": "weight not in email", "problems": [
    {"field": "weight", "severity": "error", "problem": "The document does not state a weight; 48000 lbs is invented.",
     "suggested_value": None, "evidence": "Dallas, TX"}]}
FLAG_WEIGHT_NO_FIELD = {"verdict": "flag", "summary": "x", "problems": [
    {"field": None, "severity": "error", "problem": "The weight of 48000 lbs is not stated in the source document.",
     "suggested_value": None, "evidence": "Dallas, TX"}]}


@pytest.mark.parametrize("review", [FLAG_WEIGHT, FLAG_WEIGHT_NO_FIELD])
def test_reviewer_cannot_block_a_customer_default(org, mock_ts, monkeypatch, review):
    policy_on(org)
    add_customer(org, email_domains=["cust.test"], default_weight_lbs=48000)
    rev = FakeLLM(review=review)
    monkeypatch.setattr(orch, "review_llm", lambda db, org_id: (rev, None))
    body = body_for_complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": fields_with(body, weight=None)}]}))
    assert "VALUES SET BY THE COMPANY'S OWN RULES" in rev.review_prompts[0] and "- weight: 48000" in rev.review_prompts[0]
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    assert any(i["code"] == "ai_review" and i["severity"] == "warning" for i in issues_of(lid))


def test_reviewer_still_blocks_a_value_read_from_the_email(org, mock_ts, monkeypatch):
    rev = FakeLLM(review={"verdict": "flag", "summary": "x", "problems": [
        {"field": "weight", "severity": "error", "problem": "Weight belongs to another load.", "suggested_value": None,
         "evidence": "40,000 lbs"}]})
    monkeypatch.setattr(orch, "review_llm", lambda db, org_id: (rev, None))
    body = body_for_complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW


# ---------------------------------------------------------------- attachments
def test_same_logo_is_not_sent_to_the_ai_again(org, mock_ts):
    def logo(status, text=None):
        return GmailAttachment(gmail_attachment_id="a", filename="image001.png", mime_type="image/png", size_bytes=9540,
                               sha256="f" * 64, storage_key=None, extraction_status=status, extracted_text=text)
    add_message(org, "first", attachments=[logo("DONE", "ACME LOGISTICS")])
    m2 = add_message(org, "second", mid="m2", thread="t2", attachments=[logo("PENDING")])
    with session_scope() as db:
        att = db.scalar(select(GmailAttachment).where(GmailAttachment.extraction_status == "PENDING"))
        assert orch._reuse_earlier_read(db, att) and att.extracted_text == "ACME LOGISTICS" and att.extraction_status == "DONE"


def test_text_with_nul_bytes_is_stored_safely():
    assert d.extract_text("list.txt", b"Load\x00 Dallas") == "Load Dallas"


def test_html_tsv_and_outlook_attachments():
    assert "Dallas | TX" in d.extract_text("list.html", b"<table><tr><td>Dallas</td><td>TX</td></tr></table>")
    assert "Dallas | TX" in d.extract_text("list.tsv", b"City\tState\nDallas\tTX\n")
    assert d.effective_filename("Load list", "application/vnd.ms-outlook") == "Load list.msg"
    with pytest.raises(ValueError, match="Outlook"):
        d.extract_text("x.msg", b"not an outlook file")


def test_word_97_paragraphs_become_lines():
    from pathlib import Path
    text = d.extract_text("tender.doc", (Path(__file__).parent / "fixtures" / "load_tender.doc").read_bytes())
    assert "\r" not in text and "\n" in text


def test_iphone_heic_photo_is_read_like_any_image():
    pillow_heif = pytest.importorskip("pillow_heif")
    from PIL import Image
    pillow_heif.register_heif_opener()
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), "white").save(buf, format="HEIF")
    with pytest.raises(d.NeedsVision):
        d.extract_text("IMG_0001.HEIC", buf.getvalue())


# ---------------------------------------------------------------- towns Truckstop does not know
def _post_to(org, mock_ts, city, state, script, llm_fix=None, mid="m1"):
    from collections import deque
    mock_ts.script = deque(script)
    body = body_for_complete().replace("Atlanta, GA", f"{city}, {state}")
    f = fields_with(body, delivery_city=city, delivery_state=state, customer_load_reference=None)
    f["delivery_city"] = [cand(city, f"{city}, {state}")]
    f["delivery_state"] = [cand(state, f"{city}, {state}")]
    (lid,) = run_pipeline(org, add_message(org, body, mid=mid, thread=mid),
                          FakeLLM(extraction={"loads": [{"fields": f}]}, city_fix=llm_fix))
    return lid


def test_courthouse_spelling_is_corrected_and_posted_once_more(org, mock_ts):
    lid = _post_to(org, mock_ts, "CAPE MAY COURTHOUSE", "NJ", ["invalid_location", "ok"])
    assert status_of(lid) == S.POSTED_SUCCESSFULLY and mock_ts.create_calls == 2
    with session_scope() as db:
        l = db.get(Load, lid)
        assert to_flat(l)["delivery_city"] == "CAPE MAY COURT HOUSE"
        assert field_meta(db, l)["delivery_city"]["source"] == "location_fix"


def test_misspelt_town_is_corrected_by_the_ai_only_when_it_is_the_same_name(org, mock_ts):
    lid = _post_to(org, mock_ts, "PUNXSUTAWNY", "PA", ["invalid_location", "ok"], llm_fix="Punxsutawney")
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    with session_scope() as db:
        assert to_flat(db.get(Load, lid))["delivery_city"].lower() == "punxsutawney"
    lid = _post_to(org, mock_ts, "SMALLVILLE", "PA", ["invalid_location"], llm_fix="Pittsburgh", mid="m2")
    assert status_of(lid) == S.POSTING_FAILED  # a different town is never substituted


def test_a_corrected_town_is_not_corrected_again(org, mock_ts):
    lid = _post_to(org, mock_ts, "CAPE MAY COURTHOUSE", "NJ", ["invalid_location", "invalid_location", "ok"])
    assert status_of(lid) == S.POSTING_FAILED and mock_ts.create_calls == 2
