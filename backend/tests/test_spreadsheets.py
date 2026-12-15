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
    assert len(parts) == 3 and all("TL Rate" in p for p in parts)  # each part keeps the column header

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
    assert len(llm.calls) == 3 and len(ext.loads) == 100 and res.data["parts"] == 3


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
