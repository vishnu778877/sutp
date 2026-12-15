"""Load lists sent as spreadsheets: long system exports, staff sending them to the inbox, bid lists, Canadian provinces."""
import io
from openpyxl import Workbook
from app.services import ai, screening
from app.services import documents as d
from app.services.truckstop.mapping import build_payload, merged_mapping
from .helpers import *  # noqa

HEADER = ["Notes", "Participant Currency", "TL Rate (w FSC)", "Closing Date (EST)", "PU Window Start", "Orig Address 2",
          "Orig City", "Orig State", "Dest City", "Dest State", "Equip Type", "Carrier Name", "PTMX #"]


def _export(rows: int) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Spot Rate Load Board Requests"
    ws.append(HEADER)
    for i in range(rows):
        ws.append([None, "USD", 1200 + i, "12/29/2026, 12:00", "12/20/2026, 0:00", None, f"TOWN{i}", "SC",
                   "TAYLORSVILLE", "NC", "FLATBED TRUCK", "OUR BROKERAGE LLC", 61418000 + i])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_long_export_is_kept_whole_without_empty_or_repeated_columns():
    text = d.extract_text("Spot Rate Load Board Requests.xlsx", _export(344))
    assert "file too long" not in text and "TOWN343" in text
    assert "Orig Address 2" not in text and "Notes" not in text.split("\n")[2]  # empty columns dropped
    assert "All rows: Participant Currency = USD" in text  # same value on every row: said once
    assert text.count("OUR BROKERAGE LLC") == 1


def test_long_sheet_is_read_in_parts_and_every_row_becomes_a_load():
    text = d.extract_text("list.xlsx", _export(100))
    parts = ai.split_sheet(text)
    assert len(parts) == 5 and all("TL Rate" in p for p in parts)  # each part keeps the column header

    class PerPart(FakeLLM):
        def generate_json(self, system, user, schema=None, max_tokens=8000):
            self.calls.append(user)
            towns = [t for t in user.split() if t.startswith("TOWN")]
            return LLMResult({"loads": [{"fields": {"pickup_city": [
                {"value": t, "confidence": 0.95, "source": "attachment:list.xlsx", "evidence": t}]}} for t in towns]}, {}, "")
    llm = PerPart()
    ext, res, _ = ai.extract_loads(llm, subject="list", sender="a@b.test", received="2026-12-15",
                                   docs=[{"id": "email_body", "text": "see attached"},
                                         {"id": "attachment:list.xlsx", "text": text}])
    assert len(llm.calls) == 5 and len(ext.loads) == 100 and res.data["parts"] == 5


def test_staff_sending_a_spreadsheet_to_the_inbox_means_post_these():
    assert screening.internal_wants_posting("list", "-- \nBen\nOur Brokerage", ["Spot Rate Load Board Requests.xlsx"])
    assert not screening.internal_wants_posting("lunch", "see you at 12", ["menu.png"])


def test_bid_lists_are_load_lists_for_the_extractor():
    assert "Spot-rate, bid or quote-request LISTS" in ai.EXTRACT_SYSTEM and "Closing Date" in ai.EXTRACT_SYSTEM


def test_a_canadian_province_is_posted_as_canada():
    flat = {"pickup_city": "GRANDE CACHE", "pickup_state": "AB", "pickup_date": future(), "delivery_city": "Fremont",
            "delivery_state": "NE", "equipment_type": "Flatbed", "weight": 45000, "commodity": "lumber"}
    payload, _ = build_payload(flat, internal_load_id="X-LD-000001", mapping_cfg=merged_mapping(None))
    stops = {s["type"]: s["location"]["countryCode"] for s in payload["loadStops"]}
    assert stops == {1: "CAN", 2: "USA"}


