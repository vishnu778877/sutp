"""Attachment storage + text extraction (PDF, XLSX, XLS, CSV, DOCX) and HTML email -> text."""
import csv
import io
import os
import re
import uuid
from pathlib import Path
from bs4 import BeautifulSoup
from ..config import get_settings

IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
SUPPORTED_EXT = {".pdf", ".xlsx", ".xls", ".csv", ".docx", *IMAGE_MIME}
MIN_IMAGE_BYTES = 6_000     # smaller images are logos/tracking pixels/signature icons, not a load screenshot
MAX_IMAGES_PER_EMAIL = 5
MAX_TEXT_CHARS = 60_000


# ---------------- storage (private) ----------------
class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise ValueError("invalid storage key")
        return p

    def put(self, key: str, data: bytes) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()


class S3Storage:  # pragma: no cover - requires AWS credentials
    def __init__(self, bucket: str, prefix: str):
        import boto3
        self.s3 = boto3.client("s3")
        self.bucket, self.prefix = bucket, prefix

    def put(self, key, data):
        self.s3.put_object(Bucket=self.bucket, Key=self.prefix + key, Body=data, ServerSideEncryption="AES256")

    def get(self, key):
        return self.s3.get_object(Bucket=self.bucket, Key=self.prefix + key)["Body"].read()


_storage = None


def get_storage():
    global _storage
    if _storage is None:
        s = get_settings()
        _storage = S3Storage(s.s3_bucket, s.s3_prefix) if s.storage_backend == "s3" else LocalStorage(s.storage_local_dir)
    return _storage


def set_storage(st):
    global _storage
    _storage = st


def safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]", "_", os.path.basename(name or "attachment"))[:200] or "attachment"


def make_storage_key(org_id, message_id, filename: str) -> str:
    return f"{org_id}/{message_id}/{uuid.uuid4().hex}_{safe_filename(filename)}"


# ---------------- HTML ----------------
def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    for t in soup(["script", "style", "head"]):
        t.decompose()
    for table in soup.find_all("table"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)) for c in tr.find_all(["td", "th"])]
            if any(cells):
                rows.append(" | ".join(cells))
        table.replace_with(soup.new_string("\n" + "\n".join(rows) + "\n"))
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for p in soup.find_all(["p", "div", "li", "tr"]):
        p.append("\n")
    text = soup.get_text()
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()


# ---------------- attachments ----------------
class UnsupportedAttachment(Exception):
    pass


def extract_text(filename: str, data: bytes) -> str:
    ext = Path(filename.lower()).suffix
    if ext == ".pdf":
        return _pdf(data)
    if ext == ".xlsx":
        return _xlsx(data)
    if ext == ".xls":
        return _xls(data)
    if ext == ".csv":
        return _csv(data)
    if ext == ".docx":
        return _docx(data)
    raise UnsupportedAttachment(f"unsupported attachment type {ext or '(none)'}")


def _cap(text: str) -> str:
    return text[:MAX_TEXT_CHARS]


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            raise ValueError("PDF is password protected")
    parts = [(p.extract_text() or "") for p in reader.pages]
    text = "\n\n".join(parts).strip()
    if len(text) < 20:
        text = _ocr_pdf(data) or text
        if len(text) < 20:
            raise ValueError("PDF has no extractable text (scanned image). Install OCR (pytesseract + pdf2image) or review manually.")
    return _cap(text)


def _ocr_pdf(data: bytes) -> str:  # optional OCR path
    try:
        import pytesseract
        from pdf2image import convert_from_bytes
    except ImportError:
        return ""
    try:
        return "\n\n".join(pytesseract.image_to_string(img) for img in convert_from_bytes(data)[:10])
    except Exception:
        return ""


def _rows_to_text(sheet_name: str, rows) -> str:
    lines = [f"[Sheet: {sheet_name}]"]
    for r in rows:
        cells = ["" if c is None else str(c).strip() for c in r]
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _xlsx(data: bytes) -> str:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    return _cap("\n\n".join(_rows_to_text(ws.title, ws.iter_rows(values_only=True)) for ws in wb.worksheets))


def _xls(data: bytes) -> str:
    import xlrd
    wb = xlrd.open_workbook(file_contents=data)
    out = []
    for sh in wb.sheets():
        out.append(_rows_to_text(sh.name, (sh.row_values(i) for i in range(sh.nrows))))
    return _cap("\n\n".join(out))


def _csv(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096])
    except csv.Error:
        dialect = csv.excel
    return _cap(_rows_to_text("csv", csv.reader(io.StringIO(text), dialect)))


def _docx(data: bytes) -> str:
    from docx import Document
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for t in doc.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return _cap("\n".join(parts))
