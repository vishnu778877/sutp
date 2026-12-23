"""Customers who re-send the same list every hour (no dates, no booking numbers), rate changes on a live load, spelling
fixes Truckstop taught us, rate-type wording, and finding a load by the number carriers read on Truckstop."""
from collections import deque
from datetime import timedelta
from sqlalchemy import select
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import BackgroundJob, CustomerProfile, Load
from app.policy.settings import save_policy
from app.services import orchestrator as orch
from app.services.load_repo import apply_flat, compute_fingerprint, set_field_source, to_flat
from app.services.normalization import norm_rate_type
from app.api.loads import internal_id_from_search
from app.timeutil import business_today
from .helpers import *  # noqa
from .test_edge_cases import fields_with, issues_of

LIST = ("Loads to MOVE. Roanoke, VA to Lewisburg, PA 47800 lbs $1600. FLAT BED. Flatbed. FLAT BED TRUCKS. "
        "Houston, TX to Hosuton, TX. Pickup {d}. Rate $2700. Rate Type: Bid. Base Rate (Truckload based). "
        "Contact Ulis. Contact Kim.")


def _customer(org, same_day=False):
    with session_scope() as db:
        save_policy(db, org["org_id"], {"enabled": True, "rules": []})
        c = CustomerProfile(org_id=org["org_id"], name="Northwind Steel", email_domains=["cust.test"],
                            same_day_pickup=same_day, pickup_cutoff="23:59", default_commodity="steel")
        db.add(c)


def _row(body, equipment="FLAT BED", rate="1600", date=None, **extra):
    f = fields_with(body, customer_load_reference=None, pickup_city="Roanoke", pickup_state="VA",
                    delivery_city="Lewisburg", delivery_state="PA", weight="47800 lbs", **extra)
    f["equipment_type"] = [cand(equipment, equipment)]
    f["rate"] = [cand(rate, f"${rate}")]
    if date is None:
        f.pop("pickup_date", None)
    else:
        f["pickup_date"] = [cand(date, date)]
    return f


def _send(org, mid, rows, body):
    return run_pipeline(org, add_message(org, body, mid=mid, thread=mid), FakeLLM(extraction={"loads": [{"fields": r} for r in rows]}))


def test_resent_list_with_other_trailer_wording_is_a_duplicate(org, mock_ts):
    _customer(org)
    d = future(2)
    body = LIST.format(d=d)
    (a,) = _send(org, "m1", [_row(body, "FLAT BED", date=d)], body)
    (b,) = _send(org, "m2", [_row(body, "Flatbed", date=d)], body)
    (c,) = _send(org, "m3", [_row(body, "FLAT BED TRUCKS", date=d)], body)
    assert status_of(a) == S.POSTED_SUCCESSFULLY, issues_of(a)
    assert status_of(b) == status_of(c) == S.DUPLICATE_DETECTED and mock_ts.create_calls == 1


def test_a_date_our_rules_filled_in_does_not_make_a_resent_load_new(org, mock_ts):
    _customer(org, same_day=True)
    body = LIST.format(d="")
    (a,) = _send(org, "m1", [_row(body)], body)
    assert status_of(a) == S.POSTED_SUCCESSFULLY
    with session_scope() as db:  # the list came again after the cutoff: our rule now says "tomorrow"
        l = db.get(Load, a)
        moved = (business_today() + timedelta(days=1)).isoformat()
        apply_flat(db, l, {"pickup_date": moved})
        set_field_source(db, l, "pickup_date", value=moved, source="customer_profile", confidence=1.0, evidence="rule")
        l.fingerprint = compute_fingerprint(to_flat(l))
    (b,) = _send(org, "m2", [_row(body)], body)
    assert status_of(b) == S.DUPLICATE_DETECTED and mock_ts.create_calls == 1


def test_two_trucks_on_the_lane_in_the_new_list_but_one_before_posts_the_second(org, mock_ts):
    _customer(org)
    d = future(2)
    body = LIST.format(d=d)
    _send(org, "m1", [_row(body, date=d)], body)
    b, c = _send(org, "m2", [_row(body, date=d), _row(body, date=d)], body)
    assert sorted([status_of(b), status_of(c)]) == sorted([S.DUPLICATE_DETECTED, S.POSTED_SUCCESSFULLY])


