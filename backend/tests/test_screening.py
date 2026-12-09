"""Carrier replies to our own postings and our own staff's emails never become loads; the same email in two mailboxes that
share one Truckstop account is posted only once."""
import pytest
from sqlalchemy import func, select
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import ConnectedEmailAccount, GmailMessage, Load, Organization, TruckstopIntegration
from app.security import encrypt
from app.services import screening
from app.services.rules import save_rules
from .helpers import *  # noqa

PROFILE = {"name": "Acme Freight LLC", "mc_number": "123456", "email_domains": ["acmefreight.com"]}

# wording of real carrier replies received on 2026-12-07 (identifying numbers changed)
DAT_REPLY = ("Good morning.\nIs this load available?\nMC 1238363\nPick Up: Jacksonville, FL\nDrop Off: Tuscumbia, AL\n"
             "Trip Miles: 569 mi\nFrom load posted on DAT\nKevin - Dispatch\n(689)212-5043")
EMPTY_DRIVER = ("Can you tell me about Jax to Tuscumbia, driver empty in Jax MC1094199\nDispatchoffice 731 240-4600\n\n"
                "On Mon, Dec 7, 2026 at 10:34 AM Ops <ops@acmefreight.com> wrote:\n> Jacksonville FL to Tuscumbia AL, 48000 lbs")


@pytest.mark.parametrize("subject,body", [
    ("Jacksonville, FL to Tuscumbia, AL for 12/07", DAT_REPLY),
    ("Re: Jacksonville to Tuscumbia Al", EMPTY_DRIVER),
    ("Re: Load Inquiry - Jacksonville, FL to Tuscumbia, AL on 12/7", "We only have 6ft tarps, would that work?"),
    ("Jacksonville, FL (-) Tuscumbia, AL", "Hello, is the load still available? What is the rate on this load?"),
    ("Truck available", "My truck is empty in Atlanta tomorrow, can we get this load?"),
])
def test_carrier_replies_are_recognized(subject, body):
    assert screening.carrier_reply_reason(subject, body)


@pytest.mark.parametrize("subject,body", [
    ("Load REF123", "New load REF123: Dallas, TX to Atlanta, GA. Pickup 12/9. Dry Van, 40,000 lbs. Rate $2500."),
    ("Loads to Move", "Please see the loads below that we need covered this week.\nTuscumbia AL -> Houston TX 4 loads"),
    ("Pine Ridge Lumber Current Load List", "Origin Dest Miles Rate\nMcMinnville OR  Boise ID  420  $1800"),
    # a shipper's load email that merely quotes our earlier question is still a load
    ("Re: new lanes", "Here is the new load: Dallas TX to Austin TX tomorrow, 20,000 lbs.\n\n"
                      "On Mon, Dec 7, 2026 Ops <ops@acmefreight.com> wrote:\n> Is this load available next week?"),
])
def test_customer_load_emails_are_not_mistaken_for_carrier_replies(subject, body):
    assert screening.carrier_reply_reason(subject, body) is None


def test_internal_sender_and_posting_requests():
    assert screening.is_internal("Dana Ops <dana@acmefreight.com>", PROFILE)
    assert screening.is_internal("ops@mail.acmefreight.com", PROFILE)
    assert not screening.is_internal("Kevin <dispatch123@gmail.com>", PROFILE)
    assert not screening.is_internal("x@notacmefreight.com", PROFILE)
    assert not screening.is_internal("dana@acmefreight.com", {})  # no profile set: nobody is internal
    assert not screening.internal_wants_posting("Ontario CA to Centennial CO / 10 Pallets / PO#1225", "Delivery appt 9am")
    assert screening.internal_wants_posting("FW: Loads to Move", "")
    assert screening.internal_wants_posting("Ontario CA to Denver CO", "Please post this on Truckstop, rate $1800")


@pytest.mark.parametrize("v,carrier", [("MC 1238363", True), ("MC#1094199", True), ("DOT 3456789", True), ("mc: 089680", True),
                                       ("REF123", False), ("PO#1225", False), ("27427", False), ("MC-ORDER-55", False)])
def test_carrier_numbers_are_not_load_references(v, carrier):
    assert screening.looks_like_carrier_id(v) is carrier


def test_company_context_mentions_who_we_are():
    txt = screening.company_context(PROFILE)
    assert "Acme Freight LLC" in txt and "MC 123456" in txt and "@acmefreight.com" in txt and "CARRIER_RESPONSE" in txt
    assert screening.company_context({}) == ""


def _with_profile(org):
    with session_scope() as db:
        save_rules(db, org["org_id"], {"company_profile": PROFILE})


def _message(mid):
    with session_scope() as db:
        m = db.get(GmailMessage, mid)
        return m.status, m.classification, (m.classification_meta or {}).get("screened")


def _dat_reply_extraction():
    return {"loads": [{"fields": {"pickup_city": [cand("Jacksonville", "Jacksonville, FL")],
                                  "pickup_state": [cand("FL", "Jacksonville, FL")],
                                  "delivery_city": [cand("Tuscumbia", "Tuscumbia, AL")],
                                  "delivery_state": [cand("AL", "Tuscumbia, AL")],
                                  "customer_load_reference": [cand("MC 1238363", "MC 1238363")]}}]}


