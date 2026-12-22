import base64
import io
import json
from datetime import date, datetime, timedelta, timezone
import httpx
import pytest
from app.services import normalization as n
from app.services.documents import extract_text, html_to_text
from app.services.llm.providers import LLMClient, LLMError, extract_json
from app.services.truckstop.client import (TruckstopAuthError, TruckstopClient, TruckstopRejected, TruckstopRetryable,
                                           TruckstopUncertain)
from app.services.truckstop.mapping import build_payload, validate_payload
from app.state_machine import InvalidTransition, can_transition


# ---------- normalization ----------
@pytest.mark.parametrize("raw,exp", [("40,000 lbs", 40000), ("40k", 40000), ("18 tons", 36000), (45000, 45000), ("TBD", None),
                                     ("3 831.80 Lbs", 3831.8), ("46,000lbs", 46000), ("1500lbs", 1500), ("12 500 lbs", 12500)])
def test_weight(raw, exp):
    assert n.norm_weight(raw) == exp


@pytest.mark.parametrize("raw,exp", [("today or tomorrow", "2026-12-09"), ("Ready today or tomorrow", "2026-12-09"),
                                     ("by end of week", "2026-12-11"), ("PU by end of week", "2026-12-11"),
                                     ("end of the week", "2026-12-11"), ("Friday or Monday", "2026-12-11")])
def test_either_or_and_end_of_week_dates(raw, exp):
    assert n.norm_date(raw, date(2026, 12, 9)) == exp  # a Wednesday


def _c(v, conf=0.95):
    return {"value": v, "source": "email_body", "confidence": conf, "evidence": str(v)}


def test_email_wide_statements_are_joined_not_a_conflict():
    r = n.resolve_candidates("equipment_requirements", [_c("NO TARP!!"), _c("ALL LOADS REQUIRE DRIVER TO BRING DUNNAGE!")])
    assert not r["conflict"] and r["value"] == "NO TARP!!; ALL LOADS REQUIRE DRIVER TO BRING DUNNAGE!"
    r = n.resolve_candidates("load_notes", [_c("MUST MAKE PU APT"), _c("MUST MAKE PU APT MUST MAKE PU APT")])
    assert not r["conflict"] and r["value"] == "MUST MAKE PU APT MUST MAKE PU APT"


def test_several_reference_numbers_are_a_list_not_a_conflict():
    r = n.resolve_candidates("customer_load_reference", [_c("180-2026-27849-0"), _c("61419335")])
    assert not r["conflict"] and r["value"] == "180-2026-27849-0" and len(r["candidates"]) == 2
    r = n.resolve_candidates("pickup_reference", [_c("FBA1B0BMG0V1"), _c("2J8ELY2I")])
    assert not r["conflict"] and r["value"] == "FBA1B0BMG0V1"


def test_same_address_written_differently_is_not_a_conflict():
    r = n.resolve_candidates("pickup_address", [_c("150 Pulaski Street,,"), _c("150 Pulaski St,"), _c("150 Pulaski St.")])
    assert not r["conflict"] and r["value"] == "150 Pulaski St"
    assert n.resolve_candidates("pickup_address", [_c("150 Pulaski St"), _c("12 Main St")])["conflict"]
    assert n.resolve_candidates("pallet_count", [_c("5"), _c("7")])["conflict"]  # real disagreements still stop the load


def test_equipment_stated_once_for_all_loads_is_shared():
    from app.services import ai
    def load(**f):
        return ai.ExtractedLoad(fields={k: [ai.Candidate(value=v, confidence=0.95, source="email_body", evidence=v)]
                                        for k, v in f.items()})
    ext = ai.Extraction(loads=[load(pickup_city="Gary"), load(pickup_city="Laredo"),
                               load(pickup_city="Laredo", equipment_type="Flatbed MUST be free of defects")])
    ai.share_email_wide_values(ext)
    assert all(ld.fields["equipment_type"][0].value == "Flatbed MUST be free of defects" for ld in ext.loads)
    assert ext.loads[0].fields["equipment_type"][0].confidence == 0.8
    mixed = ai.Extraction(loads=[load(pickup_city="A", equipment_type="Van"), load(pickup_city="B", equipment_type="Reefer"),
                                 load(pickup_city="C")])
    ai.share_email_wide_values(mixed)
    assert "equipment_type" not in mixed.loads[2].fields  # mixed equipment: never guess


