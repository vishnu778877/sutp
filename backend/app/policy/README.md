# Posting Policy module

The business rules for what is posted to carriers. The **rules are data**: an ordered list that Operations edit in the
app (**Posting Policy** page), each one written by hand or with **Build with AI**. This folder is the engine that runs
them. With the module switched **off** the application behaves exactly as it did before.

```
Email → AI extraction → [1. customer + fill] → validation → payload → [2. rate / public / block] → [3. review / warning / AI] → Truckstop
```

## How a rule works

**For** all customers or chosen customers, **when** every condition matches (and, optionally, the AI judges a
plain-English condition true), **then** run the actions in order. Rules run **top to bottom**; every matching rule
applies, so rate adjustments add up in order. **Stop here** on a rule means later rules are not applied to that load.

| Conditions | Any load field (equipment, states, cities, weight, rate, commodity, dates, notes …) with *is, is not, is one of, contains, greater/less than, is empty* — plus email text, sender, the time and the day the email arrived. |
|---|---|
| **AI condition** | A plain-English question the AI answers per load (e.g. *"the email mentions hazmat in any wording"*). Such a rule can only send to review or warn — the AI judges, it never changes anything. |

| Action | What it does | When |
|---|---|---|
| Carrier rate | − % · + % · − $ · + $ · set to $ · at least $ · at most $ | every time the posting is built |
| Round | down / up / nearest, to $1, $5, $10 … | every time the posting is built |
| Fill if empty | any field; dates = same day / next business day / a date | right after extraction |
| Show / hide | delivery date, street address, contacts, company names, references, email notes, rate notes | every time the posting is built |
| Carrier note | adds text to the public posting (scrubbed) | every time the posting is built |
| Review | stops automatic posting until a person approves | before automatic posting |
| Warning | highlights, still posts | before automatic posting |
| Block | stops posting even after a person approves | every validation |

## Guarantees

1. **Carrier rate** — always recomputed from the stored customer rate, by the matching rules in order, every time a
   posting is built (first post, update, repost, retry). An adjustment can never be applied twice. The customer rate is
   never sent.
2. **No guessing** — the email's own values always win; profile defaults and *fill* rules only fill fields the email
   left empty, never a value the AI saw but could not read (that goes to review).
3. **Confidentiality baseline** — with the policy on, every private item is withheld unless a rule shows it, and all
   free text that goes out is scrubbed of e-mail addresses, phone numbers, links, money amounts and customer names.
4. **Customer database** — **Customers** page: recognition (sender address → domain → name in a forwarded email, only
   if exactly one customer is named), default equipment / requirements / commodity, internal instructions, carrier notes.
5. **Audit** — every rule, customer and on/off change is logged (who, when, before → after); every load records which
   rules applied and every value the policy filled.
6. **Safe failure** — if the AI cannot judge an AI condition, the load goes to a person, never posted unchecked.

## Starting rules (ordinary rules — edit, reorder or delete)

1. *Carrier rate: customer rate minus 5%* — all customers: rate − 5 %, round down to $1.
2. *Same-day pickup when the email gives no date* — **off** until you choose the customers (e.g. Pinecrest, BIRCH, Northwind
   Steel): when the pickup date is empty and the email arrived on a weekday at or before 14:00 → pickup date = same day.

## Build with AI and Test

Type what you want (*"Northwind Steel: take 3% instead of 5% and never below $800"*). The AI fills in the rule form
and says what it will do and anything you should decide. **Test** shows, for recent real loads, whether the rule matches
and the carrier rate / public posting / review result before and after. Nothing is saved or posted until you press Save.
