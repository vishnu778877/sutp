"""Attachment storage + text extraction and HTML email -> text.

Text formats (PDF, XLSX, XLS, CSV, DOCX, DOC, TXT, EML) are converted to text here. Images, and PDFs without a text layer
(scans), cannot be read locally: extract_text raises NeedsVision with prepared page images, and the caller has the AI
model transcribe them (see ai.transcribe_images). The transcript then becomes the attachment's text, so the usual
evidence check (every extracted value must quote its source) still applies."""
import csv
import email
import io
import os
import re
import struct
import uuid
from email import policy
from pathlib import Path
from bs4 import BeautifulSoup
from ..config import get_settings

TEXT_EXT = {".pdf", ".xlsx", ".xlsm", ".xls", ".csv", ".tsv", ".docx", ".doc", ".txt", ".eml", ".msg", ".htm", ".html"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}
SUPPORTED_EXT = TEXT_EXT | IMAGE_EXT
MAX_TEXT_CHARS = 60_000
SHEET_MAX_CHARS = 400_000  # spreadsheets are read in parts (ai.split_sheet), so a long export is kept whole

# attachments that arrive without a usable extension are typed by their MIME type
MIME_EXT = {
    "application/pdf": ".pdf", "text/csv": ".csv", "text/plain": ".txt", "message/rfc822": ".eml",
    "application/msword": ".doc", "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/gif": ".gif", "image/webp": ".webp",
    "image/bmp": ".bmp", "image/tiff": ".tiff", "image/heic": ".heic", "image/heif": ".heif",
    "application/vnd.ms-outlook": ".msg", "text/html": ".html", "text/tab-separated-values": ".tsv",
    "application/vnd.ms-excel.sheet.macroenabled.12": ".xlsm",
}

# images sent to the model: longest side capped (enough for small print on a load sheet), JPEG re-encoded
IMAGE_MAX_SIDE = 2000
MIN_IMAGE_SIDE = 120          # smaller than this is a logo / signature / tracking pixel, not a load document
MIN_IMAGE_AREA = 60_000
MAX_PDF_SCAN_PAGES = 5
MAX_IMAGES_PER_EMAIL = 8      # AI image reads per email (a scanned PDF page counts as one image)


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


def effective_filename(filename: str, mime_type: str) -> str:
    """Give an attachment a supported extension from its MIME type when its own name has none (e.g. a forwarded
    message named after its subject, or an inline image without a name)."""
    name = (filename or "").strip() or "attachment"
    if Path(name.lower()).suffix in SUPPORTED_EXT:
        return name
    ext = MIME_EXT.get((mime_type or "").split(";")[0].strip().lower())
    return name + ext if ext else name


def is_image(filename: str) -> bool:
    return Path((filename or "").lower()).suffix in IMAGE_EXT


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


def choose_body(text_plain: str, text_html: str) -> str:
    """The email body to analyse. Prefer the plain-text part, unless it is only a stub of the HTML part ("view this email
    in your browser", or a plain part missing the HTML load table): then the HTML converted to text is used."""
    plain = (text_plain or "").strip()
    if not text_html:
        return plain
    html = html_to_text(text_html)
    if not plain:
        return html
    if len(html) > len(plain) * 1.5 + 100:
        return html
    if "<table" in text_html.lower() and plain.count("|") < 2 and html.count("|") >= 2 and len(html) >= len(plain) * 0.9:
        return html  # the HTML has a table whose rows/columns the plain version flattened
    return plain


# ---------------- attachments ----------------
class UnsupportedAttachment(Exception):
    pass


class NeedsVision(Exception):
    """The attachment has no machine-readable text (an image or a scanned PDF); `images` are (mime, bytes) to transcribe."""

    def __init__(self, images: list[tuple[str, bytes]], reason: str):
        super().__init__(reason)
        self.images = images


class ImageTooSmall(Exception):
    """A logo, signature image or tracking pixel: not worth an AI call."""


def clean_text(text: str | None) -> str:
    """Text safe to store: PostgreSQL text cannot hold NUL bytes (a PDF or .doc with one used to fail the whole email)."""
    return (text or "").replace("\x00", "")


def extract_text(filename: str, data: bytes) -> str:
    return clean_text(_extract(filename, data))