def test_dates_and_times():
    ref = date(2026, 11, 16)
    assert n.norm_date("Nov 20", ref) == "2026-11-20"
    assert n.norm_date("Jan 5", ref) == "2027-01-05"  # next occurrence, not the past
    assert n.norm_date("11/21/2026", ref) == "2026-11-21"
    assert n.norm_date("garbage", ref) is None
    assert n.norm_time("8am") == "08:00" and n.norm_time("14:30") == "14:30" and n.norm_time("12pm") == "12:00"
    assert n.norm_time("FCFS") is None and n.norm_time("25:00") is None


@pytest.mark.parametrize("raw,exp", [
    ("today", "2026-12-07"), ("Today!", "2026-12-07"), ("tonight", "2026-12-07"), ("Ready", "2026-12-07"),
    ("Ready now", "2026-12-07"), ("ASAP", "2026-12-07"), ("tomorrow", "2026-12-08"), ("PU tomorrow", "2026-12-08"),
    ("week of the 14th", "2026-12-14"),   # no month written: the email's month, not January
    ("the 3rd", "2027-01-03"),            # already past this month: next month
    ("Monday", "2026-12-07"), ("Wed", "2026-12-09"), ("pickup Friday", "2026-12-11"),  # 2026-12-07 is a Monday
    ("12/9", "2026-12-09"), ("Dec 9", "2026-12-09"), ("1/4", "2027-01-04"),
    ("Monster truck", None),
])
def test_relative_dates_are_read_from_the_email_date(raw, exp):
    assert n.norm_date(raw, date(2026, 12, 7)) == exp


def test_state_zip_phone_country():
    assert n.norm_state("Texas") == "TX" and n.norm_state("tx") == "TX" and n.norm_state("Ontario") == "ON"
    assert n.norm_state("Narnia") is None
    assert n.norm_zip("75201") == "75201" and n.norm_zip("1234") is None and n.norm_zip("m5v 2t6") == "M5V 2T6"
    assert n.norm_phone("(214) 555-0101") == "214-555-0101" and n.norm_phone("12") is None
    assert n.norm_country("United States") == "US"


def test_conflict_detection_never_picks_a_winner():
    r = n.resolve_candidates("weight", [{"value": "40,000", "source": "email", "confidence": .9, "evidence": "a"},
                                        {"value": "45000", "source": "pdf", "confidence": .9, "evidence": "b"}])
    assert r["conflict"] and r["value"] is None and len(r["candidates"]) == 2
    same = n.resolve_candidates("weight", [{"value": "40,000 lbs", "source": "e", "confidence": .9, "evidence": "a"},
                                           {"value": "40000", "source": "p", "confidence": .8, "evidence": "b"}])
    assert not same["conflict"] and same["value"] == 40000


# ---------- state machine ----------
def test_state_machine_rules():
    assert can_transition("VALIDATION_IN_PROGRESS", "READY_TO_POST")
    assert can_transition("POSTING_IN_PROGRESS", "RETRY_PENDING")
    assert not can_transition("NEEDS_HUMAN_REVIEW", "POSTING_IN_PROGRESS")  # must revalidate first
    assert not can_transition("EMAIL_RECEIVED", "POSTED_SUCCESSFULLY")
    assert not can_transition("POSTED_SUCCESSFULLY", "READY_TO_POST")


# ---------- mapping ----------
FLAT = {"pickup_city": "Dallas", "pickup_state": "TX", "pickup_date": "2030-01-10", "delivery_city": "Atlanta",
        "delivery_state": "GA", "equipment_type": "Reefer", "commodity": "frozen food", "weight": 30000.0,
        "pickup_country": "US", "delivery_country": "US"}


def test_payload_matches_documented_schema():
    p, issues = build_payload(FLAT, internal_load_id="LD-1", mapping_cfg=None)
    assert not issues and not validate_payload(p)
    assert p["equipmentAttributes"]["equipmentTypeId"] == 31 and p["commodityId"] == 26
    assert p["loadStops"][0]["earlyDateTime"] == "2030-01-10T00:00:00"
    assert {"Dimensional", "LoadActionAttributes"} <= set(p)  # documented casing


