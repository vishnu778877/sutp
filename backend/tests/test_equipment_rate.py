"""Equipment options from load-board shorthand (tarps, FT, VZ...), and per-customer margin / posting without a rate."""
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import CustomerProfile
from app.policy import engine
from app.policy.public import to_public
from app.services.truckstop.mapping import code_options, map_equipment, map_options, merged_mapping, requirement_codes
from .helpers import *  # noqa

M = merged_mapping(None)
TARP, HAZ, PALLET, TEAM, EXP = 1, 2, 3, 5, 11


def test_requirement_wording_and_shorthand_tick_truckstop_options():
    for text, want in [("TARPS, 8 STRAPS", [TARP]), ("4ft tarps", [TARP]), ("w/ tarps", [TARP]), ("lumber tarps req", [TARP]),
                       ("Tarped", [TARP]), ("TRPS", [TARP]), ("haz", [HAZ]), ("HAZMAT", [HAZ]), ("team drivers", [TEAM]),
                       ("expedite", [EXP]), ("pallet xchange", [PALLET]), ("load bars, chains", [])]:
        assert map_options(text, mapping=M) == want, text
    assert map_options("no tarps needed", mapping=M) == []  # negated
    assert map_options("steam cleaned trailer", mapping=M) == []  # whole words only


def test_load_board_codes():
    assert code_options("FT") == (12, [TARP])  # flatbed with tarps
    assert code_options("VZ") == (43, [HAZ])  # van, hazmat
    assert code_options("F2") == (12, [TEAM])
    assert code_options("SDT") == (37, [TARP])  # step deck with tarps
    assert code_options("SD") == (None, [])  # an official code always wins
    assert code_options("53 FT") == (None, [])  # trailer length, not a code
    assert map_equipment("FT", M) == 12
    assert requirement_codes("T") == [TARP] and requirement_codes("T, Z") == [TARP, HAZ]
    assert requirement_codes("Tarps") == []  # words are handled by map_options


def test_posted_payload_gets_the_tarp_option_from_ft_and_plural_tarps(org, mock_ts):
    body = body_for_complete().replace("Dry Van", "FT") + " TARPS, 8 STRAPS."
    f = complete_fields(body)
    f["equipment_type"] = [cand("FT", "FT")]
    f["equipment_requirements"] = [cand("TARPS, 8 STRAPS", "TARPS, 8 STRAPS")]
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": f}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    eq = next(iter(mock_ts.loads.values()))["equipmentAttributes"]
    assert eq["equipmentTypeId"] == 12 and eq["equipmentOptions"] == [TARP]
    assert "STRAPS" in eq["otherEquipmentNeeds"]  # straps / load bars have no Truckstop option: sent as text


RULE = {"id": "r1", "name": "Carrier rate: customer rate minus 5%", "actions": [
    {"type": "rate", "op": "minus_pct", "value": 5.0}, {"type": "rate_round", "mode": "down", "to": 1.0}]}


def test_customer_margin_replaces_the_general_rate_rule_and_keeps_rounding():
    assert engine.carrier_rate(2700, [RULE])[0] == 2565
    rate, steps = engine.carrier_rate(2700, [RULE], margin_pct=12.5, customer="Acme")
    assert rate == 2362 and "Acme margin 12.5%" in steps[0]  # 2700 * 0.875 = 2362.5, rounded down


def test_post_without_rate_drops_the_rate():
    payload = {"rateAttributes": {"postedAllInRate": {"amount": 2700.0, "currencyCode": "USD"}}, "loadStops": []}
    out, changes = to_public(payload, {}, [RULE], terms=[], without_rate=True, customer="Acme")
    assert "rateAttributes" not in out and "without a rate" in changes[0]
    out, _ = to_public(payload, {}, [RULE], terms=[], margin_pct=10)
    assert out["rateAttributes"]["postedAllInRate"]["amount"] == 2430


def _customer(org, **kw):
    with session_scope() as db:
        db.add(CustomerProfile(org_id=org["org_id"], name="Acme Shipping", sender_emails=["shipper@cust.test"], **kw))


def _enable_policy(org):
    from app.policy.settings import save_policy
    with session_scope() as db:
        save_policy(db, org["org_id"], {"enabled": True, "rules": []})


def test_customer_without_rate_posts_with_no_rate_and_keeps_customer_rate(org, mock_ts):
    _customer(org, post_without_rate=True)
    _enable_policy(org)
    body = body_for_complete()
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    assert "rateAttributes" not in next(iter(mock_ts.loads.values()))
    from app.models import Load
    with session_scope() as db:
        assert float(db.get(Load, lid).rate.offered_rate) == 2500  # still in our records


def test_customer_margin_is_used_on_truckstop(org, mock_ts):
    _customer(org, margin_pct=10)
    _enable_policy(org)
    body = body_for_complete()
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    assert next(iter(mock_ts.loads.values()))["rateAttributes"]["postedAllInRate"]["amount"] == 2250


def test_customer_requirements_preset_is_no_longer_applied(org, mock_ts):
    _customer(org, default_equipment_requirements="TARPS, 8 STRAPS")
    _enable_policy(org)
    body = body_for_complete()
    mid = add_message(org, body)
    (lid,) = run_pipeline(org, mid, FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]}))
    eq = next(iter(mock_ts.loads.values()))["equipmentAttributes"]
    assert "equipmentOptions" not in eq and "otherEquipmentNeeds" not in eq


def test_margin_validation():
    from app.policy.customers import normalize
    import pytest
    assert normalize({"margin_pct": "7.5"})["margin_pct"] == 7.5
    assert normalize({"margin_pct": None})["margin_pct"] is None
    with pytest.raises(ValueError):
        normalize({"margin_pct": 120})
