"""Link a website location to the CRM accounts at the same place.

Rule one: the ADDRESS is the key. A name alone never makes a match, because
operators reuse names ("Amberly Manor" exists in two states).
"""
import config
from normalize import (is_po_box, name_similarity, norm_city, norm_phone, norm_state, norm_street, norm_zip,
                       zip_is_swapped)


def signals_for(location, account, contacts):
    """Every piece of evidence for one location/account pair, in plain values."""
    same_state = norm_state(account["billing_state"]) == norm_state(location["state"])
    if is_po_box(account["billing_street"]):
        street = "po_box"
    elif same_state and norm_street(account["billing_street"]) == norm_street(location["street"]):
        street = "same"
    else:
        street = "different"

    if norm_zip(account["billing_zip"]) == norm_zip(location["zip"]):
        zip_code = "same"
    elif zip_is_swapped(account["billing_zip"], location["zip"]):
        zip_code = "swapped_digits"
    else:
        zip_code = "different"

    admin = location["administrator"].strip().lower()
    return {
        "street": street,
        "zip": zip_code,
        "city": same_state and norm_city(account["billing_city"]) == norm_city(location["city"]),
        "phone": bool(norm_phone(location["phone"])) and norm_phone(location["phone"]) == norm_phone(account["phone"]),
        "administrator": bool(admin) and any(c["name"].strip().lower() == admin for c in contacts),
        "name_similarity": name_similarity(location["name"], account["name"]),
    }


def is_same_place(signals):
    """The match rule. Returns a plain reason, or None for no match."""
    if signals["street"] == "same" and (signals["zip"] != "different" or signals["city"]):
        return "Same street address"
    # A PO Box is a billing address, so the street cannot confirm. Ask for two other proofs.
    if (signals["street"] == "po_box" and signals["city"]
            and (signals["phone"] or signals["administrator"])
            and signals["name_similarity"] >= config.PO_BOX_NAME_SIMILARITY):
        return "CRM holds a PO Box; matched on city plus phone or administrator plus name"
    return None


def find_matches(location, accounts, contacts_by_account):
    """Returns (matches, lookalikes).

    matches: accounts at this location, each with its signals and the match reason.
    lookalikes: accounts we looked at and rejected, with the reason. Shown as evidence.
    """
    matches, lookalikes = [], []
    for account in accounts:
        if not account["billing_street"]:          # parent company rows carry no address
            continue
        signals = signals_for(location, account, contacts_by_account.get(account["account_id"], []))
        reason = is_same_place(signals)
        if reason:
            matches.append({"account": account, "signals": signals, "reason": reason})
        elif signals["name_similarity"] >= config.LOOKALIKE_NAME_SIMILARITY:
            lookalikes.append({"account": account, "signals": signals,
                               "why_rejected": "Similar name, different address. Not the same facility."})
        elif signals["city"]:
            lookalikes.append({"account": account, "signals": signals,
                               "why_rejected": "Same city, different street address."})
    return matches, lookalikes