def test_counts_are_sent_as_integers():
    # Truckstop (staging) rejected palletCount 22.0: "Input string '22.0' is not a valid integer"
    p, issues = build_payload({**FLAT, "pallet_count": 22.0, "piece_count": 5.0, "length": 53.0}, internal_load_id="LD-1", mapping_cfg=None)
    assert not issues and not validate_payload(p)
    dim = p["Dimensional"]
    assert dim["palletCount"] == 22 and isinstance(dim["palletCount"], int)
    assert dim["pieceCount"] == 5 and isinstance(dim["pieceCount"], int)
    assert isinstance(dim["length"], float) and isinstance(dim["weight"], float)
    p["Dimensional"]["palletCount"] = 22.5
    assert validate_payload(p)  # fractional count is caught before we call Truckstop


def test_negated_option_keywords_are_ignored():
    from app.services.truckstop.mapping import map_options, merged_mapping
    m = merged_mapping(None)
    assert map_options("No tarp needed", mapping=m) == []
    assert map_options("hazmat, not tarped; without team", mapping=m) == [2]
    assert map_options("Tarp required", "driver must be team", mapping=m) == [1, 5]


def test_country_codes_are_three_letter():
    # Truckstop (staging): "Valid values for LoadStops[0].Location.CountryCode are ('USA','MEX','CAN')"
    p, _ = build_payload({**FLAT, "pickup_country": "US", "delivery_country": "CA"}, internal_load_id="LD-1", mapping_cfg=None)
    assert [s["location"]["countryCode"] for s in p["loadStops"]] == ["USA", "CAN"]
    p, _ = build_payload({k: v for k, v in FLAT.items() if not k.endswith("_country")}, internal_load_id="LD-1", mapping_cfg=None)
    assert [s["location"]["countryCode"] for s in p["loadStops"]] == ["USA", "USA"]
    p["loadStops"][0]["location"]["countryCode"] = "US"
    assert validate_payload(p)  # the old 2-letter value is caught locally now


def test_unmapped_equipment_and_commodity_not_guessed():
    _, issues = build_payload({**FLAT, "equipment_type": "Spaceship"}, internal_load_id="LD-1", mapping_cfg=None)
    assert issues[0]["code"] == "equipment_unmapped"
    _, issues = build_payload({**FLAT, "commodity": None}, internal_load_id="LD-1", mapping_cfg=None)
    assert issues[0]["code"] == "commodity_missing"
    p, issues = build_payload({**FLAT, "commodity": None}, internal_load_id="LD-1", mapping_cfg={"default_commodity_id": 75})
    assert not issues and p["commodityId"] == 75


def test_commodity_words_inside_longer_descriptions():
    from app.services.truckstop.mapping import map_commodity, merged_mapping
    m = merged_mapping(None)
    assert map_commodity("Paper rolls", m) == 35 and map_commodity("paper products", m) == 35
    assert map_commodity("Steel coils, 6 pcs", m) == 59  # longest synonym wins over "steel"
    assert map_commodity("palletized auto parts", m) == 11
    assert map_commodity("Canned goods", m) == 25 and map_commodity("Apparel", m) == 8
    assert map_commodity("newspaper-ish", m) is None  # whole words only: no match inside another word
    assert map_commodity("ceramics", m) is None


def test_unknown_commodity_uses_default_with_warning_and_note():
    p, issues = build_payload({**FLAT, "commodity": "ceramics"}, internal_load_id="LD-1", mapping_cfg={"default_commodity_id": 75})
    assert p["commodityId"] == 75 and "Commodity: ceramics" in p["note"]
    assert [(i["code"], i["severity"]) for i in issues] == [("commodity_defaulted", "warning")]
    _, issues = build_payload({**FLAT, "commodity": "ceramics"}, internal_load_id="LD-1", mapping_cfg=None)
    assert issues[0]["code"] == "commodity_unmapped" and issues[0]["severity"] == "error"  # no default -> review


def test_schema_rejects_bad_payload():
    p, _ = build_payload(FLAT, internal_load_id="LD-1", mapping_cfg=None)
    p["loadStops"] = p["loadStops"][:1]
    p["bogus"] = 1
    assert len(validate_payload(p)) >= 2