def _extract(filename: str, data: bytes) -> str:
    ext = Path(filename.lower()).suffix
    if ext == ".pdf":
        return _pdf(data)
    if ext in (".xlsx", ".xlsm"):
        return _xlsx(data)
    if ext == ".xls":
        return _xls(data)
    if ext in (".csv", ".tsv"):
        return _csv(data)
    if ext == ".msg":
        return _msg(data)
    if ext in (".htm", ".html"):
        return _cap(html_to_text(_decode(data)))
    if ext == ".docx":
        return _docx(data)
    if ext == ".doc":
        return _doc(data)
    if ext == ".txt":
        return _cap(_decode(data))
    if ext == ".eml":
        return _eml(data)
    if ext in IMAGE_EXT:
        raise NeedsVision([prepare_image(data)], "image attachment")
    raise UnsupportedAttachment(f"unsupported attachment type {ext or '(none)'}")


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeError:
            continue
    return data.decode("latin-1")


# ---------------- images ----------------
_heif_ready = False


def _register_heif() -> None:
    """iPhone photos (.heic / .heif) open like any other image once the HEIF plugin is registered."""
    global _heif_ready
    if not _heif_ready:
        try:
            from pillow_heif import register_heif_opener
            register_heif_opener()
        except ImportError:  # plugin missing: HEIC photos then fail as unreadable images, others are unaffected
            pass
        _heif_ready = True


