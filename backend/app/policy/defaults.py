"""Default Posting Policy (stored per organization inside the automation rules, key "policy").

Baseline when the policy is ON, before any rule: the public posting withholds every private item (delivery date, street
addresses, contacts, company names, references, email notes, rate notes) and carriers see the customer rate unchanged.
Rules then change that, top to bottom. The two starting rules below are ordinary rules: edit, reorder or delete them."""

POLICY_DEFAULTS = {
    "enabled": False,  # master switch: off = the application behaves exactly as before the module existed
    "rules": [
        {"id": "default-rate", "name": "Carrier rate: customer rate minus 5%", "enabled": True, "customer_ids": [],
         "conditions": [], "ai_condition": None, "stop": False,
         "actions": [{"type": "rate", "op": "minus_pct", "value": 5.0},
                     {"type": "rate_round", "mode": "down", "to": 1.0}]},
        {"id": "default-same-day", "name": "Same-day pickup when the email gives no date (choose the customers)",
         "enabled": False, "customer_ids": [], "ai_condition": None, "stop": False,
         "conditions": [{"field": "pickup_date", "op": "is_empty", "value": None},
                        {"field": "email_received_day", "op": "equals", "value": "weekday"},
                        {"field": "email_received_time", "op": "lte", "value": "14:00"}],
         "actions": [{"type": "fill", "field": "pickup_date", "value": "same_day"}]},
    ],
}
