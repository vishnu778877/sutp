"""Posting Policy module (app/policy): the rule engine, every action type, Build with AI, Test, customers and the API."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api import deps
from app.api import policy as policy_api
from app.db import session_scope
from app.fields import LoadStatus as S
from app.main import app
from app.models import ActivityLog, CustomerProfile, GmailMessage, Load
from app.policy import customers as cust, engine
from app.policy.customers import match_customer, private_terms
from app.policy.defaults import POLICY_DEFAULTS
from app.policy.public import scrub
from app.policy.settings import clean_rules, save_policy
from app.services import orchestrator as orch
from app.services.llm.providers import LLMError, LLMResult
from app.services.load_repo import field_meta, to_flat
from app.services.truckstop.mapping import merged_mapping
from app.timeutil import business_tz
from .helpers import *  # noqa

client = TestClient(app)
RATE5 = POLICY_DEFAULTS["rules"][0]


class PolicyLLM(FakeLLM):
    """FakeLLM that also answers AI conditions (verdicts: condition fragment -> (is_true, why)) and Build with AI."""

    def __init__(self, *a, verdicts=None, judge_error=None, built=None, **kw):
        super().__init__(*a, **kw)
        self.verdicts, self.judge_error, self.built, self.judge_prompts = verdicts or {}, judge_error, built, []

    def generate_json(self, system, user, schema=None, max_tokens=8000):
        if "You judge conditions about freight loads" in system:
            self.judge_prompts.append(user)
            if self.judge_error:
                raise self.judge_error
            out = []
            for line in user.split("CONDITIONS:\n", 1)[1].split("\n\n", 1)[0].splitlines():
                rid, text = line[len("- id="):].split(": ", 1)
                is_true, why = next((v for k, v in self.verdicts.items() if k in text), (False, "no"))
                out.append({"rule_id": rid, "is_true": is_true, "explanation": why, "evidence": ""})
            return LLMResult({"verdicts": out}, {}, "")
        if "structured rules for a freight brokerage" in system:
            return LLMResult(self.built, {}, "")
        return super().generate_json(system, user, schema, max_tokens)


def rule(name, actions, conditions=(), customers=(), ai=None, stop=False, enabled=True):
    return {"id": name.lower().replace(" ", "-")[:30], "name": name, "enabled": enabled, "customer_ids": [str(c) for c in customers],
            "conditions": list(conditions), "ai_condition": ai, "actions": list(actions), "stop": stop}


def C(field, op, value=None):
    return {"field": field, "op": op, "value": value}


def enable(org, rules=None):
    with session_scope() as db:
        save_policy(db, org["org_id"], {"enabled": True, "rules": clean_rules(rules if rules is not None else [RATE5])})


def add_customer(org, **kw):
    with session_scope() as db:
        c = CustomerProfile(org_id=org["org_id"], name=kw.pop("name", "Cust Steel"), **kw)
        db.add(c)
        db.flush()
        return c.id


def sent(mock_ts):
    return next(iter(mock_ts.loads.values()))


def fields_with(body, **extra):
    f = complete_fields(body)
    for k, v in extra.items():
        if v is None:
            f.pop(k, None)
        else:
            f[k] = [cand(v, v)]
    return f


def post_one(org, llm=None, body=None, fields=None, mid="m1", **kw):
    body = body or body_for_complete()
    llm = llm or FakeLLM(extraction={"loads": [{"fields": fields or complete_fields(body)}]})
    if fields is not None and isinstance(llm, FakeLLM):
        llm.extraction = {"loads": [{"fields": fields}]}
    (lid,) = run_pipeline(org, add_message(org, body, mid=mid, thread=mid), llm, **kw)
    return lid


def issues_of(lid):
    with session_scope() as db:
        return orch.latest_validation(db, db.get(Load, lid)).issues


# ------------------------------------------------------------------ off switch
def test_policy_off_posts_exactly_as_before(org, mock_ts):
    post_one(org)
    p = sent(mock_ts)
    assert p["rateAttributes"]["postedAllInRate"]["amount"] == 2500.0 and p["loadReferenceNumbers"] == ["REF123"]


# ------------------------------------------------------------------ engine units
def test_rate_actions_accumulate_in_order_and_round():
    m = [rule("a", [{"type": "rate", "op": "minus_pct", "value": 5}]),
         rule("b", [{"type": "rate", "op": "plus_amount", "value": 75}]),
         rule("c", [{"type": "rate_round", "mode": "down", "to": 10}])]
    assert engine.carrier_rate(2150, m)[0] == 2110.0  # 2042.50 + 75 = 2117.50 -> 2110
    assert engine.carrier_rate(2150, m[:2])[0] == 2117.5
    assert engine.carrier_rate(1000, [rule("min", [{"type": "rate", "op": "minus_pct", "value": 50},
                                                   {"type": "rate", "op": "min", "value": 800}])])[0] == 800
    assert engine.carrier_rate(1000, [rule("max", [{"type": "rate", "op": "max", "value": 900}])])[0] == 900
    assert engine.carrier_rate(1000, [rule("set", [{"type": "rate", "op": "set", "value": 1234.5},
                                                   {"type": "rate_round", "mode": "up", "to": 5}])])[0] == 1235
    assert engine.carrier_rate(None, m) == (None, [])


def test_conditions_cover_every_operator():
    mp = merged_mapping(None)
    when = datetime(2026, 12, 14, 13, 5, tzinfo=business_tz())  # a Monday
    ctx = engine.context({"equipment_type": "flat bed", "pickup_state": "TX", "weight": 45000.0, "commodity": "Steel coils",
                          "pickup_date": None}, subject="Hazmat load", body="", sender="a@b.test", received_at=when)
    ok = lambda f, op, v=None: engine.condition_matches(C(f, op, v), ctx, mp)
    assert ok("equipment_type", "equals", "Flatbed") and not ok("equipment_type", "equals", "Van")
    assert ok("pickup_state", "in", "OK, TX") and ok("pickup_state", "not_in", "CA,NV")
    assert ok("weight", "gt", "44999") and ok("weight", "gte", 45000) and not ok("weight", "gt", 45000) and ok("weight", "lt", "45,001")
    assert ok("commodity", "contains", "steel") and ok("commodity", "not_contains", "paper")
    assert ok("pickup_date", "is_empty") and ok("commodity", "is_not_empty")
    assert ok("email_text", "contains", "hazmat") and ok("email_received_time", "lte", "14:00") and not ok("email_received_time", "lt", "13:00")
    assert ok("email_received_day", "equals", "weekday") and ok("email_received_day", "equals", "Monday") and not ok("email_received_day", "equals", "weekend")
    assert not ok("delivery_state", "equals", "GA") and ok("delivery_state", "not_equals", "GA")  # missing value


def test_stop_ends_the_list_and_scope_limits_rules():
    a = rule("first", [{"type": "rate", "op": "minus_pct", "value": 3}], customers=["c1"], stop=True)
    b = rule("second", [{"type": "rate", "op": "minus_pct", "value": 5}])
    assert [r["name"] for r in engine.matched_rules([a, b], {"customer_id": "c1"})] == ["first"]
    assert [r["name"] for r in engine.matched_rules([a, b], {"customer_id": "c2"})] == ["second"]
    assert engine.matched_rules([{**b, "enabled": False}], {}) == []


def test_rule_validation_gives_clear_errors():
    with pytest.raises(ValueError, match="AI condition can only"):
        clean_rules([rule("x", [{"type": "rate", "op": "minus_pct", "value": 5}], ai="mentions hazmat")])
    with pytest.raises(ValueError, match="needs a number"):
        clean_rules([rule("x", [{"type": "review"}], conditions=[C("weight", "gt", "heavy")])])
    with pytest.raises(ValueError, match="0-99"):
        clean_rules([rule("x", [{"type": "rate", "op": "minus_pct", "value": 120}])])
    with pytest.raises(ValueError, match="same_day"):
        clean_rules([rule("x", [{"type": "fill", "field": "pickup_date", "value": "tomorrow"}])])
    with pytest.raises(ValueError, match="unknown condition field"):
        clean_rules([rule("x", [{"type": "review"}], conditions=[C("colour", "equals", "red")])])
    r = clean_rules([rule("x", [{"type": "block"}])])[0]
    assert r["actions"][0]["text"] == "Block posting"


# ------------------------------------------------------------------ carrier rate end to end
def test_default_rule_posts_customer_rate_minus_5_and_keeps_customer_rate(org, mock_ts):
    enable(org)
    lid = post_one(org)
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    assert sent(mock_ts)["rateAttributes"]["postedAllInRate"]["amount"] == 2375.0
    with session_scope() as db:
        assert to_flat(db.get(Load, lid))["rate"] == 2500.0


def test_updates_and_reposts_never_apply_adjustments_twice(org, mock_ts):
    enable(org)
    lid = post_one(org)
    orch.update_posted(org["org_id"], lid, {"weight": "41000"}, "ops@acme.test")
    orch.update_posted(org["org_id"], lid, {"weight": "42000"}, "ops@acme.test")
    assert [u[1]["rateAttributes"]["postedAllInRate"]["amount"] for u in mock_ts.updates] == [2375.0, 2375.0]
    orch.update_posted(org["org_id"], lid, {"rate": "3000"}, "ops@acme.test")
    assert mock_ts.updates[-1][1]["rateAttributes"]["postedAllInRate"]["amount"] == 2850.0


def test_customer_specific_rate_with_stop_replaces_the_general_rule(org, mock_ts):
    aes = add_customer(org, name="Northwind Steel", email_domains=["cust.test"])
    enable(org, [rule("NWS 3 percent", [{"type": "rate", "op": "minus_pct", "value": 3},
                                        {"type": "rate", "op": "min", "value": 800}], customers=[aes], stop=True),
                 RATE5, rule("Van extra", [{"type": "rate", "op": "plus_amount", "value": 75}],
                             conditions=[C("equipment_type", "equals", "Van")])])
    post_one(org)
    assert sent(mock_ts)["rateAttributes"]["postedAllInRate"]["amount"] == 2425.0  # 2500 - 3%, later rules skipped


def test_rules_add_up_in_order_for_other_customers(org, mock_ts):
    enable(org, [RATE5, rule("Van extra", [{"type": "rate", "op": "plus_amount", "value": 75}],
                             conditions=[C("equipment_type", "equals", "Dry Van")])])
    post_one(org)
    assert sent(mock_ts)["rateAttributes"]["postedAllInRate"]["amount"] == 2450.0  # 2375 + 75


# ------------------------------------------------------------------ public posting
def test_baseline_withholds_private_data_and_delivery_date(org, mock_ts):
    enable(org)
    body = (body_for_complete() + " Call John Smith 214-555-0101. Shipper: Cust Steel Inc. 2400 Irving Blvd. PO 7781. "
            f"Deliver {future(8)}.")
    f = fields_with(body, pickup_contact_name="John Smith", pickup_contact_phone="214-555-0101",
                    pickup_company="Cust Steel Inc.", pickup_address="2400 Irving Blvd", pickup_reference="PO 7781",
                    special_instructions="Call John Smith 214-555-0101", rate_notes="Rate $2500")
    f["delivery_date"] = [cand(future(8), future(8))]
    lid = post_one(org, body=body, fields=f)
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    p = sent(mock_ts)
    for secret in ("John Smith", "214-555-0101", "Cust Steel", "Irving", "7781", "REF123", "2500"):
        assert secret not in str(p), secret
    pick, deliv = p["loadStops"]
    assert pick["earlyDateTime"] and "earlyDateTime" not in deliv
    with session_scope() as db:
        assert to_flat(db.get(Load, lid))["delivery_date"] == future(8)


def test_show_rule_and_carrier_note(org, mock_ts):
    enable(org, [rule("Show delivery and notes", [{"type": "public", "item": "delivery_date", "show": True},
                                                  {"type": "public", "item": "email_notes", "show": True},
                                                  {"type": "note", "text": "Tarps required, call 555-123-4567"}])])
    body = body_for_complete() + f" Deliver {future(8)}. Dock 4, call 214-555-0101."
    f = fields_with(body, special_instructions="Dock 4, call 214-555-0101")
    f["delivery_date"] = [cand(future(8), future(8))]
    post_one(org, body=body, fields=f)
    p = sent(mock_ts)
    assert p["loadStops"][1]["earlyDateTime"].startswith(future(8))
    assert "Dock 4" in p["note"] and "Tarps required" in p["note"] and "555" not in p["note"]


def test_scrub_removes_contacts_money_links_and_names():
    t, removed = scrub("Call Mike at (214) 555-0101 or mike@cust.com, see www.cust.com. Rate is $2,150 all-in. "
                       "Tarps required. Cust Steel dock 4.", ["Cust Steel", "Mike"])
    assert "Tarps required" in t and "dock 4" in t
    for bad in ("555", "@", "www", "2,150", "Cust Steel", "Mike"):
        assert bad not in t
    assert {"phone number", "e-mail address", "link", "customer name"} <= set(removed)


# ------------------------------------------------------------------ customers + fill
def test_customer_recognised_by_email_then_domain_then_single_name(org):
    a = add_customer(org, name="Northwind Steel", sender_emails=["orders@nws.test"], aliases=["NWS"])
    b = add_customer(org, name="Pinecrest Lumber Co", email_domains=["pinecrest.test"])
    with session_scope() as db:
        oid = org["org_id"]
        assert match_customer(db, oid, sender="Orders <ORDERS@nws.test>")[0].id == a
        assert match_customer(db, oid, sender="x@ops.pinecrest.test")[0].id == b
        assert match_customer(db, oid, sender="chris@ourco.test", subject="FW: NWS load")[0].id == a
        assert match_customer(db, oid, sender="chris@ourco.test", body="NWS and Pinecrest Lumber Co")[0] is None
        assert match_customer(db, oid, sender="chris@ourco.test", body="aesthetic")[0] is None


def test_private_terms_cover_profile_sender_and_companies(org):
    add_customer(org, name="BIRCH Logistics", aliases=["BIRCH"])
    with session_scope() as db:
        terms = private_terms(db.scalar(select(CustomerProfile)), "Jane Doe <jane@rexlogistics.test>", {"pickup_company": "BIRCH Yard 2"})
    assert {"BIRCH Logistics", "BIRCH", "Jane Doe", "rexlogistics", "BIRCH Yard 2"} <= set(terms)
    assert private_terms(None, "a@gmail.com", {}) == []


def test_profile_equipment_fills_gap_and_email_wins_with_warning(org, mock_ts):
    enable(org)
    add_customer(org, email_domains=["cust.test"], default_equipment_type="Flatbed")
    body = body_for_complete().replace("Dry Van, ", "")
    lid = post_one(org, body=body, fields=fields_with(body, equipment_type=None))
    assert sent(mock_ts)["equipmentAttributes"]["equipmentTypeId"] == 12
    with session_scope() as db:
        assert field_meta(db, db.get(Load, lid))["equipment_type"]["source"] == "customer_profile"
    lid2 = post_one(org, body=body_for_complete().replace("REF123", "REF124"),
                    fields=fields_with(body_for_complete(), customer_load_reference="REF124"), mid="m2")
    assert any(i["code"] == "profile_mismatch" for i in issues_of(lid2))


def test_fill_never_replaces_a_value_the_ai_could_not_read(org, mock_ts):
    enable(org, [rule("Default flatbed", [{"type": "fill", "field": "equipment_type", "value": "Flatbed"}])])
    body = body_for_complete().replace("Dry Van", "Moon buggy")
    lid = post_one(org, body=body, fields=fields_with(body, equipment_type="Moon buggy"))
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW and mock_ts.create_calls == 0


def _weekday_at(hour, minute=0, days_ahead=7):
    d = datetime.now(business_tz()).date() + timedelta(days=days_ahead)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=business_tz())


SAME_DAY = POLICY_DEFAULTS["rules"][1]


def _no_date_load(org, received_at, mid="m1"):
    body = body_for_complete()
    mid = add_message(org, body, mid=mid, thread=mid)
    with session_scope() as db:
        db.get(GmailMessage, mid).received_at = received_at
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": fields_with(body, pickup_date=None)}]}), post=False)
    return lid


def test_same_day_rule_for_chosen_customers_before_cutoff(org, mock_ts):
    pinecrest = add_customer(org, name="Pinecrest", email_domains=["cust.test"])
    enable(org, [{**SAME_DAY, "enabled": True, "customer_ids": [str(pinecrest)]}])
    when = _weekday_at(9, 30)
    lid = _no_date_load(org, when)
    with session_scope() as db:
        l = db.get(Load, lid)
        assert to_flat(l)["pickup_date"] == when.date().isoformat()
        assert field_meta(db, l)["pickup_date"]["source"] == "policy_rule"
    assert status_of(lid) == S.READY_TO_POST


def test_same_day_rule_not_after_cutoff_nor_for_other_customers(org, mock_ts):
    other = add_customer(org, name="Other", email_domains=["other.test"])
    add_customer(org, name="Cust", email_domains=["cust.test"])
    enable(org, [{**SAME_DAY, "enabled": True, "customer_ids": [str(other)]}])
    assert status_of(_no_date_load(org, _weekday_at(9))) == S.NEEDS_HUMAN_REVIEW  # sender is not 'Other'
    enable(org, [{**SAME_DAY, "enabled": True}])
    assert status_of(_no_date_load(org, _weekday_at(16), mid="m2")) == S.NEEDS_HUMAN_REVIEW  # after 14:00


def _future(weekday, hour, minute=0):
    d = datetime.now(business_tz()).date() + timedelta(days=7)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=business_tz())


def test_customer_same_day_pickup_before_noon_eastern(org, mock_ts):
    enable(org)
    add_customer(org, name="Pinecrest", email_domains=["cust.test"], same_day_pickup=True)
    when = _future(1, 11, 59)  # Tuesday 11:59 ET
    lid = _no_date_load(org, when.astimezone(timezone.utc))  # stored in UTC, judged in Eastern time
    with session_scope() as db:
        l = db.get(Load, lid)
        assert to_flat(l)["pickup_date"] == when.date().isoformat()
        meta = field_meta(db, l)["pickup_date"]
        assert meta["source"] == "customer_profile" and "same-day" in meta["evidence"]
    assert status_of(lid) == S.READY_TO_POST


def test_customer_pickup_after_cutoff_or_weekend_is_next_business_day():
    assert cust.pickup_date_for(_future(1, 12, 0), None)[0] == (_future(1, 12).date() + timedelta(days=1)).isoformat()
    fri = _future(4, 15)
    assert cust.pickup_date_for(fri, "12:00")[0] == (fri.date() + timedelta(days=3)).isoformat()  # Friday PM -> Monday
    sat = _future(5, 9)
    assert cust.pickup_date_for(sat, "12:00")[0] == (sat.date() + timedelta(days=2)).isoformat()  # weekend -> Monday
    assert cust.pickup_date_for(_future(2, 13, 30), "14:00")[0] == _future(2, 13).date().isoformat()  # own cutoff
    assert cust.pickup_date_for(None, "12:00") == (None, "")


def test_customer_same_day_off_leaves_date_for_a_person(org, mock_ts):
    enable(org)
    add_customer(org, name="Birch", email_domains=["cust.test"])
    assert status_of(_no_date_load(org, _future(1, 9))) == S.NEEDS_HUMAN_REVIEW


def test_customer_default_weight_fills_only_when_email_has_none(org, mock_ts):
    enable(org)
    add_customer(org, email_domains=["cust.test"], default_weight_lbs=48000)
    body = body_for_complete()
    lid = post_one(org, body=body, fields=fields_with(body, weight=None))
    with session_scope() as db:
        l = db.get(Load, lid)
        assert to_flat(l)["weight"] == 48000 and field_meta(db, l)["weight"]["source"] == "customer_profile"
    lid2 = post_one(org, mid="m2", body=body.replace("REF123", "REF125"),
                    fields=fields_with(body, customer_load_reference="REF125"))
    with session_scope() as db:
        assert to_flat(db.get(Load, lid2))["weight"] != 48000


def test_customer_api_validates_cutoff_and_weight():
    h, _ = _register()
    bad = client.post("/api/customers", headers=h, json={"name": "X", "pickup_cutoff": "25:00"})
    assert bad.status_code == 422 and "cutoff" in bad.text
    assert client.post("/api/customers", headers=h, json={"name": "X", "default_weight_lbs": 0}).status_code == 422
    ok = client.post("/api/customers", headers=h, json={"name": "X", "same_day_pickup": True, "pickup_cutoff": "9:30",
                                                         "default_weight_lbs": 45000}).json()
    assert ok["same_day_pickup"] is True and ok["pickup_cutoff"] == "09:30" and ok["default_weight_lbs"] == 45000
    upd = client.put(f"/api/customers/{ok['id']}", headers=h, json={"name": "X", "pickup_cutoff": ""}).json()
    assert upd["pickup_cutoff"] is None and upd["same_day_pickup"] is True


FWD = ("---------- Forwarded message ---------\nFrom: Jane Shipper <jane@pinecrest.test>\nDate: Mon, Dec 14, 2026\n"
       "Subject: LOADS\nTo: Anna <anna@pinecrest.test>\n\nARC - contact dock@receiver.test\n")


def test_forwarded_email_is_recognised_by_its_original_sender(org):
    with session_scope() as db:
        assert cust.forwarded_senders("> From: *Bob* <bob@x.test>\n" + FWD) == ["bob@x.test", "jane@pinecrest.test"]
    t = add_customer(org, name="Pinecrest Lumber", email_domains=["pinecrest.test"])
    r = add_customer(org, name="Receiver Co", email_domains=["receiver.test"])
    with session_scope() as db:
        p, how = match_customer(db, org["org_id"], sender="Ben <ben@ourco.test>", subject="Fwd: PINECREST LOADS", body=FWD)
        assert p.id == t and how == "forwarded from domain pinecrest.test"  # not the receiver's address in the list
        p, _ = match_customer(db, org["org_id"], sender="x@receiver.test", subject="", body=FWD)
        assert p.id == r  # the real sender still wins


def test_hours_without_am_pm_end_in_the_afternoon():
    from app.services.normalization import afternoon_end
    assert afternoon_end("08:00", "04:00", "4") == "16:00"          # "8-4 MONDAY TO FRIDAY"
    assert afternoon_end("06:30", "04:30", "4:30") == "16:30"
    assert afternoon_end("08:00", "04:00", "4 AM") is None          # explicit AM: a person decides
    assert afternoon_end("08:00", "16:00", "4 PM") is None          # already fine
    assert afternoon_end("13:00", "00:30", "12:30") is None         # not a plausible afternoon end
    assert afternoon_end(None, "04:00", "4") is None


def test_next_business_day_token():
    fri = datetime(2026, 12, 18, 10, tzinfo=business_tz())
    assert engine.date_value("next_business_day", engine.context({}, received_at=fri)) == "2026-12-21"


# ------------------------------------------------------------------ review / warning / block
def test_review_rule_stops_auto_posting_until_a_person_approves(org, mock_ts):
    enable(org, [rule("Heavy to review", [{"type": "review", "text": "Over 35,000 lbs"}], conditions=[C("weight", "gt", 35000)])])
    lid = post_one(org)
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW and mock_ts.create_calls == 0
    assert any(i["code"] == "policy_review" and "Over 35,000" in i["message"] for i in issues_of(lid))
    assert orch.revalidate_and_post(org["org_id"], lid, actor="ops@acme.test") == S.POSTED_SUCCESSFULLY


def test_block_rule_holds_even_after_a_person_approves(org, mock_ts):
    enable(org, [rule("No GA", [{"type": "block", "text": "We do not serve GA"}], conditions=[C("delivery_state", "equals", "GA")])])
    lid = post_one(org)
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW
    assert orch.revalidate_and_post(org["org_id"], lid, actor="ops@acme.test") != S.POSTED_SUCCESSFULLY
    assert mock_ts.create_calls == 0


def test_warning_rule_still_posts(org, mock_ts):
    enable(org, [rule("Note heavy", [{"type": "warning", "text": "heavy"}], conditions=[C("weight", "gt", 1)])])
    assert status_of(post_one(org)) == S.POSTED_SUCCESSFULLY


# ------------------------------------------------------------------ AI conditions
HAZMAT = rule("Hazmat check", [{"type": "review", "text": "Hazmat"}], ai="the email mentions hazardous goods")


def test_ai_condition_true_sends_to_review(org, mock_ts):
    enable(org, [HAZMAT])
    yes = PolicyLLM(extraction={"loads": [{"fields": complete_fields(body_for_complete())}]}, verdicts={"hazardous": (True, "says hazmat")})
    lid = post_one(org, llm=yes)
    assert status_of(lid) == S.NEEDS_HUMAN_REVIEW and "says hazmat" in str(issues_of(lid))
    assert "40000" in yes.judge_prompts[0]  # the AI saw the load data


def test_ai_condition_false_posts(org, mock_ts):
    enable(org, [HAZMAT])
    no = PolicyLLM(extraction={"loads": [{"fields": complete_fields(body_for_complete())}]}, verdicts={"hazardous": (False, "nothing")})
    assert status_of(post_one(org, llm=no)) == S.POSTED_SUCCESSFULLY


def test_ai_failure_sends_load_to_a_person(org, mock_ts):
    enable(org, [rule("Anything", [{"type": "review"}], ai="anything odd")])
    llm = PolicyLLM(extraction={"loads": [{"fields": complete_fields(body_for_complete())}]}, judge_error=LLMError("refused"))
    assert status_of(post_one(org, llm=llm)) == S.NEEDS_HUMAN_REVIEW and mock_ts.create_calls == 0


def test_ai_not_asked_when_customer_does_not_match(org, mock_ts):
    other = add_customer(org, name="Other Co", email_domains=["other.test"])
    enable(org, [rule("Other tarps", [{"type": "review"}], customers=[other], ai="no tarps mentioned")])
    llm = PolicyLLM(extraction={"loads": [{"fields": complete_fields(body_for_complete())}]}, verdicts={"tarps": (True, "x")})
    assert status_of(post_one(org, llm=llm)) == S.POSTED_SUCCESSFULLY and llm.judge_prompts == []


# ------------------------------------------------------------------ API
@pytest.fixture(autouse=True)
def _reset_limits():
    deps._hits.clear()


def _register():
    r = client.post("/api/auth/register", json={"email": "a@acme.example.com", "password": "correct-horse-battery",
                                                "full_name": "A", "organization_name": "Acme"})
    d = r.json()
    return {"Authorization": f"Bearer {d['access_token']}"}, d


def _viewer(h):
    client.post("/api/users", headers=h, json={"email": "v@acme.example.com", "password": "correct-horse-battery", "role": "viewer"})
    return {"Authorization": "Bearer " + client.post("/api/auth/login", json={"email": "v@acme.example.com", "password": "correct-horse-battery"}).json()["access_token"]}


def test_rules_api_validates_audits_and_survives_the_rules_page():
    h, _ = _register()
    pol = client.get("/api/policy", headers=h).json()
    assert pol["enabled"] is False and pol["rules"][0]["summary"].startswith("For all customers")
    bad = client.put("/api/policy/rules", headers=h, json=[rule("x", [{"type": "rate", "op": "minus_pct", "value": 500}])])
    assert bad.status_code == 422 and "Rule 1 (x)" in bad.json()["detail"]
    r = client.put("/api/policy/rules", headers=h, json=pol["rules"] + [rule("Reefer extra", [{"type": "rate", "op": "plus_amount", "value": 75}],
                                                                           conditions=[C("equipment_type", "equals", "Reefer")])])
    assert r.status_code == 200 and "plus $75" in r.json()["rules"][2]["summary"]
    acts = client.get("/api/activity", headers=h).json()
    items = acts["items"] if isinstance(acts, dict) else acts
    assert any("added 'Reefer extra'" in (a.get("message") or "") for a in items)
    assert client.put("/api/policy/enabled", headers=_viewer(h), json={"enabled": True}).status_code == 403
    assert client.put("/api/policy/enabled", headers=h, json={"enabled": True}).json()["enabled"] is True
    stale = client.get("/api/rules", headers=h).json()
    stale["policy"] = {"enabled": False, "rules": []}
    assert client.put("/api/rules", headers=h, json=stale).status_code == 200
    after = client.get("/api/policy", headers=h).json()
    assert after["enabled"] is True and len(after["rules"]) == 3


def test_build_with_ai_returns_a_checked_rule_and_saves_nothing(monkeypatch):
    h, d = _register()
    c = client.post("/api/customers", headers=h, json={"name": "Northwind Steel"}).json()
    built = {"rule": {"name": "NWS 3% with floor", "customer_ids": [c["id"]], "conditions": [], "stop": True,
                      "actions": [{"type": "rate", "op": "minus_pct", "value": 3}, {"type": "rate", "op": "min", "value": 800}]},
             "explanation": "NWS loads: carriers see 3% less, never below $800.", "ambiguities": []}
    monkeypatch.setattr(policy_api, "active_llm", lambda db, org_id: (PolicyLLM(built=built), None))
    r = client.post("/api/policy/rules/build", headers=h, json={"instruction": "northwind 3% instead of 5, min 800"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["rule"]["customer_ids"] == [c["id"]] and "For Northwind Steel" in out["summary"] and "stop" in out["summary"]
    assert len(client.get("/api/policy", headers=h).json()["rules"]) == 2  # nothing saved
    built["rule"]["customer_ids"] = ["not-a-customer"]
    out = client.post("/api/policy/rules/build", headers=h, json={"instruction": "x y z"}).json()
    assert out["rule"]["customer_ids"] == [] and out["ambiguities"]


def test_test_endpoint_shows_before_and_after_on_real_loads(org, mock_ts):
    h, d = _register()
    oid = d["organization"]["id"] if "organization" in d else None
    with session_scope() as db:
        from app.models import Organization, ConnectedEmailAccount
        o = db.scalar(select(Organization).where(Organization.name == "Acme"))
        a = ConnectedEmailAccount(org_id=o.id, email="ops@acme.example.com", refresh_token_enc="x")
        db.add(a)
        db.flush()
        ids = {"org_id": o.id, "account_id": a.id}
    from app.services.truckstop import service as ts_service
    ts_service.set_client_factory(lambda org_id: mock_ts)
    post_one(ids)
    cand_rule = rule("Van extra", [{"type": "rate", "op": "plus_amount", "value": 75}], conditions=[C("equipment_type", "equals", "Van")])
    r = client.post("/api/policy/rules/test", headers=h, json={"rule": cand_rule})
    assert r.status_code == 200, r.text
    row = r.json()["results"][0]
    assert row["matches"] and row["rate_before"] == 2375.0 and row["rate_after"] == 2450.0
    assert client.get("/api/policy", headers=h).json()["rules"][0]["id"] == "default-rate"  # nothing saved


def test_customer_crud_is_audited_and_used_customers_cannot_be_deleted():
    h, _ = _register()
    r = client.post("/api/customers", headers=h, json={"name": "Pinecrest", "email_domains": ["@Pinecrest.test "]})
    c = r.json()
    assert c["email_domains"] == ["pinecrest.test"] and c["updated_by"] == "a@acme.example.com"
    assert client.post("/api/customers", headers=h, json={"name": "Pinecrest"}).status_code == 409
    assert client.put(f"/api/customers/{c['id']}", headers=_viewer(h), json={"name": "X"}).status_code == 403
    pol = client.get("/api/policy", headers=h).json()["rules"]
    pol[1]["customer_ids"] = [c["id"]]
    assert client.put("/api/policy/rules", headers=h, json=pol).status_code == 200
    assert client.get("/api/customers", headers=h).json()[0]["rules"] == [pol[1]["name"]]
    assert client.delete(f"/api/customers/{c['id']}", headers=h).status_code == 409
    pol[1]["customer_ids"] = []
    client.put("/api/policy/rules", headers=h, json=pol)
    assert client.delete(f"/api/customers/{c['id']}", headers=h).json() == {"ok": True}


def test_load_policy_view(org, mock_ts):
    enable(org)
    lid = post_one(org)
    from app.policy.preview import load_view
    from app.policy.settings import get_policy
    with session_scope() as db:
        v = load_view(db, db.get(Load, lid), get_policy(db, org["org_id"]))
    assert v["customer_rate"] == 2500.0 and v["carrier_rate"] == 2375.0
    assert [m["name"] for m in v["matched"]] == [RATE5["name"]]
    assert "loadReferenceNumbers" in v["internal_payload"] and "loadReferenceNumbers" not in v["public_payload"]
