"""Deterministic checks that run next to the AI classifier, so a mistaken classification cannot turn these emails into loads:

* carrier replies: carriers / dispatchers answering a load WE posted on a load board ("Is this load available? MC 1238363
  ... From load posted on DAT", "driver empty in Jax"). They contain a full route, so the AI easily mistakes them for loads.
* internal email: our own staff coordinating loads (rate cons, delivery appointments, replies to carriers). Only a forward of
  a customer's load or an explicit request to post creates a load.

"Our company" comes from the organization's rules (company_profile: name, MC number, email domains)."""
import re

_QUOTE_START = re.compile(
    r"^\s*(On .{0,200}wrote:|-{2,}\s*Original Message\s*-{2,}|-{2,}\s*Forwarded message\s*-{2,}|From:\s.+|Sent from my \w+)",
    re.I | re.M)

_CARRIER_PHRASES = [
    r"\b(load|post(ing)?)\s+(you\s+)?(posted|listed|have)\s+on\s+(dat|truck\s?stop|123\s?load\s?board|the\s+load\s?board|load\s?board)",
    r"\bfrom\s+(your\s+)?(load|post(ing)?)\s+(posted\s+)?on\s+(dat|truck\s?stop|123\s?load\s?board|load\s?board)",
    r"\bis\s+(this|the|that|your)\s+load\s+(still\s+)?(available|open|covered|booked|taken)",
    r"\b(still|is\s+it)\s+available\s*\?",
    r"\b(can|could)\s+(you|we|i)\s+(tell\s+me\s+about|get|book|take|haul|cover|do)\s+(this|the|that|your)\s+load",
    r"\b(interested\s+in|inquir\w*\s+(about|on|for)|asking\s+about)\s+(your|this|the|that)\s+load",
    r"\bload\s+inquiry\b",
    r"\b(driver|truck)\s+(is\s+)?(empty|available|ready|unloaded|unloading)\s+(in|at|near|around|by|tomorrow|today|now)\b",
    r"\b(my|our)\s+(truck|driver)s?\s+(is|are|will\s+be)\s+(empty|available|ready|in|near)\b",
    r"\bwhat(\'s|\s+is)\s+the\s+(rate|pay|best\s+rate)\s+(on|for)\s+(this|the|that|your)\s+load",
    r"\bhow\s+much\s+(does\s+)?(it|this\s+load|the\s+load)\s+pay",
]
_CARRIER_RE = re.compile("|".join(f"(?:{p})" for p in _CARRIER_PHRASES), re.I)
_POST_REQUEST = re.compile(r"\b(please|pls|plz|kindly|can\s+you|could\s+you)\s+(re-?)?post\b|\bpost\s+(this|these|the|it|them)\b"
                           r"|\b(need|want)\s+(this|these|it|them)\s+posted\b|\bpost\s+load\b", re.I)
_FORWARD = re.compile(r"^\s*(fw|fwd)\s*:", re.I)
_CARRIER_ID = re.compile(r"^\s*(us\s*)?(mc|dot|usdot|mc\s*/\s*dot)\b\s*(number|no\.?|num)?\s*[#:.\-]?\s*\d{4,8}\s*$", re.I)
_DOMAIN = re.compile(r"@([\w.-]+)")


def newest_part(body: str) -> str:
    """The text the sender just wrote, without the quoted earlier messages of the thread."""
    m = _QUOTE_START.search(body or "")
    return (body[:m.start()] if m else body or "").strip()


def sender_domain(sender: str) -> str:
    m = _DOMAIN.search(sender or "")
    return m.group(1).lower().rstrip(".>") if m else ""


def our_domains(profile: dict | None) -> set[str]:
    return {d.strip().lower().lstrip("@") for d in (profile or {}).get("email_domains") or [] if d and d.strip()}


def is_internal(sender: str, profile: dict | None) -> bool:
    d, ours = sender_domain(sender), our_domains(profile)
    return bool(d) and any(d == o or d.endswith("." + o) for o in ours)


def carrier_reply_reason(subject: str, body: str) -> str | None:
    """A phrase showing the sender is a carrier asking about / answering a load we posted; None when there is none."""
    m = _CARRIER_RE.search(f"{subject}\n{newest_part(body)}")
    return " ".join(m.group(0).split())[:80] if m else None


LIST_FILE_EXT = (".xlsx", ".xlsm", ".xls", ".csv", ".tsv")


def has_list_file(attachment_names: list[str] | None) -> bool:
    return any(str(n or "").lower().endswith(LIST_FILE_EXT) for n in attachment_names or [])


def internal_wants_posting(subject: str, body: str, attachment_names: list[str] | None = None) -> bool:
    """Our own staff forwarding a customer's load, explicitly asking for a load to be posted, or sending a load list as a
    spreadsheet (staff do not mail spreadsheets to the load inbox to chat: "list" + an .xlsx means "post these")."""
    if any(str(n or "").lower().endswith(LIST_FILE_EXT) for n in attachment_names or []):
        return True
    return bool(_FORWARD.search(subject or "")) or bool(_POST_REQUEST.search(f"{subject}\n{newest_part(body)}"))


def looks_like_carrier_id(value) -> bool:
    """'MC 1238363', 'MC#1094199', 'DOT 3456789': a carrier's authority number, never a customer load reference."""
    return bool(value) and bool(_CARRIER_ID.match(str(value)))


def company_context(profile: dict | None) -> str:
    """Who 'we' are, for the classifier prompt."""
    p = profile or {}
    name, mc, doms = (p.get("name") or "").strip(), str(p.get("mc_number") or "").strip(), sorted(our_domains(p))
    if not (name or mc or doms):
        return ""
    who = name or "this brokerage"
    parts = [f"ABOUT US: this mailbox belongs to {who}" + (f" (MC {mc})" if mc else "") + ", a freight broker."]
    if doms:
        parts.append("Senders @" + ", @".join(doms) + " are OUR OWN STAFF: their emails (rate confirmations, appointments, "
                     "replies to carriers, coordination of loads already booked) are GENERAL_FREIGHT_COMMUNICATION, unless they "
                     "forward a customer's load, explicitly ask for a load to be posted, or send a load list as a "
                     "spreadsheet (.xlsx/.xls/.csv) - a spreadsheet of lanes from our staff is MULTIPLE_LOADS.")
    parts.append("We post loads on load boards (DAT, Truckstop). Carriers and dispatchers who reply to or ask about a load WE "
                 "posted (\"is this load available\", \"from load posted on DAT\", their MC number, \"driver empty in ...\", "
                 "rate questions, tarps/equipment questions) are CARRIER_RESPONSE, never NEW_LOAD or LOAD_UPDATE, even when "
                 "they repeat the route.")
    return "\n".join(parts)
