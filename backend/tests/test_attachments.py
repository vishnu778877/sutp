"""Attachment handling: classifier sees attachment content, images / scanned PDFs are transcribed by the AI model,
.txt/.doc/.eml are read, HTML is used when the plain-text part is a stub, inline images and forwarded mails are collected."""
import io
import json
from email.message import EmailMessage
from pathlib import Path
import httpx
import pytest
from PIL import Image
from sqlalchemy import select
from app.db import session_scope
from app.fields import LoadStatus as S
from app.models import GmailAttachment, Load
from app.services import documents as d
from app.services import orchestrator as orch
from app.services.gmail.client import parse_message
from app.services.gmail.imap_client import parse_rfc822
from app.services.llm.providers import LLMClient, LLMError
from .helpers import *  # noqa

FIXTURES = Path(__file__).parent / "fixtures"


def png(w=800, h=600, mode="RGB") -> bytes:
    buf = io.BytesIO()
    Image.new(mode, (w, h), "white").save(buf, "PNG")
    return buf.getvalue()


def xlsx_with(text: str) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append([text])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def stored_attachment(ids_unused, filename, data, mime="application/octet-stream"):
    key = f"test/{filename}"
    d.get_storage().put(key, data)
    return GmailAttachment(filename=filename, mime_type=mime, storage_key=key, size_bytes=len(data))


def fields_from(source, body):
    f = complete_fields(body)
    for cands in f.values():
        for c in cands:
            c["source"] = source
    return f


# ---------- body selection ----------
def test_html_is_used_when_plain_part_is_a_stub():
    html = "<p>New load</p><table><tr><td>Origin</td><td>Dallas, TX</td></tr><tr><td>Weight</td><td>42,000 lbs</td></tr></table>" * 3
    body = d.choose_body("View this email in your browser.", html)
    assert "Dallas, TX" in body and "42,000 lbs" in body


def test_plain_part_kept_when_it_carries_the_same_content():
    plain = "Load from Dallas, TX to Atlanta, GA, Dry Van, 42,000 lbs."
    assert d.choose_body(plain, f"<p>{plain}</p>") == plain
    assert d.choose_body("", "<p>Only html</p>") == "Only html"
    assert d.choose_body("Only plain", "") == "Only plain"


def test_html_table_lost_in_plain_part_is_recovered():
    plain = "Please book the load below. Origin Dallas TX Destination Atlanta GA Weight 42000"
    html = ("<p>Please book the load below.</p><table><tr><td>Origin</td><td>Destination</td><td>Weight</td></tr>"
            "<tr><td>Dallas TX</td><td>Atlanta GA</td><td>42000</td></tr></table>")
    assert "Origin | Destination | Weight" in d.choose_body(plain, html)


# ---------- new formats ----------
def test_txt_in_utf8_cp1252_and_utf16():
    assert "Dallas" in d.extract_text("a.txt", "Pickup Dallas, TX".encode())
    assert "Café" in d.extract_text("a.txt", "Café Dallas".encode("cp1252"))
    assert "Dallas" in d.extract_text("a.txt", "Pickup Dallas".encode("utf-16"))


def test_legacy_word_doc_text_and_table():
    text = d.extract_text("tender.doc", (FIXTURES / "load_tender.doc").read_bytes())
    assert "Pickup: Dallas, TX on 12/10/2026" in text and "42,000 lbs" in text and "Café" in text
    assert "Rate | $2,100" in text and "Commodity | Paper goods" in text
    with pytest.raises(ValueError):
        d.extract_text("bad.doc", b"not an ole file")


def test_forwarded_eml_includes_body_and_its_attachments():
    m = EmailMessage()
    m["From"], m["Subject"] = "shipper@cust.test", "FW: load"
    m.set_content("See the sheet. Pickup Dallas, TX.")
    m.add_attachment(xlsx_with("Weight 42,000 lbs"), maintype="application",
                     subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename="sheet.xlsx")
    m.add_attachment(png(), maintype="image", subtype="png", filename="photo.png")
    text = d.extract_text("fwd.eml", m.as_bytes())
    assert "Pickup Dallas, TX" in text and "shipper@cust.test" in text
    assert "[Attachment: sheet.xlsx]" in text and "42,000 lbs" in text
    assert "[Attachment not read: photo.png]" in text


def test_effective_filename_from_mime_type():
    assert d.effective_filename("Load tender", "message/rfc822") == "Load tender.eml"
    assert d.effective_filename("scan", "image/jpeg") == "scan.jpg"
    assert d.effective_filename("rates.xlsx", "application/octet-stream") == "rates.xlsx"
    assert d.effective_filename("blob", "application/x-unknown") == "blob"


