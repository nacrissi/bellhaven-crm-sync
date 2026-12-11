"""Turn matches into proposals a reviewer can approve or reject.

This module only READS. It returns plain dicts. Nothing here can write to the CRM.

Proposal types
  UPDATE        fix fields on the matched account (see FIX_FIELDS in config.py)
  REPARENT      move the matched account under the Bellhaven parent (plus any field fixes)
  CHOW_CREATE   billing hold: create a new account under the right parent, point the old one at it
  CHOW_LINK     billing hold: the right account already exists, point the old one at it
  CREATE        the location has no CRM account yet
  DUPLICATE     a losing copy: set duplicate_of_account, mark Inactive
  NEEDS_REVIEW  a person must look: gone from the website with no successor, or an address two locations share
"""
import hashlib
import json

import config
import sop
from match import find_matches
from normalize import address_key, norm_name, norm_phone, norm_zip


# ---------- small helpers ----------

def make(kind, title, target, changes, reason, confidence, evidence, identity, location=None, extra=None):
    """One proposal. `identity` is what makes it THIS decision: the fingerprint is built from it,
    so the same decision is never asked twice, however the wording or the evidence changes."""
    raw = json.dumps([kind, identity], sort_keys=True)
    return {
        "type": kind, "title": title, "target_account_id": target, "changes": changes,
        "reason": reason, "confidence": confidence, "evidence": evidence,
        "site_slug": location["slug"] if location else None, "extra": extra or {},
        "fingerprint": hashlib.sha1(raw.encode()).hexdigest()[:16],
    }


def change(account, field, new_value):
    return {field: {"from": account.get(field), "to": new_value}}


def with_note(account, changes, text):
    """Add a dated note to a set of changes, keeping any note already on the account.
    'append' is the new line alone: at write time it is added to whatever note the account holds by then."""
    changes.update(change(account, "note", f"{account['note']}\n{text}".strip() if account.get("note") else text))
    changes["note"]["append"] = text
    return changes


def is_resolved_old_record(account):
    """Already handled: it points at its replacement."""
    return bool(account["duplicate_of_account"] or account["chow_current_account"])


def place(record):
    """Address key for a website location or a CRM account."""
    if "billing_street" in record:
        return address_key(record["billing_street"], record["billing_state"], record["billing_zip"])
    return address_key(record["street"], record["state"], record["zip"])


def site_values(location):
    """What the website says each CRM field should be."""
    return {
        "name": location["name"],
        "billing_street": location["street"],
        "billing_city": location["city"],
        "billing_state": location["state"],
        "billing_zip": location["zip"],
        "care_type": config.CARE_MAP[location["care"][0]] if location["care"] else "",
        "phone": location["phone"],
    }


def agrees(field, account, location):
    """Does the CRM value already agree with the website for this field?"""
    if field == "billing_zip":
        return norm_zip(account[field]) == norm_zip(location["zip"])
    if field == "phone":
        return not location["phone"] or norm_phone(account[field]) == norm_phone(location["phone"])
    if field == "care_type":      # the site can list two offerings; the CRM holds one
        return not location["care"] or account[field] in [config.CARE_MAP[c] for c in location["care"]]
    return account[field].strip() == site_values(location)[field]


def field_fixes(location, account):
    """Differences worth fixing, for the fields listed in config.FIX_FIELDS.
    Street formatting (Rd vs Road) is never a fix. A matched account that is not Active is reactivated."""
    changes = {}
    for field in config.FIX_FIELDS:
        if not agrees(field, account, location):
            changes.update(change(account, field, site_values(location)[field]))
    if account["status"] != "Active":
        changes.update(change(account, "status", "Active"))
    return changes


def evidence_for(location, match=None, lookalikes=(), **more):
    evidence = {"site": location, "lookalikes": [
        {"account": l["account"], "why_rejected": l["why_rejected"], "signals": l["signals"]} for l in lookalikes]}
    if match:
        evidence.update(account=match["account"], signals=match["signals"], match_reason=match["reason"])
    evidence.update(more)
    return evidence