# ---------- documents ----------
def test_csv_xlsx_docx_html():
    assert "Dallas" in extract_text("a.csv", b"Origin,Dest\nDallas,Atlanta\n")
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Origin", "Weight"])
    wb.active.append(["Dallas", 45000])
    buf = io.BytesIO()
    wb.save(buf)
    assert "45000" in extract_text("a.xlsx", buf.getvalue())
    from docx import Document
    d = Document()
    d.add_paragraph("Pickup in Dallas")
    buf = io.BytesIO()
    d.save(buf)
    assert "Dallas" in extract_text("a.docx", buf.getvalue())
    assert "A | B" in html_to_text("<table><tr><td>A</td><td>B</td></tr></table><script>x()</script>")
    with pytest.raises(Exception):
        extract_text("a.exe", b"x")


def test_pdf_text_extraction():
    content = b"BT /F1 12 Tf 72 720 Td (Pickup Dallas TX to Atlanta GA 40000 lbs) Tj ET"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x)
    assert "Dallas" in extract_text("rc.pdf", out)


# ---------- LLM providers (HTTP mocked) ----------
def _llm(provider, handler, **kw):
    return LLMClient(provider, "m", "key", http=httpx.Client(transport=httpx.MockTransport(handler)), **kw)


def test_openai_anthropic_gemini_parsing():
    def openai(req):
        assert req.headers["authorization"] == "Bearer key"
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}], "usage": {"prompt_tokens": 1}})

    def anth(req):
        assert req.headers["x-api-key"] == "key" and "anthropic-version" in req.headers
        return httpx.Response(200, json={"content": [{"type": "tool_use", "name": "emit_result", "input": {"ok": True}}]})

    def gem(req):
        assert req.headers["x-goog-api-key"] == "key" and "key=" not in str(req.url)  # key never in URL
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '```json\n{"ok": true}\n```'}]}}]})
    assert _llm("openai", openai).test() == "ok"
    assert _llm("anthropic", anth).generate_json("s", "u", {"type": "object"}).data == {"ok": True}
    assert _llm("gemini", gem).test() == "ok"
    assert _llm("openai_compatible", openai, base_url="https://x.test/v1").test() == "ok"
    with pytest.raises(LLMError):
        _llm("openai", lambda r: httpx.Response(401, text="bad key")).test()
    with pytest.raises(LLMError):
        extract_json("not json at all")


def _gem_client(handler, model="gemini-2.5-flash"):
    return LLMClient("gemini", model, "key", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_truncated_reply_is_detected_not_parsed():
    from app.services.llm.providers import LLMTruncated
    cut = lambda req: httpx.Response(200, json={"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": '{"loads": [{"a": 1'}]}}]})
    with pytest.raises(LLMTruncated):
        _gem_client(cut).generate_json("s", "u")
    with pytest.raises(LLMTruncated):
        _llm("openai", lambda r: httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": '{"a":'}}]})).generate_json("s", "u")
    with pytest.raises(LLMTruncated):
        _llm("anthropic", lambda r: httpx.Response(200, json={"stop_reason": "max_tokens", "content": [{"type": "tool_use", "name": "emit_result", "input": {"loads": []}}]})).generate_json("s", "u", {"type": "object"})


def test_extraction_retries_truncation_with_bigger_limit_and_repairs_bad_json():
    from app.services import ai
    seen = []

    def handler(req):
        cfg = json.loads(req.content)["generationConfig"]
        seen.append(cfg["maxOutputTokens"])
        n = len(seen)
        if n == 1:   # first reply cut off
            return httpx.Response(200, json={"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": '{"loads": [{"fields": {'}]}}]})
        if n == 2:   # second reply is broken JSON
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"loads": [ {"fields": {} } '}]}}]})
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"loads": []}'}]}}]})
    ext, _res, _dropped = ai.extract_loads(_gem_client(handler), subject="s", sender="a@b.c", received="2026-11-24T00:00:00",
                                           docs=[{"id": "email_body", "text": "hello"}])
    assert ext.loads == [] and len(seen) == 3
    assert seen[1] > seen[0]  # retried with a larger output limit


def test_extraction_gives_up_cleanly_when_still_too_long():
    from app.services import ai
    cut = lambda req: httpx.Response(200, json={"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{"}]}}]})
    with pytest.raises(LLMError, match="more extracted data"):
        ai.extract_loads(_gem_client(cut), subject="s", sender="a@b.c", received="2026-11-24T00:00:00", docs=[{"id": "email_body", "text": "x"}])