# ---------- images and scanned PDFs ----------
def test_image_needs_vision_and_is_reencoded_as_jpeg():
    with pytest.raises(d.NeedsVision) as e:
        d.extract_text("sheet.png", png(3000, 2000, "RGBA"))
    ((mime, data),) = e.value.images
    assert mime == "image/jpeg"
    assert max(Image.open(io.BytesIO(data)).size) == d.IMAGE_MAX_SIDE  # downscaled


def test_logo_sized_and_broken_images():
    with pytest.raises(d.ImageTooSmall):
        d.extract_text("image001.png", png(140, 50))
    with pytest.raises(ValueError):
        d.extract_text("x.jpg", b"definitely not an image")


def test_scanned_pdf_needs_vision():
    buf = io.BytesIO()
    Image.new("RGB", (1200, 1600), "white").save(buf, "PDF")
    with pytest.raises(d.NeedsVision) as e:
        d.extract_text("scan.pdf", buf.getvalue())
    assert len(e.value.images) == 1 and e.value.images[0][0] == "image/jpeg"


# ---------- providers read images (read_image; Gemini/OpenAI shapes are covered in test_fallback) ----------
def test_anthropic_read_image_shape():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "Dallas | Atlanta"}]})
    c = LLMClient("anthropic", "m", "k", http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert c.read_image(b"\xff\xd8jpeg", "image/jpeg") == "Dallas | Atlanta"
    content = seen["body"]["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"


# ---------- pipeline ----------
def test_see_attached_email_is_classified_with_the_spreadsheet_content(org, mock_ts):
    sheet_text = body_for_complete()
    att = stored_attachment(org, "loads.xlsx", xlsx_with(sheet_text))
    mid = add_message(org, "Hi, please see the attached load sheet. Thanks", attachments=[att])
    llm = FakeLLM(extraction={"loads": [{"fields": fields_from("attachment:loads.xlsx", sheet_text)}]})
    (lid,) = run_pipeline(org, mid, llm)
    assert "Dallas, TX to Atlanta, GA" in llm.classify_prompts[0]  # the classifier saw the attachment, not just its name
    assert '<document id="attachment:loads.xlsx">' in llm.classify_prompts[0]
    assert status_of(lid) == S.POSTED_SUCCESSFULLY


def test_image_attachment_is_transcribed_and_its_values_posted(org, mock_ts):
    transcript = body_for_complete()
    att = stored_attachment(org, "ratesheet.png", png(), "image/png")
    mid = add_message(org, "Load attached", attachments=[att])
    llm = FakeLLM(transcription=transcript,
                  extraction={"loads": [{"fields": fields_from("attachment:ratesheet.png", transcript)}]})
    (lid,) = run_pipeline(org, mid, llm)
    assert len(llm.image_calls) == 1 and llm.image_calls[0][0] == "image/jpeg"  # re-encoded before sending
    assert status_of(lid) == S.POSTED_SUCCESSFULLY
    with session_scope() as db:
        a = db.scalar(select(GmailAttachment))
        assert a.extraction_status == "DONE" and a.extracted_text == transcript


def test_scanned_pdf_pages_are_each_transcribed(org, mock_ts):
    pages = [Image.new("RGB", (1200, 1600), "white") for _ in range(2)]
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:])
    att = stored_attachment(org, "scan.pdf", buf.getvalue(), "application/pdf")
    mid = add_message(org, "scan attached", attachments=[att])
    llm = FakeLLM(transcription="Pickup Dallas, TX")
    run_pipeline(org, mid, llm, post=False)
    assert len(llm.image_calls) == 2
    with session_scope() as db:
        a = db.scalar(select(GmailAttachment))
        assert a.extraction_status == "DONE" and "--- page 2 ---" in a.extracted_text


def test_image_without_text_is_skipped_not_failed(org, mock_ts):
    att = stored_attachment(org, "photo.jpg", png(), "image/jpeg")
    body = body_for_complete()
    mid = add_message(org, body, attachments=[att])
    run_pipeline(org, mid, FakeLLM(transcription="", extraction={"loads": [{"fields": complete_fields(body)}]}))
    with session_scope() as db:
        assert db.scalar(select(GmailAttachment)).extraction_status == "SKIPPED"


def test_signature_logo_is_skipped_without_an_ai_call(org, mock_ts):
    att = stored_attachment(org, "image001.png", png(150, 60), "image/png")
    body = body_for_complete()
    mid = add_message(org, body, attachments=[att])
    llm = FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]})
    (lid,) = run_pipeline(org, mid, llm)
    assert llm.image_calls == [] and status_of(lid) == S.POSTED_SUCCESSFULLY
    with session_scope() as db:
        assert db.scalar(select(GmailAttachment)).extraction_status == "SKIPPED"