# ---------- which copy survives when several accounts sit at one address ----------
# Checked top to bottom; the first rule that separates two copies decides.
# Each label completes the sentence "this copy survives because it ...".
# To add or reorder a rule, edit this one list. Rules marked weak=True are tie-breaks:
# when one of them decides, the cards say so and drop to medium confidence.

def survivor_rules(bellhaven_id, contacts_by_account):
    def prior_owner_recency(match):
        parent = (match["account"]["parent_name"] or "").lower()
        for position, owner in enumerate(config.PRIOR_OWNERS):
            if owner.lower() in parent:
                return len(config.PRIOR_OWNERS) - position
        return 0

    # (label, score function, weak tie-break?)
    return [
        ("is already under the Bellhaven parent",
         lambda m: m["account"]["parent_id"] == bellhaven_id, False),
        ("is Active",
         lambda m: m["account"]["status"] == "Active", False),
        ("has no billing hold, so it can be moved without touching a preserved account",
         lambda m: not sop.has_billing_hold(m["account"]), False),
        ("has billing history or contacts",
         lambda m: bool(m["account"]["lifetime_revenue"] or m["account"]["outstanding_ar"]
                        or contacts_by_account.get(m["account"]["account_id"])), False),
        ("has a phone or administrator that matches the website",
         lambda m: int(m["signals"]["phone"]) + int(m["signals"]["administrator"]), False),
        ("sits under the most recent prior owner named on the About page",
         prior_owner_recency, True),
    ]


def pick_survivor(matches, bellhaven_id, contacts_by_account):
    """Returns (winning match, the rule that decided, True if only a weak tie-break decided)."""
    if len(matches) == 1:
        return matches[0], "is the only account at this address", False
    rules = survivor_rules(bellhaven_id, contacts_by_account)
    ranked = sorted(matches, key=lambda m: m["account"]["account_id"])
    ranked.sort(key=lambda m: tuple(score(m) for _, score, _ in rules), reverse=True)
    for label, score, weak in rules:
        if score(ranked[0]) != score(ranked[1]):
            return ranked[0], label, weak
    return ranked[0], "has the lowest account id (no other signal separates the copies)", True


# ---------- one proposal builder per situation ----------

def create_proposal(location, lookalikes, bellhaven_id, today):
    fields = {**site_values(location), "parent_id": bellhaven_id, "status": "Active",
              "note": f"[{today}] Created from the Bellhaven website listing {location['url']}."}
    return make("CREATE", f"New account: {location['name']}", None,
                {field: {"from": None, "to": value} for field, value in fields.items()},
                "On the Bellhaven website, and no CRM account sits at this address.",
                "high" if not lookalikes else "medium", evidence_for(location, None, lookalikes),
                identity=[place(location), bellhaven_id, norm_name(location["name"])], location=location)


def update_proposal(location, account, field, fix, evidence, today):
    """One field per proposal, so rejecting one fix never blocks or drags along another."""
    changes = with_note(account, {field: fix},
                        f"[{today}] Updated from the Bellhaven website listing: {field} was '{fix['from']}'.")
    return make("UPDATE", f"Fix {field}: {account['name']}", account["account_id"], changes,
                "Matched by address. The website shows a newer value.", "high", evidence,
                identity=[account["account_id"], field, fix["to"]], location=location)


def reparent_proposal(location, account, fixes, evidence, confidence, bellhaven_id, today):
    was = account["parent_name"] or "no parent"
    changes = change(account, "parent_id", bellhaven_id)
    changes["parent_id"].update(from_name=was, to_name=config.PARENT_NAME)      # shown on the card
    changes.update(fixes)
    with_note(account, changes,
              f"[{today}] Re-parented to Bellhaven (was {was}) per the Bellhaven website listing. "
              f"CHOW check: revenue {account['lifetime_revenue']}, AR {account['outstanding_ar']}, no billing hold."
              + (f" Name was '{account['name']}'." if "name" in fixes else ""))
    return make("REPARENT", f"Re-parent to Bellhaven: {account['name']}", account["account_id"], changes,
                f"Listed on the Bellhaven website, but the CRM account sits under {was}. " + sop.explain(account),
                confidence, evidence, identity=[account["account_id"], bellhaven_id], location=location)


