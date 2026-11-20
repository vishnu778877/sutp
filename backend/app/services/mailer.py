"""Optional SMTP notification emails (best effort, never blocks the pipeline)."""
import logging
import smtplib
import threading
from email.message import EmailMessage
from ..config import get_settings

log = logging.getLogger(__name__)


def _send(recipients: list[str], subject: str, body: str) -> None:
    s = get_settings()
    if not (s.smtp_host and recipients):
        return
    try:
        msg = EmailMessage()
        msg["From"] = s.smtp_from or s.smtp_user
        msg["To"] = ", ".join(recipients)
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as smtp:
            smtp.starttls()
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
    except Exception as e:  # pragma: no cover
        log.warning("notification email failed: %s", e)


def send_email_async(recipients, subject, body):
    threading.Thread(target=_send, args=(recipients, subject, body), daemon=True).start()