def test_gemini_thinking_cannot_starve_the_answer():
    seen = {}

    def gem(req):
        seen[req.url.path] = json.loads(req.content)["generationConfig"]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]})
    for model, budget in (("gemini-2.5-flash", 0), ("gemini-2.5-pro", 128)):
        client = LLMClient("gemini", model, "key", http=httpx.Client(transport=httpx.MockTransport(gem)))
        assert client.test() == "ok"
        cfg = seen[f"/v1beta/models/{model}:generateContent"]
        assert cfg["thinkingConfig"] == {"thinkingBudget": budget}
        assert cfg["maxOutputTokens"] > 50 + 1000  # headroom beyond the requested cap
    # models without that knob get headroom only (no unknown fields sent)
    client = LLMClient("gemini", "gemini-future", "key", http=httpx.Client(transport=httpx.MockTransport(gem)))
    client.test()
    assert "thinkingConfig" not in seen["/v1beta/models/gemini-future:generateContent"]


# ---------- Truckstop client (HTTP mocked) ----------
class Tok:
    forced = 0

    def get_access_token(self, *, force_refresh=False):
        if force_refresh:
            Tok.forced += 1
        return "tok"


def _ts(handler):
    return TruckstopClient("https://api-int.truckstop.com", Tok(), http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_ts_create_success_and_headers():
    def h(req):
        assert req.url.path == "/loadmanagement/v2/load" and req.method == "POST"
        assert req.headers["authorization"] == "Bearer tok"
        return httpx.Response(201, json={"loadId": "abc"}, headers={"CorrelationId": "c1"})
    r = _ts(h).create_load({"x": 1})
    assert r.status == 201 and r.body["loadId"] == "abc" and r.correlation_id == "c1"


@pytest.mark.parametrize("status,exc", [(400, TruckstopRejected), (422, TruckstopRejected), (429, TruckstopRetryable),
                                        (503, TruckstopRetryable), (500, TruckstopUncertain), (502, TruckstopUncertain),
                                        (403, TruckstopAuthError)])
def test_ts_error_classification(status, exc):
    with pytest.raises(exc):
        _ts(lambda r: httpx.Response(status, json={"e": 1})).create_load({})


def test_ts_timeout_is_uncertain_connect_error_is_retryable():
    def timeout(req):
        raise httpx.ReadTimeout("t")

    def refused(req):
        raise httpx.ConnectError("c")
    with pytest.raises(TruckstopUncertain):
        _ts(timeout).create_load({})
    with pytest.raises(TruckstopRetryable):
        _ts(refused).create_load({})


def test_ts_401_refreshes_token_once():
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(401) if len(calls) == 1 else httpx.Response(201, json={"loadId": "z"})
    Tok.forced = 0
    assert _ts(h).create_load({}).status == 201 and Tok.forced == 1


def test_ts_find_load_by_number_scans_search_results():
    def h(req):
        if req.url.path.endswith("searchfield"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"pagination": {"totalPages": 1}, "data": [{"loadId": "g1", "loadNumber": "LD-9"}]})
    assert _ts(h).find_load_by_number("LD-9")["loadId"] == "g1"
    assert _ts(h).find_load_by_number("LD-1") is None


def test_ts_token_provider_uses_documented_flow():
    from app.services.truckstop.client import PasswordTokenProvider
    seen = {}

    def h(req):
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers["authorization"], req.content.decode()
        return httpx.Response(200, json={"access_token": "A", "refresh_token": "R", "expires_in": 1199})
    p = PasswordTokenProvider("o", lambda: None, "https://api-int.truckstop.com", http=httpx.Client(transport=httpx.MockTransport(h)))
    d = p._token_request({"client_id": "id", "client_secret": "sec"}, {"grant_Type": "password", "username": "u", "password": "p"})
    assert d["access_token"] == "A"
    assert seen["url"] == "https://api-int.truckstop.com/auth/token?scope=truckstop"
    assert seen["auth"] == "Basic " + base64.b64encode(b"id:sec").decode()
    assert "grant_Type=password" in seen["body"]