def chow_create_proposal(location, account, evidence, bellhaven_id, today):
    new_account = {**site_values(location), "parent_id": bellhaven_id, "status": "Active",
                   "note": f"[{today}] Created for change of ownership. Prior account {account['account_id']} "
                           f"({account['parent_name']}) is preserved for billing."}
    return make("CHOW_CREATE", f"CHOW: new Bellhaven account for {location['name']}", account["account_id"],
                {"chow_current_account": {"from": account["chow_current_account"], "to": "(id of the new account)"}},
                f"Listed on the Bellhaven website, but the CRM account sits under {account['parent_name']}. "
                + sop.explain(account), "high", evidence,
                identity=[account["account_id"], place(location), bellhaven_id],
                location=location, extra={"new_account": new_account})


def loser_proposal(loser, survivor, rule, weak_tie_break, location, today):
    """A losing copy at the same address. Billing hold -> CHOW pointer only. Otherwise duplicate + Inactive."""
    account, keep = loser["account"], survivor["account"]
    if account["chow_current_account"] == keep["account_id"]:
        return None
    if account["duplicate_of_account"] == keep["account_id"] and account["status"] == "Inactive":
        return None
    evidence = evidence_for(location, loser, survivor=keep, survivor_rule=rule, weak_tie_break=weak_tie_break,
                            sop=sop.explain(account))
    confidence = "medium" if weak_tie_break else "high"
    if sop.has_billing_hold(account):
        return make("CHOW_LINK", f"CHOW pointer: {account['name']} -> {location['name']}", account["account_id"],
                    change(account, "chow_current_account", keep["account_id"]),
                    "Same address as the surviving account, and this copy has a billing hold. "
                    "It stays exactly as it is and only gets the CHOW pointer.", confidence, evidence,
                    identity=[account["account_id"], keep["account_id"]], location=location)
    changes = {}
    if account["duplicate_of_account"] != keep["account_id"]:
        changes.update(change(account, "duplicate_of_account", keep["account_id"]))
    if account["status"] != "Inactive":
        changes.update(change(account, "status", "Inactive"))
    with_note(account, changes,
              f"[{today}] Duplicate of {keep['account_id']} ({location['name']}): same street address. "
              f"The other copy survives because it {rule}.")
    return make("DUPLICATE", f"Duplicate: {account['name']} ({account['parent_name'] or 'no parent'})",
                account["account_id"], changes,
                f"Same street address as {location['name']}. The other copy survives because it {rule}.",
                confidence, evidence, identity=[account["account_id"], keep["account_id"]], location=location)


def review_proposal(account, title, note_text, marker, reason, evidence, identity):
    """A person must look. Sets status to Needs Review and adds a note.
    A billing-hold account keeps its status: it only gets the note. `marker` is the phrase in that note
    that tells a later run this account was already flagged."""
    held = sop.has_billing_hold(account)
    if account["status"] == "Needs Review" or (held and marker in account["note"]):
        return None
    changes = {} if held else change(account, "status", "Needs Review")
    with_note(account, changes, note_text)
    if held:
        reason += " This account has a billing hold, so its status is left alone and only a note is added."
    return make("NEEDS_REVIEW", title, account["account_id"], changes, reason, "review",
                {"account": account, "sop": sop.explain(account), **evidence}, identity=identity)


SHARED_MARKER = "lists more than one community at this address"
CHOW_REJECTED_MARKER = "change-of-ownership proposal for this address was rejected"
OFF_SITE_MARKER = "Not listed on the Bellhaven website"


def shared_address_proposal(account, locations, today):
    """Two website locations resolve to one CRM account. No rule can pick; a person must.
    The way out: add the decision to PINNED_MATCHES in config.py."""
    names = " and ".join(sorted(l["name"] for l in locations))
    return review_proposal(
        account, f"Shared address: {account['name']}",
        f"[{today}] The Bellhaven website {SHARED_MARKER}: {names}.", SHARED_MARKER,
        f"The website lists {names} at this account's address. The pipeline will not guess which one this "
        "account is. Proposals for these locations start again once PINNED_MATCHES in config.py says which "
        "location this account belongs to.",
        {"off_site": f"Website locations at this address: {names}."},
        [account["account_id"], "shared_address", sorted(l["slug"] for l in locations)])


