"""End-to-end scenarios A-D plus validation / duplicate / conflict behaviour (mock Truckstop, fake LLM)."""
from sqlalchemy import func, select
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import Load, TruckstopPostedLoad, TruckstopPostingAttempt, LoadValidationResult
from app.services import orchestrator as orch
from app.services.rules import save_rules
from app.services.load_repo import load_by_id
from .helpers import *  # noqa


def issues_of(lid):
    with session_scope() as db:
        return orch.latest_validation(db, db.get(Load, lid)).issues


def test_scenario_a_complete_load_auto_posts(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    assert mock_ts.create_calls == 1
    sent = next(iter(mock_ts.loads.values()))
    # official structure / documented names
    assert sent["equipmentAttributes"]["equipmentTypeId"] == 43  # Van, from the official table
    assert sent["loadStops"][0]["location"] == {"city": "Dallas", "state": "TX", "countryCode": "USA"}
    assert sent["Dimensional"]["weight"] == 40000.0
    assert sent["rateAttributes"]["postedAllInRate"] == {"amount": 2500.0, "currencyCode": "USD"}
    with session_scope() as db:
        p = db.scalar(select(TruckstopPostedLoad))
        assert p.truckstop_load_id and p.payload and p.response


def test_scenario_b_missing_weight_goes_to_review(org, mock_ts):
    body = body_for_complete()
    f = complete_fields(body)
    del f["weight"]
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW
    assert mock_ts.create_calls == 0
    assert any(i["code"] == "missing_required" and i["field"] == "weight" for i in issues_of(lid))


def test_scenario_c_correction_revalidates_and_auto_posts(org, mock_ts):
    body = body_for_complete()
    f = complete_fields(body)
    del f["weight"]
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": f}]}))
    with session_scope() as db:
        orch.apply_user_edits(db, db.get(Load, lid), {"weight": "40000"}, "user@acme.test")
    assert orch.revalidate_and_post(org["org_id"], lid, actor="user@acme.test") == S.POSTED_SUCCESSFULLY
    assert mock_ts.create_calls == 1


def test_scenario_d_temporary_error_retries_without_duplicate(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    mock_ts.script.extend(["unavailable"])
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.RETRY_PENDING  # NOT "needs review": the data was fine
    assert orch.post_load(org["org_id"], lid) == S.POSTED_SUCCESSFULLY
    assert len(mock_ts.loads) == 1
    with session_scope() as db:
        statuses = [a.status for a in db.scalars(select(TruckstopPostingAttempt).order_by(TruckstopPostingAttempt.attempt_no))]
    assert statuses == ["RETRYABLE", "SUCCEEDED"]


def test_timeout_where_server_created_load_is_reconciled_not_duplicated(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    mock_ts.script.append("timeout_created")
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.RETRY_PENDING
    assert orch.post_load(org["org_id"], lid) == S.POSTED_SUCCESSFULLY
    assert mock_ts.create_calls == 1  # never re-posted
    assert len(mock_ts.loads) == 1
    with session_scope() as db:
        assert db.scalar(select(TruckstopPostedLoad)).reconciled is True


def test_timeout_where_server_did_not_create_then_retry_posts_once(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    mock_ts.script.append("timeout_not_created")
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert orch.post_load(org["org_id"], lid) == S.POSTED_SUCCESSFULLY
    assert mock_ts.create_calls == 2 and len(mock_ts.loads) == 1


def test_uncertain_and_search_down_does_not_retry_blindly(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    mock_ts.script.append("server_error")
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    mock_ts.search_fail = True
    assert orch.post_load(org["org_id"], lid) == "UNKNOWN"
    assert mock_ts.create_calls == 1  # no second create while outcome is unknown
    assert status_of(lid) == S.RETRY_PENDING


def test_rejected_payload_is_posting_failed_not_retried(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    mock_ts.script.append("invalid")
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.POSTING_FAILED


def test_auth_failure_retries_and_notifies(org, mock_ts):
    body = body_for_complete()
    mid = add_message(org, body)
    mock_ts.script.append("auth")
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.RETRY_PENDING
    from app.models import Notification
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(Notification).where(Notification.kind == "truckstop_auth")) == 1


def test_conflicting_weight_between_email_and_attachment_is_flagged(org, mock_ts):
    body = body_for_complete() + " Weight 40,000 lbs."
    f = complete_fields(body)
    f["weight"] = [cand("40,000 lbs", "40,000 lbs"), cand("45000", "Weight: 45000", source="attachment:rc.csv")]
    from app.models import GmailAttachment
    att = GmailAttachment(filename="rc.csv", extraction_status="DONE", extracted_text="Weight: 45000")
    mid = add_message(org, body, attachments=[att])
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW
    assert any(i["kind"] == "conflict" and i["field"] == "weight" for i in issues_of(lid))
    assert mock_ts.create_calls == 0


def test_fabricated_value_without_real_evidence_is_dropped(org, mock_ts):
    body = body_for_complete()
    f = complete_fields(body)
    f["weight"] = [cand("42000", "weight is 42000 lbs")]  # quote does not exist in the email
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW
    assert any(i["code"] == "missing_required" and i["field"] == "weight" for i in issues_of(lid))


def test_unsupported_equipment_goes_to_review(org, mock_ts):
    body = body_for_complete().replace("Dry Van", "Hovercraft")
    f = complete_fields(body)
    f["equipment_type"] = [cand("Hovercraft", "Hovercraft")]
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW
    assert any(i["code"] == "equipment_unmapped" for i in issues_of(lid))


def test_invalid_state_and_past_date(org, mock_ts):
    body = "Pickup Dallas, ZZ yesterday-ish 2020-01-02 to Atlanta, GA Dry Van 40,000 lbs general freight"
    f = complete_fields(body)
    f["pickup_state"] = [cand("ZZ", "Dallas, ZZ")]
    f["pickup_date"] = [cand("2020-01-02", "2020-01-02")]
    f["delivery_city"] = [cand("Atlanta", "Atlanta, GA")]
    f["equipment_type"] = [cand("Dry Van", "Dry Van")]
    f["weight"] = [cand("40,000 lbs", "40,000 lbs")]
    f["commodity"] = [cand("general freight", "general freight")]
    f["customer_load_reference"] = []
    del f["customer_load_reference"], f["rate"]
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": f}]}))
    codes = {i["code"] for i in issues_of(lid)}
    assert {"invalid_value", "date_in_past"} <= codes
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW


def test_delivery_before_pickup(org, mock_ts):
    body = body_for_complete() + " Delivery 2020-01-01"
    f = complete_fields(body)
    f["delivery_date"] = [cand("2020-01-01", "2020-01-01")]
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert any(i["code"] == "delivery_before_pickup" for i in issues_of(lid))


def test_exact_duplicate_is_blocked_and_posted_once(org, mock_ts):
    body = body_for_complete()
    llm = FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]})
    (a,) = run_pipeline(org, add_message(org, body, mid="m1"), llm)
    (b,) = run_pipeline(org, add_message(org, "FWD: " + body, mid="m2", subject="Fwd: Load REF123"), llm)
    assert status_of(a) == S.POSTED_SUCCESSFULLY
    assert status_of(b) == S.DUPLICATE_DETECTED
    assert mock_ts.create_calls == 1


def test_multiple_loads_in_one_email(org, mock_ts):
    body = body_for_complete() + " Also: Chicago, IL to Miami, FL Reefer 38,000 lbs frozen food REF999 pickup " + future(6)
    f1 = complete_fields(body)
    f2 = {"pickup_city": [cand("Chicago", "Chicago, IL")], "pickup_state": [cand("IL", "Chicago, IL")],
          "pickup_date": [cand(future(6), future(6))], "delivery_city": [cand("Miami", "Miami, FL")],
          "delivery_state": [cand("FL", "Miami, FL")], "equipment_type": [cand("Reefer", "Reefer")],
          "weight": [cand("38,000 lbs", "38,000 lbs")], "commodity": [cand("frozen food", "frozen food")],
          "customer_load_reference": [cand("REF999", "REF999")]}
    mid = add_message(org, body)
    ids = run_pipeline(org, mid, FakeLLM(classification={"category": "MULTIPLE_LOADS", "is_freight_related": True, "confidence": .9},
                                          extraction={"loads": [{"fields": f1}, {"fields": f2}]}))
    assert [status_of(i) for i in ids] == [S.POSTED_SUCCESSFULLY] * 2
    assert mock_ts.create_calls == 2


def test_non_load_email_is_ignored(org, mock_ts):
    mid = add_message(org, "Check out our newsletter!")
    ids = run_pipeline(org, mid, FakeLLM(classification={"category": "NON_LOAD_EMAIL", "is_freight_related": False, "confidence": .99}))
    assert ids == []
    from app.models import GmailMessage
    with session_scope() as db:
        assert db.get(GmailMessage, mid).status == "IGNORED"


def test_freight_email_with_nothing_extracted_is_not_lost(org, mock_ts):
    mid = add_message(org, "We have a load for you, call me")
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": []}))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW


def test_global_kill_switch_prevents_posting(org, mock_ts):
    with session_scope() as db:
        save_rules(db, org["org_id"], {"auto_posting_enabled": False})
    body = body_for_complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.READY_TO_POST and mock_ts.create_calls == 0
    with session_scope() as db:
        save_rules(db, org["org_id"], {"auto_posting_enabled": True})
        assert orch.sweep_ready_loads(db) == 1


def test_concurrent_post_attempts_create_one_load(org, mock_ts):
    import threading
    body = body_for_complete()
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}), post=False)
    ts = [threading.Thread(target=orch.post_load, args=(org["org_id"], lid)) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert mock_ts.create_calls == 1 and status_of(lid) == S.POSTED_SUCCESSFULLY


def test_tenant_isolation(org, mock_ts):
    from app.models import Organization
    with session_scope() as db:
        other = Organization(name="Other")
        db.add(other)
        db.flush()
        oid = other.id
    body = body_for_complete()
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}), post=False)
    with session_scope() as db:
        assert load_by_id(db, oid, lid) is None
        assert load_by_id(db, org["org_id"], lid) is not None