# ---------- Gmail parsing / sync ----------
def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def gmail_msg(mid="g1", body="Dallas TX to Atlanta GA", att=None):
    parts = [{"mimeType": "text/plain", "body": {"data": _b64(body)}}]
    if att:
        parts.append({"mimeType": "text/csv", "filename": att[0], "body": {"attachmentId": "a1", "size": len(att[1])}})
    return {"id": mid, "threadId": "th1", "internalDate": str(int(datetime.now(timezone.utc).timestamp() * 1000)), "labelIds": ["INBOX"],
            "payload": {"headers": [{"name": "From", "value": "s@c.test"}, {"name": "Subject", "value": "Load"}], "mimeType": "multipart/mixed",
                        "parts": parts}}


class FakeGmail:
    def __init__(self, msgs):
        self.msgs = {m["id"]: m for m in msgs}
        self.att = b"Origin,Dest\nDallas,Atlanta\n"

    def list_labels(self):
        return [{"id": "INBOX", "name": "INBOX"}]

    def list_messages(self, q="", label_ids=None, max_pages=5):
        return [{"id": i} for i in self.msgs]

    def get_message(self, mid):
        return self.msgs[mid]

    def get_attachment(self, mid, aid):
        return self.att


def test_gmail_sync_is_idempotent_and_stores_attachments(org):
    from sqlalchemy import func, select
    from app.db import session_scope
    from app.models import ConnectedEmailAccount, GmailAttachment, GmailMessage, BackgroundJob
    from app.services.gmail import service as g
    from app.services.documents import get_storage
    fake = FakeGmail([gmail_msg(att=("rc.csv", b"x" * 10))])
    for _ in range(2):  # run twice: no duplicates
        with session_scope() as db:
            g.sync_account(db, db.get(ConnectedEmailAccount, org["account_id"]), fake)
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(GmailMessage)) == 1
        a = db.scalar(select(GmailAttachment))
        assert a.extraction_status == "PENDING" and get_storage().get(a.storage_key) == fake.att
        assert db.scalar(select(func.count()).select_from(BackgroundJob).where(BackgroundJob.job_type == "process_message")) == 1


def test_gmail_filters_and_revoked_token(org):
    from app.db import session_scope
    from app.models import ConnectedEmailAccount, Notification
    from app.services.gmail import service as g
    from app.services.gmail.client import GmailAuthRevoked, GmailClient
    from app.services.rules import save_rules
    from sqlalchemy import select, func
    with session_scope() as db:
        save_rules(db, org["org_id"], {"sender_filters": ["nobody@x.test"]})
        g.sync_account(db, db.get(ConnectedEmailAccount, org["account_id"]), FakeGmail([gmail_msg()]))
    with session_scope() as db:
        from app.models import GmailMessage
        assert db.scalar(select(func.count()).select_from(GmailMessage)) == 0  # sender filter honoured

    class Store:
        refresh_token, access_token, expires_at = "r", None, None

        def update(self, *a):
            pass
    revoked = GmailClient(Store(), http=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(400, json={"error": "invalid_grant"}))))
    with session_scope() as db:
        acct = db.get(ConnectedEmailAccount, org["account_id"])
        with pytest.raises(GmailAuthRevoked):
            g.sync_account(db, acct, revoked)
        assert acct.status == "REVOKED"
        db.flush()
        assert db.scalar(select(func.count()).select_from(Notification).where(Notification.kind == "gmail_auth")) == 1


def test_gmail_oauth_state_and_url():
    from app.security import read_state, signed_state
    from app.services.gmail.client import authorization_url
    import jwt
    s = signed_state({"org": "o"})
    assert read_state(s)["org"] == "o"
    with pytest.raises(jwt.PyJWTError):
        read_state(s + "x")
    url = authorization_url(s)
    assert "gmail.readonly" in url and "access_type=offline" in url and "gmail.modify" not in url


def test_secrets_encrypted_roundtrip():
    from app.security import decrypt, encrypt
    t = encrypt("super-secret")
    assert "super-secret" not in t and decrypt(t) == "super-secret"


@pytest.mark.parametrize("text,expected", [
    ("53ft flatbed", 12), ("48' Flatbed", 12), ("Flatbed w/ tarps", 12), ("53 dry van", 43), ("53 ft dry van", 43),
    ("Reefer 53ft", 31), ("dry van 53", 43), ("Dry Van/Reefer", 53), ("53ft van with liftgate", 51),
    ("1X40HQ", 8), ("40HC", 8), ("20GP", 8), ("45' HQ", 8), ("40ft container", 8),
    ("Van", 43), ("step deck", 37), ("RGN", 32), ("spaceship", None), ("53", None),
])
def test_equipment_wording_from_real_emails(text, expected):
    from app.services.truckstop.mapping import map_equipment, merged_mapping
    assert map_equipment(text, merged_mapping({})) == expected


