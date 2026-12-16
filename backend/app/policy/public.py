"""Policy step 2, every time the Truckstop payload is built: turn our internal load into the PUBLIC posting.

Our database always keeps the customer's own values. This runs on every payload built from them (first post, update,
repost, retry), so the carrier rate is always recomputed from the customer rate by the matching rules, in order.

Baseline: every private item is withheld (delivery date, street addresses, contacts, company names, customer/PO
references, email notes, rate notes). 'public' actions of matching rules show or hide items; 'note' actions add carrier
notes. All free text that goes out is scrubbed of e-mail addresses, phone numbers, links, money amounts and the
customer's names."""
import copy
import re
from . import engine

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.I)
_PHONE = re.compile(r"(?<!\w)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?:\s*(?:x|ext\.?)\s*\d{1,5})?(?!\w)", re.I)
_MONEY = re.compile(r"(?:(?:US)?\$|USD\s?)\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:k|/mi(?:le)?|per mile|all[- ]in|flat))?"
                    r"|\b\d[\d,]*(?:\.\d+)?\s?(?:usd|dollars)\b", re.I)
_RATE_SENTENCE = re.compile(r"[^.\n;]*\b(?:rate|pays?|paying|budget|target|margin|invoice)\b[^.\n;]*\$[^.\n;]*[.;]?", re.I)


def scrub(text: str | None, terms: list[str]) -> tuple[str, list[str]]:
    """Returns (cleaned text, what kinds of things were removed)."""
    if not text:
        return "", []
    s, removed = str(text), []
    for name, rx, repl in (("rate mention", _RATE_SENTENCE, " "), ("e-mail address", _EMAIL, ""), ("link", _URL, ""),
                           ("phone number", _PHONE, ""), ("money amount", _MONEY, "")):
        s2 = rx.sub(repl, s)
        if s2 != s:
            removed.append(name)
            s = s2
    for t in terms:
        s2 = re.sub(rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])", "", s, flags=re.I)
        if s2 != s:
            removed.append("customer name")
            s = s2
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\(\s*\)|\[\s*\]", "", s)
    s = "\n".join(line.strip(" ,;:-") for line in s.splitlines())
    s = re.sub(r"\n{2,}", "\n", s).strip()
    return s, sorted(set(removed))


def to_public(payload: dict, flat: dict, matched: list[dict], *, terms: list[str], carrier_notes: str | None = None,
              margin_pct: float | None = None, without_rate: bool = False, customer: str = "customer"
              ) -> tuple[dict, list[str]]:
    """Returns (public payload, plain-English list of what changed). Never mutates the input.
    without_rate: the customer's loads are bids / RFQs, posted with no rate (the customer rate stays in our records)."""
    p, changes = copy.deepcopy(payload), []
    show, rule_notes = engine.public_state(matched)

    rate = (p.get("rateAttributes") or {}).get("postedAllInRate") or {}
    if without_rate:
        if p.pop("rateAttributes", None) is not None:
            changes.append(f"Rate: not posted ({customer} loads are posted without a rate: bids / RFQs)")
    elif rate.get("amount") is not None:
        cust = float(rate["amount"])
        new, steps = engine.carrier_rate(cust, matched, margin_pct, customer)
        rate["amount"] = new
        if steps:
            changes.append(f"Rate: customer ${cust:,.2f} -> carrier ${new:,.2f} (" + "; ".join(steps) + ")")

    removed = set()
    for st in p.get("loadStops", []):
        if not show["contacts"]:
            for k in ("contactName", "contactPhone"):
                if st.pop(k, None) is not None:
                    removed.add("contacts")
        if not show["references"] and st.pop("referenceNumbers", None) is not None:
            removed.add("stop reference numbers")
        loc = st.get("location") or {}
        if not show["company_names"] and loc.pop("locationName", None) is not None:
            removed.add("facility / company names")
        if not show["street_address"]:
            for k in ("streetAddress1", "streetAddress2"):
                if loc.pop(k, None) is not None:
                    removed.add("street address")
        if st.get("sequence", 1) > 1 and not show["delivery_date"]:
            if st.pop("earlyDateTime", None) is not None:
                removed.add("delivery date")
            st.pop("lateDateTime", None)
    if not show["references"]:
        for k in ("loadReferenceNumbers", "LoadLabel"):
            if p.pop(k, None) is not None:
                removed.add("customer reference number")
    if not show["rate_notes"] and p.pop("tenderNotes", None) is not None:
        removed.add("rate notes")
    elif p.get("tenderNotes"):
        cleaned = scrub(p["tenderNotes"], terms)[0]
        if cleaned:
            p["tenderNotes"] = cleaned
        else:
            p.pop("tenderNotes")

    parts, scrubbed = [], set()
    trucks = flat.get("truck_quantity")
    if trucks and trucks > 1:
        parts.append(f"Trucks needed: {trucks}")
    com = scrub(flat.get("commodity"), terms)[0]
    if com:
        parts.append(f"Commodity: {com}")
    if show["email_notes"]:
        for k in ("load_notes", "special_instructions"):
            t, r = scrub(flat.get(k), terms)
            scrubbed.update(r)
            if t:
                parts.append(t)
    elif flat.get("load_notes") or flat.get("special_instructions"):
        removed.add("notes copied from the customer's email")
    for extra in ([carrier_notes] if carrier_notes else []) + rule_notes:
        t, r = scrub(extra, terms)
        scrubbed.update(r)
        if t and t not in parts:
            parts.append(t)
    note = "\n".join(parts)[:1000]
    if note:
        p["note"] = note
    else:
        p.pop("note", None)
    eq = p.get("equipmentAttributes") or {}
    if eq.get("otherEquipmentNeeds"):
        t, r = scrub(eq["otherEquipmentNeeds"], terms)
        scrubbed.update(r)
        if t:
            eq["otherEquipmentNeeds"] = t
        else:
            eq.pop("otherEquipmentNeeds")
    if removed:
        changes.append("Not sent to carriers: " + ", ".join(sorted(removed)))
    if scrubbed:
        changes.append("Removed from public notes: " + ", ".join(sorted(scrubbed)))
    return p, changes