def test_carrier_reply_classified_as_new_load_creates_nothing(org, mock_ts):
    _with_profile(org)
    mid = add_message(org, DAT_REPLY, subject="Jacksonville, FL to Tuscumbia, AL for 12/07")
    llm = FakeLLM(extraction=_dat_reply_extraction())  # the AI wrongly says NEW_LOAD
    assert run_pipeline(org, mid, llm) == [] and mock_ts.create_calls == 0
    status, cat, screened = _message(mid)
    assert status == "IGNORED" and cat == "CARRIER_RESPONSE" and screened["from"] == "NEW_LOAD"
    assert len(llm.calls) == 1  # classified only: no extraction call is spent on it


def test_the_classifier_is_told_who_we_are(org, mock_ts):
    _with_profile(org)
    seen = []

    class Spy(FakeLLM):
        def generate_json(self, system, user, schema=None, max_tokens=8000):
            seen.append(system)
            return super().generate_json(system, user, schema, max_tokens)

    run_pipeline(org, add_message(org, body_for_complete()), Spy(extraction={"loads": []}))
    assert "MC 123456" in seen[0] and "CARRIER_RESPONSE" in seen[0]


def test_internal_coordination_email_creates_nothing(org, mock_ts):
    _with_profile(org)
    body = body_for_complete()
    mid = add_message(org, body, subject="Dallas TX to Atlanta GA / 10 Pallets / PO#1225")
    with session_scope() as db:
        db.get(GmailMessage, mid).sender = "Dana Ops <dana@acmefreight.com>"
    assert run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]})) == []
    status, cat, screened = _message(mid)
    assert status == "IGNORED" and screened["why"] == "internal email from our own staff"


def test_internal_forward_of_a_customer_load_is_still_posted(org, mock_ts):
    _with_profile(org)
    body = body_for_complete()
    mid = add_message(org, body, subject="FW: Load REF123")
    with session_scope() as db:
        db.get(GmailMessage, mid).sender = "Dana Ops <dana@acmefreight.com>"
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY


def test_a_carrier_mc_number_is_never_stored_as_the_customer_reference(org, mock_ts):
    body = body_for_complete() + " Contact our dispatch, MC 1238363."
    f = dict(complete_fields(body), customer_load_reference=[cand("MC 1238363", "MC 1238363")])
    (lid,) = run_pipeline(org, add_message(org, body), FakeLLM(extraction={"loads": [{"fields": f}]}), post=False)
    with session_scope() as db:
        assert db.get(Load, lid).customer_load_reference in (None, "")


def test_saving_some_rules_keeps_the_others(org):
    from app.services.rules import get_rules
    _with_profile(org)
    with session_scope() as db:
        save_rules(db, org["org_id"], {"label_filters": ["INBOX"], "processing_start_date": "2026-12-07"})
    with session_scope() as db:
        r = get_rules(db, org["org_id"])
        assert r["company_profile"]["mc_number"] == "123456" and r["processing_start_date"] == "2026-12-07"


# ------------------------------------------------------------------ two mailboxes, one Truckstop account
def _second_org(username="poster@ts.example"):
    with session_scope() as db:
        o = Organization(name="Billing mailbox")
        db.add(o)
        db.flush()
        a = ConnectedEmailAccount(org_id=o.id, email="billing@acme.test", refresh_token_enc="x")
        db.add(a)
        db.flush()
        return {"org_id": o.id, "account_id": a.id}


def _integration(org_id, username, env="integration"):
    with session_scope() as db:
        db.add(TruckstopIntegration(org_id=org_id, environment=env, username_enc=encrypt(username),
                                    client_id_enc=encrypt("client-1"), auth_status="OK"))


def test_same_email_in_two_mailboxes_on_one_truckstop_account_is_posted_once(org, mock_ts):
    other = _second_org()
    _integration(org["org_id"], "Poster@TS.example")
    _integration(other["org_id"], "poster@ts.example")
    body = body_for_complete()
    ext = {"loads": [{"fields": complete_fields(body)}]}
    (first,) = run_pipeline(org, add_message(org, body, mid="g1"), FakeLLM(extraction=ext))
    (second,) = run_pipeline(other, add_message(other, body, mid="g1"), FakeLLM(extraction=ext))
    assert status_of(first) == S.POSTED_SUCCESSFULLY
    assert status_of(second) == S.DUPLICATE_DETECTED and mock_ts.create_calls == 1


def test_mailboxes_on_different_truckstop_accounts_are_independent(org, mock_ts):
    other = _second_org()
    _integration(org["org_id"], "poster@ts.example")
    _integration(other["org_id"], "someone-else@ts.example")
    body = body_for_complete()
    ext = {"loads": [{"fields": complete_fields(body)}]}
    run_pipeline(org, add_message(org, body, mid="g1"), FakeLLM(extraction=ext))
    (second,) = run_pipeline(other, add_message(other, body, mid="g1"), FakeLLM(extraction=ext))
    assert status_of(second) == S.POSTED_SUCCESSFULLY and mock_ts.create_calls == 2