def test_gmail_sync_without_read_permission_says_so(org):
    from app.db import session_scope
    from app.models import ConnectedEmailAccount, Notification
    from app.services.gmail import service as g
    from sqlalchemy import select
    with session_scope() as db:  # signed in with Google but left "read your email" unticked
        db.get(ConnectedEmailAccount, org["account_id"]).scopes = "openid https://www.googleapis.com/auth/userinfo.email"
    with session_scope() as db:
        a = db.get(ConnectedEmailAccount, org["account_id"])
        assert g.sync_account(db, a, FakeGmail([gmail_msg()]))["listed"] == 0
        assert a.status == "ERROR" and "tick" in a.last_error
        db.flush()
        assert db.scalar(select(Notification).where(Notification.title.like("%not readable%")))


def test_gmail_quota_keeps_what_was_fetched_and_carries_on(org, monkeypatch):
    """Google's per-minute quota hit halfway through a first sync: what was fetched is kept, the rest comes next run."""
    from sqlalchemy import func, select
    from app.db import session_scope
    from app.models import ConnectedEmailAccount, GmailMessage, GmailSyncState
    from app.services.gmail import service as g
    from app.services.gmail.client import GmailRateLimited
    msgs = [gmail_msg(f"m{i}") for i in range(5)]
    for i, m in enumerate(msgs):
        m["internalDate"] = str(int(m["internalDate"]) - (5 - i) * 60000)
    msgs.reverse()  # Gmail lists newest first

    class Limited(FakeGmail):
        calls = 0

        def get_message(self, mid):
            Limited.calls += 1
            if Limited.calls == 3:
                raise GmailRateLimited("Gmail rate limit 403")
            return super().get_message(mid)
    fake = Limited(msgs)
    count = lambda db: db.scalar(select(func.count()).select_from(GmailMessage))
    with session_scope() as db:
        stats = g.sync_account(db, db.get(ConnectedEmailAccount, org["account_id"]), fake)
        assert stats.get("rate_limited") and stats.get("more")
    with session_scope() as db:
        assert count(db) == 2  # the two oldest kept, not thrown away
        assert db.scalar(select(GmailSyncState)).next_sync_at > g.utcnow()
    with session_scope() as db:
        g.sync_account(db, db.get(ConnectedEmailAccount, org["account_id"]), fake)
    with session_scope() as db:
        assert count(db) == 5
    monkeypatch.setattr(g, "MAX_FETCH_PER_SYNC", 2)  # a big backlog comes in slices, each one kept
    more = [gmail_msg(f"n{i}") for i in range(5)]
    fake2 = FakeGmail(msgs + more)
    runs = 0
    while True:
        runs += 1
        with session_scope() as db:
            if not g.sync_account(db, db.get(ConnectedEmailAccount, org["account_id"]), fake2).get("more"):
                break
    with session_scope() as db:
        assert count(db) == 10 and runs == 3


def test_mailbox_sync_jobs_jump_the_ai_queue(org):
    from app.db import session_scope
    from app.services.jobs import claim, enqueue
    with session_scope() as db:
        enqueue(db, "process_message", {"message_id": "x"}, org_id=org["org_id"])
        enqueue(db, "sync_account", {"account_id": str(org["account_id"])}, org_id=org["org_id"], delay_seconds=-1)
        enqueue(db, "sync_account", {"account_id": "y"}, org_id=org["org_id"])
    with session_scope() as db:
        assert claim(db).job_type == "sync_account"
        assert claim(db).job_type == "sync_account"
        assert claim(db).job_type == "process_message"