def test_new_rate_on_a_resent_load_updates_the_live_posting(org, mock_ts):
    _customer(org)
    d = future(2)
    body = LIST.format(d=d) + " $1700"
    (a,) = _send(org, "m1", [_row(body, date=d)], body)
    (b,) = _send(org, "m2", [_row(body, rate="1700", date=d)], body)
    assert status_of(b) == S.DUPLICATE_DETECTED and mock_ts.create_calls == 1
    with session_scope() as db:
        job = db.scalar(select(BackgroundJob).where(BackgroundJob.job_type == "update_rate"))
        p = job.payload
    assert p["load_id"] == str(a) and p["rate"] == 1700.0
    assert orch.apply_rate_change(org["org_id"], a, p["rate"], p["from_load"]) == "UPDATED"
    with session_scope() as db:
        assert float(to_flat(db.get(Load, a))["rate"]) == 1700.0
    assert len(mock_ts.updates) == 1


def test_same_lane_with_another_stated_date_asks_a_person(org, mock_ts):
    _customer(org)
    body = LIST.format(d=f"{future(2)} {future(3)}")
    _send(org, "m1", [_row(body, date=future(2))], body)
    (b,) = _send(org, "m2", [_row(body, date=future(3))], body)
    assert status_of(b) == S.NEEDS_HUMAN_REVIEW
    assert any(i["code"] == "possible_duplicate" and "pickup date" in i["message"] for i in issues_of(b))


def test_a_spelling_truckstop_rejected_once_is_fixed_before_the_duplicate_check(org, mock_ts):
    _customer(org)
    d = future(2)
    body = LIST.format(d=d)

    def row():
        f = _row(body, date=d)
        f["delivery_city"], f["delivery_state"] = [cand("Hosuton", "Hosuton, TX")], [cand("TX", "Hosuton, TX")]
        return f
    mock_ts.script = deque(["invalid_location", "ok"])
    (a,) = run_pipeline(org, add_message(org, body, mid="m1", thread="m1"),
                        FakeLLM(extraction={"loads": [{"fields": row()}]}, city_fix="Houston"))
    assert status_of(a) == S.POSTED_SUCCESSFULLY and mock_ts.create_calls == 2, issues_of(a)
    (b,) = _send(org, "m2", [row()], body)
    assert status_of(b) == S.DUPLICATE_DETECTED and mock_ts.create_calls == 2
    with session_scope() as db:
        assert to_flat(db.get(Load, b))["delivery_city"] == "Houston"


def test_rate_type_wording_does_not_hold_a_load():
    assert norm_rate_type("Bid") == norm_rate_type("Truckload based") == norm_rate_type("Line Haul") == "flat"
    assert norm_rate_type("per mile") == "per_mile"


def test_a_conflict_in_a_note_field_is_shown_but_does_not_hold_the_load(org, mock_ts):
    body = body_for_complete() + " Contact Ulis. Contact Kim."
    f = fields_with(body)
    f["pickup_contact_name"] = [cand("Ulis", "Contact Ulis"), cand("Kim", "Contact Kim")]
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY


def test_search_understands_the_number_carriers_read_on_truckstop():
    assert internal_id_from_search("B4B4-LD-000984") == "LD-000984"
    assert internal_id_from_search("ld984") == "LD-000984"
    assert internal_id_from_search(" LD-984 ") == "LD-000984"
    assert internal_id_from_search("Houston") is None


def test_a_list_resent_the_next_day_is_not_held_by_yesterdays_unposted_copy(org, mock_ts):
    from datetime import datetime, timezone
    from app.services.rules import save_rules
    _customer(org)
    d = future(2)
    body = LIST.format(d=d)
    (a,) = _send(org, "m1", [_row(body, date=d)], body)
    with session_scope() as db:  # yesterday's copy never got posted: it is still waiting in review
        db.get(Load, a).status = S.NEEDS_HUMAN_REVIEW
        save_rules(db, org["org_id"], {"daily_clear": {"enabled": False}})
    (b,) = _send(org, "m2", [_row(body, date=d)], body)
    assert status_of(b) == S.DUPLICATE_DETECTED  # same day, no clear: still caught as a re-send
    with session_scope() as db:  # the 3:30 clear ran after both: today's re-send is a fresh load
        db.get(Load, b).status = S.NEEDS_HUMAN_REVIEW
        save_rules(db, org["org_id"], {"daily_clear": {"enabled": True},
                                       "daily_clear_last_cutoff": datetime.now(timezone.utc).isoformat()})
    (c,) = _send(org, "m3", [_row(body, date=d)], body)
    assert status_of(c) == S.POSTED_SUCCESSFULLY, issues_of(c)