def chow_rejected_proposal(account, location, today):
    """The reviewer rejected the CHOW for this address, so the other copies there have no survivor to point at."""
    return review_proposal(
        account, f"Unresolved copy: {account['name']} ({account['parent_name'] or 'no parent'})",
        f"[{today}] Same address as {location['name']}. A {CHOW_REJECTED_MARKER}, so this copy has no "
        "surviving account to point at.", CHOW_REJECTED_MARKER,
        f"Same street address as {location['name']}. The change-of-ownership proposal for that location was "
        "rejected, so the pipeline cannot say which account survives. Flag for a rep.",
        {"off_site": f"Website location at this address: {location['name']}."},
        [account["account_id"], "chow_rejected", location["slug"]])


# ---------- the decision pass ----------

def build_proposals(locations, accounts, contacts, today, rejected=frozenset()):
    """Returns (proposals, matched_rows). matched_rows feeds the 'All locations' tab.
    `rejected` is the set of fingerprints a reviewer has rejected; only the CHOW step needs it."""
    bellhaven = next((a for a in accounts if a["name"] == config.PARENT_NAME), None)
    if not bellhaven:
        raise ValueError(f"Parent account '{config.PARENT_NAME}' not found in the CRM.")
    bellhaven_id = bellhaven["account_id"]
    contacts_by_account = {}
    for contact in contacts:
        contacts_by_account.setdefault(contact["account_id"], []).append(contact)

    # Pass 1: match every location, and note which accounts more than one location lands on.
    found, claimed_by = [], {}
    for location in locations:
        matches, lookalikes = find_matches(location, accounts, contacts_by_account)
        # A person's decision about which account a location is (config.PINNED_MATCHES) beats the matcher.
        pinned = config.PINNED_MATCHES.get(location["slug"])
        matches = [m for m in matches if (m["account"]["account_id"] == pinned if pinned
                                          else m["account"]["account_id"] not in config.PINNED_MATCHES.values())]
        found.append((location, matches, lookalikes))
        for m in matches:
            claimed_by.setdefault(m["account"]["account_id"], []).append(location)
    shared = {account_id: locs for account_id, locs in claimed_by.items() if len(locs) > 1}

    # Pass 2: decide.
    proposals, matched_rows = [], []
    for location, matches, lookalikes in found:
        if any(m["account"]["account_id"] in shared for m in matches):
            matched_rows.append({"location": location, "account": matches[0]["account"],
                                 "signals": matches[0]["signals"], "actions": ["NEEDS_REVIEW"],
                                 "reason": "Shares its address with another website location"})
            continue
        candidates = [m for m in matches if not is_resolved_old_record(m["account"])]
        first_new = len(proposals)

        if not candidates:
            proposals.append(create_proposal(location, lookalikes, bellhaven_id, today))
            matched_rows.append({"location": location, "account": None, "actions": ["CREATE"]})
            continue

        survivor, rule, weak_tie_break = pick_survivor(candidates, bellhaven_id, contacts_by_account)
        account = survivor["account"]
        fixes = field_fixes(location, account)
        evidence = evidence_for(location, survivor, lookalikes, survivor_rule=rule,
                                copies_at_address=len(matches), weak_tie_break=weak_tie_break,
                                sop=sop.explain(account))
        losers_wait = False

        if account["parent_id"] == bellhaven_id:
            for field, fix in fixes.items():
                proposals.append(update_proposal(location, account, field, fix, evidence, today))
        elif sop.plan_parent_change(account) == "reparent":
            proposals.append(reparent_proposal(location, account, fixes, evidence,
                                               "medium" if weak_tie_break else "high", bellhaven_id, today))
        else:
            chow = chow_create_proposal(location, account, evidence, bellhaven_id, today)
            proposals.append(chow)
            # The real survivor will be the NEW account. Other copies wait for it, so no pointer
            # ever lands on an old record. They are proposed on the run after this one is approved.
            losers_wait = True
            if chow["fingerprint"] in rejected:      # it never will be approved: send the other copies to a person
                for other in candidates:
                    if other is not survivor:
                        proposals.append(chow_rejected_proposal(other["account"], location, today))
                proposals = [p for p in proposals if p]

        for loser in matches:
            if loser is not survivor and not losers_wait:
                proposal = loser_proposal(loser, survivor, rule, weak_tie_break, location, today)
                if proposal:
                    proposals.append(proposal)

        matched_rows.append({"location": location, "account": account, "signals": survivor["signals"],
                             "reason": survivor["reason"], "actions": [p["type"] for p in proposals[first_new:]]})

    by_id = {a["account_id"]: a for a in accounts}
    for account_id, locs in shared.items():
        proposal = shared_address_proposal(by_id[account_id], locs, today)
        if proposal:
            proposals.append(proposal)

    proposals.extend(off_site_proposals(accounts, set(claimed_by), bellhaven_id, today))
    return proposals, matched_rows