def test_model_without_vision_fails_only_that_attachment(org, mock_ts):
    att = stored_attachment(org, "scan.jpg", png(), "image/jpeg")
    body = body_for_complete()
    mid = add_message(org, body, attachments=[att])
    llm = FakeLLM(extraction={"loads": [{"fields": complete_fields(body)}]},
                  vision_error=LLMError("openai HTTP 400: model does not support image input"))
    (lid,) = run_pipeline(org, mid, llm)
    with session_scope() as db:
        a = db.scalar(select(GmailAttachment))
        assert a.extraction_status == "FAILED" and "support images" in a.extraction_error
    # existing policy: an unreadable attachment is a warning on the load; the body alone was complete, so it still posts
    with session_scope() as db:
        issues = orch.latest_validation(db, db.get(Load, lid)).issues
    assert any(i["code"] == "attachment_failed" for i in issues)


def test_temporary_ai_error_on_an_image_retries_the_whole_message(org, mock_ts):
    att = stored_attachment(org, "scan.jpg", png(), "image/jpeg")
    mid = add_message(org, "see attached", attachments=[att])
    llm = FakeLLM(vision_error=LLMError("gemini HTTP 429: quota exceeded"))
    orch.active_llm = lambda db, org_id: (llm, None)
    with pytest.raises(LLMError):
        with session_scope() as db:
            orch.process_message(db, mid)
    with session_scope() as db:  # rolled back: still pending, so the retry reads the image again
        assert db.scalar(select(GmailAttachment)).extraction_status == "PENDING"
        assert db.scalar(select(Load)) is None


# ---------- mail parsing ----------
def test_imap_collects_inline_images_and_forwarded_messages():
    fwd = EmailMessage()
    fwd["Subject"] = "Original load"
    fwd.set_content("Pickup Dallas, TX")
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"] = "a@b.test", "FW", "<x1@b.test>"
    m.set_content("plain body")
    m.add_alternative("<p>html body <img src='cid:img1'></p>", subtype="html")
    m.get_payload()[1].add_related(png(), maintype="image", subtype="png", cid="<img1>")
    m.add_attachment(fwd)  # message/rfc822 without a filename
    m.add_attachment(b"Dallas,Atlanta", maintype="text", subtype="csv", filename="rc.csv")
    p = parse_rfc822(m.as_bytes(), "INBOX", "INBOX:1:1")
    names = [a["filename"] for a in p["attachments"]]
    assert "rc.csv" in names
    assert any(n.startswith("inline-image-") and n.endswith(".png") for n in names)
    eml = next(a for a in p["attachments"] if a["mime_type"] == "message/rfc822")
    assert eml["filename"].endswith(".eml") and b"Pickup Dallas, TX" in eml["data"]
    assert p["text_plain"].strip() == "plain body"


def test_gmail_api_names_inline_images_without_a_filename():
    msg = {"id": "g1", "internalDate": "0", "payload": {"mimeType": "multipart/related", "headers": [], "parts": [
        {"mimeType": "text/html", "body": {"data": "PHA-aGk8L3A-"}},
        {"mimeType": "image/png", "filename": "", "body": {"attachmentId": "a1", "size": 5000}}]}}
    atts = parse_message(msg)["attachments"]
    assert atts and atts[0]["filename"] == "inline-image-1.png" and atts[0]["attachment_id"] == "a1"


def test_forwarded_email_that_is_base64_encoded_is_still_read():
    """Some mail apps base64-encode an attached message/rfc822; Python then parses it as an empty message."""
    from app.services.gmail.imap_client import parse_rfc822
    inner = EmailMessage()
    inner["From"], inner["Subject"] = "customer@other.example", "Load FW-1200"
    inner.set_content("Ref FW-1200. Pickup Nashville, TN 12/17/2026, deliver Louisville, KY. Step Deck, 41,000 lbs.")
    outer = EmailMessage()
    outer["From"], outer["Subject"], outer["Message-ID"] = "ops@broker.example", "Fwd: load", "<fw@x>"
    outer.set_content("FYI, please post.")
    outer.add_attachment(inner.as_bytes(), maintype="message", subtype="rfc822", filename="original.eml")
    raw = outer.as_bytes()
    assert b"Content-Transfer-Encoding: base64" in raw
    att = parse_rfc822(raw, "INBOX", "x")["attachments"][0]
    assert att["filename"] == "original.eml" and att["data"].startswith(b"From: customer@other.example")
    text = d.extract_text("original.eml", att["data"])
    assert "Load FW-1200" in text and "Nashville, TN" in text
    nested = EmailMessage()  # and the same thing one level deeper, inside an .eml
    nested["Subject"] = "Fwd: Fwd"
    nested.set_content("see attached")
    nested.add_attachment(inner.as_bytes(), maintype="message", subtype="rfc822", filename="inner.eml")
    assert "Louisville, KY" in d.extract_text("outer.eml", nested.as_bytes())