def prepare_image(data: bytes) -> tuple[str, bytes]:
    """Validate an image and re-encode it as a JPEG the AI providers all accept (first frame only, longest side capped)."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    _register_heif()
    try:
        img = Image.open(io.BytesIO(data))
        img.seek(0)
        img.load()
    except (UnidentifiedImageError, OSError, ValueError) as e:
        raise ValueError(f"image could not be opened: {e}") from e
    w, h = img.size
    if min(w, h) < MIN_IMAGE_SIDE or w * h < MIN_IMAGE_AREA:
        raise ImageTooSmall(f"image is only {w}x{h} pixels (logo or signature)")
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, "white")  # transparent screenshots otherwise turn black
        bg.paste(img, mask=img.split()[-1])
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")
    img.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return "image/jpeg", out.getvalue()


def _cap(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit("\n", 1)[0]  # whole rows only
    left = text[len(cut):].count("\n")
    return cut + f"\n[... file too long: {left} more line(s) not read ...]"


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
            images = _pdf_page_images(reader)
            if images:
                raise NeedsVision(images, "scanned PDF")
            raise ValueError("PDF has no extractable text and no readable page images; review it manually.")
    return _cap(text)


def _pdf_page_images(reader) -> list[tuple[str, bytes]]:
    """The scanned page images of a PDF without a text layer (first pages only), prepared for the AI model."""
    out = []
    for page in reader.pages[:MAX_PDF_SCAN_PAGES]:
        try:
            imgs = list(page.images)
        except Exception:
            continue
        # a scanned page is normally one full-page image; take the largest so logos / stamps are not sent separately
        best = None
        for im in imgs:
            try:
                size = im.image.size[0] * im.image.size[1]
            except Exception:
                continue
            if best is None or size > best[0]:
                best = (size, im)
        if best is None:
            continue
        buf = io.BytesIO()
        try:
            best[1].image.save(buf, "PNG")
            out.append(prepare_image(buf.getvalue()))
        except (ImageTooSmall, ValueError, OSError):
            continue
    return out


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
    """One line per row. Columns empty in every data row (system exports carry dozens: 'Orig Address 2', 'Hazmat'...)
    are left out, header included, so a long list still fits in what is read."""
    table = [["" if c is None else str(c).strip() for c in r] for r in rows]
    table = [r for r in table if any(r)]
    common = []
    if len(table) > 1:
        width = max(len(r) for r in table)
        col = lambda r, i: r[i] if i < len(r) else ""
        keep = [i for i in range(width) if any(col(r, i) for r in table[1:])]
        if len(table) > 3:  # the same value on every row ("USD", our own carrier name): said once, not on every row
            same = [i for i in keep if len({col(r, i) for r in table[1:]}) == 1 and col(table[0], i)]
            common = [f"{col(table[0], i)} = {col(table[1], i)}" for i in same]
            keep = [i for i in keep if i not in same]
        table = [[col(r, i) for i in keep] for r in table]
    head = [f"[Sheet: {sheet_name}]"] + ([f"All rows: {'; '.join(common)}"] if common else [])
    return "\n".join(head + [" | ".join(r) for r in table])


def _xlsx(data: bytes) -> str:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    return _cap("\n\n".join(_rows_to_text(ws.title, ws.iter_rows(values_only=True)) for ws in wb.worksheets), SHEET_MAX_CHARS)


def _xls(data: bytes) -> str:
    import xlrd
    wb = xlrd.open_workbook(file_contents=data)
    out = []
    for sh in wb.sheets():
        out.append(_rows_to_text(sh.name, (sh.row_values(i) for i in range(sh.nrows))))
    return _cap("\n\n".join(out), SHEET_MAX_CHARS)


def _csv(data: bytes) -> str:
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096])
    except csv.Error:
        dialect = csv.excel
    return _cap(_rows_to_text("csv", csv.reader(io.StringIO(text), dialect)), SHEET_MAX_CHARS)


def _docx(data: bytes) -> str:
    from docx import Document
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for t in doc.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return _cap("\n".join(parts))


# ---------------- legacy Word (.doc, Word 97-2003) ----------------
def _doc(data: bytes) -> str:
    """Text of a Word 97-2003 document, read through its piece table ([MS-DOC] FIB -> Clx -> PlcPcd)."""
    import olefile
    if not olefile.isOleFile(io.BytesIO(data)):
        raise ValueError("not a Word 97-2003 .doc file")
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        if not ole.exists("WordDocument"):
            raise ValueError("not a Word document (no WordDocument stream)")
        wd = ole.openstream("WordDocument").read()
        if len(wd) < 0x01AA or struct.unpack_from("<H", wd, 0)[0] != 0xA5EC:
            raise ValueError("unsupported .doc format (pre-Word 97 or damaged)")
        flags = struct.unpack_from("<H", wd, 0x0A)[0]
        if flags & 0x0100:
            raise ValueError("the .doc file is password protected")
        table_name = "1Table" if flags & 0x0200 else "0Table"
        if not ole.exists(table_name):
            raise ValueError("damaged .doc file (missing table stream)")
        table = ole.openstream(table_name).read()
        fc_clx, lcb_clx = struct.unpack_from("<II", wd, 0x01A2)
        text = _doc_piece_text(wd, table[fc_clx:fc_clx + lcb_clx])
    finally:
        ole.close()
    # Word control characters: paragraph \r, cell/row end \x07, page/section breaks, field markers
    text = text.replace("\x07\x07", "\n").replace("\r\x07", "\n").replace("\x07", " | ")  # cell end + row end = new row
    text = text.replace("\r", "\n").replace("\x0b", "\n").replace("\x0c", "\n")  # paragraph, line and page breaks
    text = re.sub(r"\x13[^\x14\x15]*\x14?", "", text).replace("\x15", "")  # field codes: keep the shown result only
    text = re.sub(r"[\x00-\x08\x0e-\x1f]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()
    if len(text) < 5:
        raise ValueError("the .doc file has no readable text")
    return _cap(text)


def _doc_piece_text(wd: bytes, clx: bytes) -> str:
    i = 0
    while i < len(clx) and clx[i] == 0x01:  # Prc entries (formatting) come first: skip them
        i += 3 + struct.unpack_from("<h", clx, i + 1)[0]
    if i >= len(clx) or clx[i] != 0x02:
        raise ValueError("damaged .doc file (no piece table)")
    lcb = struct.unpack_from("<I", clx, i + 1)[0]
    plc = clx[i + 5:i + 5 + lcb]
    n = (lcb - 4) // 12
    cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
    out = []
    for k in range(n):
        fc = struct.unpack_from("<I", plc, (n + 1) * 4 + k * 8 + 2)[0]
        count = cps[k + 1] - cps[k]
        if count <= 0:
            continue
        if fc & 0x40000000:  # compressed: one cp1252 byte per character
            start = (fc & ~0x40000000) // 2
            out.append(wd[start:start + count].decode("cp1252", errors="replace"))
        else:
            out.append(wd[fc:fc + 2 * count].decode("utf-16-le", errors="replace"))
        if sum(len(p) for p in out) > MAX_TEXT_CHARS:
            break
    return "".join(out)


# ---------------- Outlook message (.msg) ----------------
def _msg(data: bytes, depth: int = 0) -> str:
    """An Outlook .msg (an email dragged out of Outlook and attached): sender, subject, body and its text attachments.
    Read through the MAPI property streams of the OLE file ([MS-OXMSG])."""
    import olefile
    if not olefile.isOleFile(io.BytesIO(data)):
        raise ValueError("not an Outlook .msg file")
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        def prop(prefix: str, tag: str) -> str:
            for kind, enc in (("001F", "utf-16-le"), ("001E", "cp1252")):
                path = f"{prefix}__substg1.0_{tag}{kind}"
                if ole.exists(path):
                    return ole.openstream(path).read().decode(enc, errors="replace").rstrip("\x00")
            return ""

        def binary(path: str) -> bytes:
            return ole.openstream(path).read() if ole.exists(path) else b""
        sender = prop("", "0C1A") or prop("", "0042")
        addr = prop("", "0C1F") or prop("", "5D01")
        body = prop("", "1000")
        html = binary("__substg1.0_10130102")
        if html:
            body = choose_body(body, _decode(html))
        lines = [f"[Forwarded email] From: {sender} <{addr}>".replace(" <>", ""), f"Subject: {prop('', '0037')}", "", body]
        for entry in sorted({e[0] for e in ole.listdir() if e[0].startswith("__attach_version1.0_#")}):
            pre = entry + "/"
            name = prop(pre, "3707") or prop(pre, "3704") or "attachment"
            ext = Path(name.lower()).suffix
            payload = binary(pre + "__substg1.0_37010102")
            try:
                if ext not in TEXT_EXT or not payload or (ext == ".msg" and depth >= 2):
                    lines.append(f"\n[Attachment not read: {name}]")
                    continue
                text = _msg(payload, depth + 1) if ext == ".msg" else extract_text(name, payload)
            except Exception:  # one unreadable file must not lose the message itself
                lines.append(f"\n[Attachment not read: {name}]")
                continue
            lines.append(f"\n[Attachment: {name}]\n{text}")
    finally:
        ole.close()
    text = "\n".join(lines).strip()
    if len(text) < 20:
        raise ValueError("the .msg file has no readable text")
    return _cap(text)


# ---------------- forwarded email (.eml / message/rfc822) ----------------
def rfc822_bytes(part) -> bytes:
    """Raw bytes of an attached email (a message/rfc822 part). Standard forwards embed the message as 7bit/8bit, but some
    clients base64- or quoted-printable-encode it; Python then parses the still-encoded text as an empty message."""
    import base64
    import quopri
    cte = str(part.get("Content-Transfer-Encoding") or "").strip().lower()
    inner = part.get_payload(0) if part.is_multipart() else part.get_payload()
    if cte in ("base64", "quoted-printable"):
        enc = inner.get_payload() if hasattr(inner, "get_payload") and not inner.is_multipart() else str(inner)
        enc = enc if isinstance(enc, str) else str(enc)
        try:
            return base64.b64decode(enc) if cte == "base64" else quopri.decodestring(enc.encode())
        except Exception:
            pass
    return inner.as_bytes() if hasattr(inner, "as_bytes") else bytes(inner)


def _eml(data: bytes, depth: int = 0) -> str:
    """A forwarded / attached email: its headers, body, and the text of its own (non-image) attachments."""
    msg = email.message_from_bytes(data, policy=policy.default)
    lines = [f"[Forwarded email] From: {msg.get('From', '')}", f"Subject: {msg.get('Subject', '')}", f"Date: {msg.get('Date', '')}", ""]

    def body(kind):
        try:
            part = msg.get_body(preferencelist=(kind,))
            return part.get_content() if part is not None else ""
        except Exception:
            return ""
    lines.append(choose_body(body("plain"), body("html")))
    for part in msg.iter_attachments():
        name = effective_filename(part.get_filename() or "", part.get_content_type())
        ext = Path(name.lower()).suffix
        try:
            if part.get_content_type() == "message/rfc822":
                if depth >= 2:
                    continue
                text = _eml(rfc822_bytes(part), depth + 1)
            elif ext in TEXT_EXT and ext != ".eml":
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                text = extract_text(name, payload)
            else:
                lines.append(f"\n[Attachment not read: {name}]")
                continue
        except Exception:  # an unreadable nested file must not lose the forwarded email itself
            lines.append(f"\n[Attachment not read: {name}]")
            continue
        lines.append(f"\n[Attachment: {name}]\n{text}")
    return _cap("\n".join(lines).strip())