def off_site_proposals(accounts, claimed, bellhaven_id, today):
    """Accounts under the Bellhaven parent that the website no longer lists."""
    proposals = []
    for account in accounts:
        if (account["parent_id"] != bellhaven_id or account["account_id"] in claimed
                or account["status"] != "Active" or is_resolved_old_record(account)):
            continue
        # A successor is a live account at the same address under a different parent.
        successors = [a for a in accounts
                      if a["account_id"] != account["account_id"] and a["billing_street"]
                      and place(a) == place(account) and a["parent_id"] != bellhaven_id
                      and a["status"] == "Active" and not is_resolved_old_record(a)]
        evidence = {"account": account, "sop": sop.explain(account),
                    "off_site": "Not found on any page of the Bellhaven website in this run."}

        if not successors:
            proposal = review_proposal(
                account, f"No longer on the website: {account['name']}",
                f"[{today}] {OFF_SITE_MARKER}. New owner unknown. Parent left in place until ownership is confirmed.",
                OFF_SITE_MARKER,
                "Under the Bellhaven parent, but the website no longer lists it. No other live account sits at "
                "this address, so the new owner is unknown. Flag for a rep to confirm.",
                {"off_site": evidence["off_site"]}, [account["account_id"], "off_site"])
            if proposal:
                proposals.append(proposal)
            continue

        successor = sorted(successors, key=lambda a: (not a["parent_id"], a["account_id"]))[0]
        evidence["survivor"] = successor
        where = f"{successor['name']} ({successor['parent_name'] or 'no parent'}) sits at the same address"
        identity = [account["account_id"], successor["account_id"]]
        if sop.has_billing_hold(account):
            proposals.append(make(
                "CHOW_LINK", f"CHOW pointer: {account['name']} -> {successor['name']}", account["account_id"],
                change(account, "chow_current_account", successor["account_id"]),
                f"Gone from the Bellhaven website, and {where}. " + sop.explain(account), "high", evidence,
                identity=identity))
        else:
            changes = {**change(account, "duplicate_of_account", successor["account_id"]),
                       **change(account, "status", "Inactive")}
            with_note(account, changes, f"[{today}] Gone from the Bellhaven website. Current account at this "
                                        f"address is {successor['account_id']} ({successor['name']}).")
            proposals.append(make(
                "DUPLICATE", f"Superseded: {account['name']}", account["account_id"], changes,
                f"Gone from the Bellhaven website, and {where}. " + sop.explain(account), "medium", evidence,
                identity=identity))
    return proposals


def is_in_crm(proposal, accounts):
    """Does today's CRM already show everything this stored proposal would write? (Notes are not compared.)
    Used to confirm a write whose read-back failed, and never to confirm a partial one."""
    body, by_id = proposal["body"], {a["account_id"]: a for a in accounts}
    wanted = {field: c["to"] for field, c in body["changes"].items() if field != "note"}
    if body["type"] == "CREATE":
        return any(a["parent_id"] == wanted["parent_id"] and a["name"] == wanted["name"] and a["billing_street"]
                   and place(a) == address_key(wanted["billing_street"], wanted["billing_state"], wanted["billing_zip"])
                   for a in accounts)
    old = by_id.get(body["target_account_id"])
    if body["type"] == "CHOW_CREATE":
        new_id = (proposal["result"] or {}).get("new_account_id")
        return bool(old and new_id and new_id in by_id and old["chow_current_account"] == new_id)
    return bool(old and wanted and all(old.get(field) == value for field, value in wanted.items()))