def test_new_mailbox_reads_only_its_last_3_hours(org):
    from datetime import timedelta
    from sqlalchemy import func, select
    from app.db import session_scope
    from app.models import ConnectedEmailAccount, GmailMessage
    from app.services.gmail import service as g
    from app.services.rules import save_rules
    old, new = gmail_msg("old"), gmail_msg("new")
    old["internalDate"] = str(int(old["internalDate"]) - 5 * 3600 * 1000)  # 5 hours ago
    seen = {}

    class F(FakeGmail):
        def list_messages(self, q="", label_ids=None, max_pages=5):
            seen["q"] = q
            return super().list_messages(q, label_ids, max_pages)
    with session_scope() as db:
        save_rules(db, org["org_id"], {"processing_start_date": "2020-01-01"})  # an old start date does not widen it
        a = db.get(ConnectedEmailAccount, org["account_id"])
        g.sync_account(db, a, F([new, old]))
        after = int(seen["q"].split("after:")[1].split()[0])
        assert abs(after - (g.utcnow() - timedelta(hours=3)).timestamp()) < 60
        assert a.config["read_from"]
    with session_scope() as db:
        assert db.scalars(select(GmailMessage.gmail_message_id)).all() == ["new"]  # the 5-hour-old email is skipped


def test_jobs_run_first_come_first_served_one_email_at_a_time(org):
    """A load already being worked on goes to Truckstop before the next email is read; oldest first within a stage."""
    from app.db import session_scope
    from app.services.jobs import claim, enqueue
    with session_scope() as db:
        enqueue(db, "process_message", {"message_id": "email-1"}, org_id=org["org_id"])
        enqueue(db, "process_message", {"message_id": "email-2"}, org_id=org["org_id"])
        enqueue(db, "validate_load", {"load_id": "load-a"}, org_id=org["org_id"])
        enqueue(db, "post_load", {"load_id": "load-b"}, org_id=org["org_id"])
    order = []
    with session_scope() as db:
        while (j := claim(db)) is not None:
            order.append(j.payload.get("message_id") or j.payload.get("load_id"))
    assert order == ["load-b", "load-a", "email-1", "email-2"]


def test_pickup_window_posts_its_start_or_today_while_open(monkeypatch):
    from datetime import date
    from app import timeutil
    from app.services.normalization import norm_date
    monkeypatch.setattr(timeutil, "business_today", lambda: date(2026, 12, 22))
    ref = date(2026, 12, 22)
    assert norm_date("12/17/2026 00:00 - 12/24/2026 00:00", ref) == "2026-12-22"   # open now: today
    assert norm_date("12/21/2026 00:00 - 01/08/2027 00:00", ref) == "2026-12-22"
    assert norm_date("12/28/2026 00:00 - 01/02/2027 00:00", ref) == "2026-12-28"   # not open yet: its first day
    assert norm_date("12/10/2026 00:00 - 12/15/2026 00:00", ref) == "2026-12-10"   # closed: start (flagged as past)
    assert norm_date("12/23/2026", ref) == "2026-12-23"


def test_portal_pickup_window_becomes_one_candidate():
    from app.services import ai
    body = ("Stop Order: 1\nPickup Window Start: 12/17/2026 00:00\nPickup Window End: 12/28/2026 00:00\n"
            "Origin City/State/Zip: PLAIN DEALING/LA/71064\n")
    two = ai.Extraction(loads=[ai.ExtractedLoad(fields={"pickup_date": [
        ai.Candidate(value="2026-12-17", confidence=0.95, source="email_body", evidence="Pickup Window Start: 12/17/2026 00:00"),
        ai.Candidate(value="2026-12-28", confidence=0.95, source="email_body", evidence="Pickup Window End: 12/28/2026 00:00")]})])
    start_only = ai.Extraction(loads=[ai.ExtractedLoad(fields={"pickup_date": [
        ai.Candidate(value="2026-12-17", confidence=0.95, source="email_body", evidence="Pickup Window Start: 12/17/2026 00:00")]})])
    plain = ai.Extraction(loads=[ai.ExtractedLoad(fields={"pickup_date": [
        ai.Candidate(value="12/23", confidence=0.95, source="email_body", evidence="PU 12/23")]})])
    docs = [{"id": "email_body", "text": body}]
    for ext in (two, start_only, plain):
        ai.merge_pickup_window(ext, docs)
    for ext in (two, start_only):
        (c,) = ext.loads[0].fields["pickup_date"]
        assert c.value == "12/17/2026 00:00 - 12/28/2026 00:00" and c.evidence.startswith("Pickup Window Start")
    assert plain.loads[0].fields["pickup_date"][0].value == "12/23"
