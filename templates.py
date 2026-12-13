"""
templates.py
============

Outreach template library.  Nine templates total: three archetypes
(probate, pre_foreclosure, general) × three channels (email, mail, call).

No LLM personalization in v1 — if the operator wants to tweak a draft,
they edit it directly in the compose screen.  Manual send, always.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Optional


TEMPLATES = {
    ('probate', 'email'): {
        "id": "probate_email_v2",
        "subject": 'The house on {street_name}',
        "body": "Hey {owner_first_name},\n\nI'm {sender_name} with {business_name}. I came across {property_address} and wondered if it's been left on your plate to figure out.\n\nI'm not an agent. I connect owners with cash buyers and make a fee when it works out.\n\nIf you're curious, reply here or call or text me at {sender_phone}.\n\n{sender_name}\n{business_name}\ndahlgrensrealestate.com",
    },
    ('probate', 'mail'): {
        "id": "probate_mail_v2",
        "subject": None,
        "body": "Hey {owner_first_name}!\n\nI'm {sender_name} with {business_name}. I came across {property_address} and wondered if it's been left on your plate to figure out.\n\nI'm not an agent. I connect owners with cash buyers and make a fee when it works out.\n\nNo pressure at all. Call or text me at {sender_phone}, or tell me about the house at dahlgrensrealestate.com.\n\n{sender_name}\n{business_name}",
    },
    ('probate', 'call'): {
        "id": "probate_call_v2",
        "subject": None,
        "body": "OPENER:\nHi, is this {owner_first_name}? This is {sender_name} with {business_name}. I'm calling about {street_name}. Got a minute?\n\nSAY UP FRONT:\nJust so you know up front, I'm not the end buyer or an agent. I get a house under contract, pass that contract to a cash buyer and make a fee for doing it.\n\nQUESTIONS:\n  1. Are you thinking keep, rent or sell?\n  2. When was anyone last out there?\n  3. Anyone living in it?\n  4. What shape is it in?\n  5. Any back taxes or liens?\n\nDO NOT:\n  * Say you're the buyer or an agent.\n  * Promise a price before comps and condition.\n  * Push. A no is a no.\n\nCLOSE:\nI'll look at the numbers and get back to you {tomorrow_day}.",
    },
    ('pre_foreclosure', 'email'): {
        "id": "pre_foreclosure_email_v2",
        "subject": 'About {property_address}',
        "body": "Hey {owner_first_name},\n\nI'm {sender_name} with {business_name}. I'm reaching out about {property_address}. If money or timing is getting tight on it, selling might be one option.\n\nI'm not an agent. I connect owners with cash buyers and make a fee when it works out.\n\nA lawyer or a free HUD approved housing counselor can walk you through your other options too.\n\nIf you're curious, reply here or call or text me at {sender_phone}.\n\n{sender_name}\n{business_name}\ndahlgrensrealestate.com",
    },
    ('pre_foreclosure', 'mail'): {
        "id": "pre_foreclosure_mail_v2",
        "subject": None,
        "body": "Hey {owner_first_name}!\n\nI'm {sender_name} with {business_name}. I'm reaching out about {property_address}. If money or timing is getting tight on it, selling might be one option.\n\nI'm not an agent. I connect owners with cash buyers and make a fee when it works out.\n\nA lawyer or a free HUD approved housing counselor can walk you through your other options too.\n\nNo pressure at all. Call or text me at {sender_phone}, or tell me about the house at dahlgrensrealestate.com.\n\n{sender_name}\n{business_name}",
    },
    ('pre_foreclosure', 'call'): {
        "id": "pre_foreclosure_call_v2",
        "subject": None,
        "body": "OPENER:\nHi, is this {owner_first_name}? This is {sender_name} with {business_name}. I'm calling about {street_name}. Got a minute?\n\nSAY UP FRONT:\nJust so you know up front, I'm not the end buyer or an agent. I get a house under contract, pass that contract to a cash buyer and make a fee for doing it.\n\nQUESTIONS:\n  1. Is there a date from the lender or county?\n  2. Are you living there?\n  3. What shape is it in?\n  4. Any other liens or back taxes?\n  5. What would you need out of it?\n\nDO NOT:\n  * Say you're the buyer or an agent.\n  * Promise a price before comps and condition.\n  * Push. A no is a no.\n\nCLOSE:\nI'll look at the numbers and get back to you {tomorrow_day}.",
    },
    ('general', 'email'): {
        "id": "general_email_v2",
        "subject": 'Your house on {street_name}',
        "body": "Hey {owner_first_name},\n\nI'm {sender_name} with {business_name}. Is your place on {street_name} something you've thought about selling?\n\nI'm not an agent. I connect owners with cash buyers and make a fee when it works out.\n\nIf you're curious, reply here or call or text me at {sender_phone}.\n\n{sender_name}\n{business_name}\ndahlgrensrealestate.com",
    },
    ('general', 'mail'): {
        "id": "general_mail_v2",
        "subject": None,
        "body": "Hey {owner_first_name}!\n\nI'm {sender_name} with {business_name}. Is your place on {street_name} something you've thought about selling?\n\nI'm not an agent. I connect owners with cash buyers and make a fee when it works out.\n\nNo pressure at all. Call or text me at {sender_phone}, or tell me about the house at dahlgrensrealestate.com.\n\n{sender_name}\n{business_name}",
    },
    ('general', 'call'): {
        "id": "general_call_v2",
        "subject": None,
        "body": "OPENER:\nHi, is this {owner_first_name}? This is {sender_name} with {business_name}. I'm calling about {street_name}. Got a minute?\n\nSAY UP FRONT:\nJust so you know up front, I'm not the end buyer or an agent. I get a house under contract, pass that contract to a cash buyer and make a fee for doing it.\n\nQUESTIONS:\n  1. How long have you had it?\n  2. Anyone living there?\n  3. What shape is it in?\n  4. Ever thought about selling?\n  5. What number would make it worth it?\n\nDO NOT:\n  * Say you're the buyer or an agent.\n  * Promise a price before comps and condition.\n  * Push. A no is a no.\n\nCLOSE:\nI'll look at the numbers and get back to you {tomorrow_day}.",
    },
}


# ---------------------------------------------------------------------------
# Compliance footers
# ---------------------------------------------------------------------------

def _email_footer(business_name: str, business_address: str) -> str:
    return (f"\n\n{business_name}\n{business_address}\n"
            f"To stop receiving emails from us, reply UNSUBSCRIBE.")


def _mail_footer(business_name: str, business_address: str) -> str:
    return (f"\n\n{business_name}\n{business_address}\n"
            f"This is a solicitation for business. To opt out of future "
            f"mailings, return this letter with OPT OUT on the front.")


# ---------------------------------------------------------------------------
# Compose
# ---------------------------------------------------------------------------

def compose(lead: dict, *, archetype: str, channel: str,
            sender_name: str, sender_phone: str,
            business_name: str, business_address: str) -> dict:
    """
    Render a template for a given lead + archetype + channel.
    Falls back to "general" if archetype not found.
    Returns {template_id, subject, body, warnings}.
    """
    assert channel in ("email", "mail", "call")

    tpl = TEMPLATES.get((archetype, channel)) or TEMPLATES[("general", channel)]

    vars_ = _build_vars(lead, sender_name=sender_name,
                        sender_phone=sender_phone,
                        business_name=business_name)

    body, missing_body = _render(tpl["body"], vars_)
    subject, missing_subj = (_render(tpl["subject"], vars_)
                             if tpl["subject"] else (None, []))

    if channel == "email":
        body += _email_footer(business_name, business_address)
    elif channel == "mail":
        body += _mail_footer(business_name, business_address)

    missing = sorted(set(missing_body + missing_subj))
    warnings = []
    if missing:
        warnings.append(f"unfilled placeholders: {', '.join(missing)}")
    if channel == "email" and not subject:
        warnings.append("no subject line")

    return {
        "template_id": tpl["id"],
        "subject": subject,
        "body": body,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------

def _build_vars(lead: dict, *, sender_name: str, sender_phone: str,
                business_name: str) -> dict:
    owner_name = lead.get("owner_name") or ""
    first = owner_name.split()[0] if owner_name else "there"
    addr = lead.get("property_address") or ""
    street = _street_name(addr)
    yrs = lead.get("years_owned")
    return {
        "owner_first_name": first,
        "owner_full_name": owner_name,
        "property_address": addr or "(address)",
        "street_name": street or "(street)",
        "years_owned": yrs if yrs else "many",
        "sender_name": sender_name,
        "sender_phone": sender_phone,
        "business_name": business_name,
        "tomorrow_day": (datetime.now() + timedelta(days=1)).strftime("%A"),
    }


def _render(s: str, vars_: dict) -> tuple[str, list[str]]:
    missing = []
    out = s
    for m in re.findall(r"\{(\w+)\}", s):
        v = vars_.get(m)
        if v in (None, ""):
            missing.append(m)
        else:
            out = out.replace("{" + m + "}", str(v))
    return out, missing


def _street_name(address: str) -> str:
    if not address:
        return ""
    first = address.split(",")[0].strip()
    parts = first.split()
    if len(parts) >= 3 and parts[0].isdigit():
        return " ".join(parts[1:])
    return first


# ---------------------------------------------------------------------------
# Smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    lead = {
        "owner_name": "Jane Doe",
        "property_address": "1234 Elm St, Memphis, TN 38127",
        "years_owned": 27,
    }
    d = compose(lead, archetype="probate", channel="email",
                sender_name="Alex Chen",
                sender_phone="(901) 555-0199",
                business_name="Midsouth Home Partners LLC",
                business_address="123 Main St, Memphis, TN 38103")
    print(f"template: {d['template_id']}")
    print(f"subject:  {d['subject']}")
    print("---")
    print(d["body"])