def test_a_value_the_ai_gave_only_as_a_quote_is_read_from_the_quote():
    body = "GATEWAY - NEW HAVEN, CT | 7AM-2PM\nUNION CITY\nGA\n2000\nALL LOADS FIT A STANDARD 48 FOOT FLATBED. 48' FLATBED"
    q = lambda ev: {"source": "email_body", "evidence": ev, "confidence": 0.95}  # no "value" key at all
    llm = FakeLLM(extraction={"loads": [{"fields": {
        "pickup_city": [q("NEW HAVEN")], "pickup_state": [q("CT")], "delivery_city": [q("UNION CITY")],
        "delivery_state": [q("GA")], "rate": [q("2000")],
        "equipment_type": [q("ALL LOADS FIT A STANDARD 48 FOOT FLATBED"), q("48' FLATBED")]}}]})
    ext, _, _ = ai.extract_loads(llm, subject="Taiga", sender="a@b.test", received="2026-12-15",
                                 docs=[{"id": "email_body", "text": body}])
    f = ext.loads[0].fields
    assert f["pickup_city"][0].value == "NEW HAVEN" and f["delivery_state"][0].value == "GA" and f["rate"][0].value == "2000"
    from app.services.normalization import resolve_candidates
    from datetime import date
    r = resolve_candidates("equipment_type", [c.model_dump() for c in f["equipment_type"]], date(2026, 12, 15))
    assert not r["conflict"] and map_equipment_id(r["value"]) == 12


def map_equipment_id(text):
    from app.services.truckstop.mapping import map_equipment
    return map_equipment(text, merged_mapping(None))


def test_a_spreadsheet_from_our_staff_is_never_dropped_as_internal_chat():
    from types import SimpleNamespace as N
    from app.services import orchestrator as orch
    msg = N(sender="Ben <ben@ourco.test>", subject="Loads", body_text="-- \nBen",
            attachments=[N(filename="Spot Rate Load Board Requests.xlsx")])
    cls = N(category="GENERAL_FREIGHT_COMMUNICATION", is_freight_related=False, reasoning="internal")
    out = orch._screen(msg, cls, {"email_domains": ["ourco.test"]})
    assert out and cls.category == "MULTIPLE_LOADS" and cls.is_freight_related
    chat = N(sender="Ben <ben@ourco.test>", subject="lunch", body_text="12?", attachments=[N(filename="menu.png")])
    cls2 = N(category="GENERAL_FREIGHT_COMMUNICATION", is_freight_related=False, reasoning="internal")
    orch._screen(chat, cls2, {"email_domains": ["ourco.test"]})
    assert cls2.category == "GENERAL_FREIGHT_COMMUNICATION"


def test_a_part_too_big_for_one_reply_is_read_in_halves_without_losing_rows():
    from app.services.llm.providers import LLMTruncated
    text = d.extract_text("list.xlsx", _export(50))

    class SmallReplies(FakeLLM):  # like a model whose reply holds at most 7 loads
        def generate_json(self, system, user, schema=None, max_tokens=8000):
            towns = [t for t in user.split() if t.startswith("TOWN")]
            self.calls.append(len(towns))
            if len(towns) > 7:
                raise LLMTruncated("cut off")
            return LLMResult({"loads": [{"fields": {"pickup_city": [
                {"value": t, "confidence": 0.95, "source": "attachment:list.xlsx", "evidence": t}]}} for t in towns]}, {}, "")
    ext, _, _ = ai.extract_loads(SmallReplies(), subject="list", sender="a@b.test", received="2026-12-15",
                                 docs=[{"id": "email_body", "text": "see attached"},
                                       {"id": "attachment:list.xlsx", "text": text}])
    got = sorted(ld.fields["pickup_city"][0].value for ld in ext.loads)
    assert got == sorted(f"TOWN{i}" for i in range(50))


def test_an_ai_account_out_of_credit_makes_emails_wait_not_fail():
    from app.services import orchestrator as orch
    from app.services.llm.providers import LLMError
    assert orch.is_transient_llm_error(LLMError('gemini HTTP 402: {"error": {"message": "Your prepayment credits are depleted."}}'))
    assert not orch.is_transient_llm_error(LLMError("gemini HTTP 400: bad request"))
