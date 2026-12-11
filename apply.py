"""The ONLY code path that writes to the CRM. Called by the Approve button, one proposal at a time.

Before every write:  re-read the account, refuse if it changed since the proposal was made,
                     and re-check the billing SOP on the fresh record.
After every write:   read the account back and confirm the values landed. Log it.
"""
import sop
import store
from normalize import norm_street, norm_zip


class ApplyError(Exception):
    pass


def apply_proposal(db, crm, proposal_id):
    """Apply one approved proposal. Returns a result dict. Raises ApplyError and marks it failed otherwise."""
    proposal = store.get_proposal(db, proposal_id)
    if not proposal or proposal["status"] not in ("pending", "failed"):
        raise ApplyError("This proposal is already decided.")
    body = proposal["body"]
    try:
        if body["type"] == "CREATE":
            result = _create(db, crm, proposal_id, body["changes"])
        elif body["type"] == "CHOW_CREATE":
            result = _chow_create(db, crm, proposal_id, body, proposal["result"] or {})
        else:
            result = _update(db, crm, proposal_id, body)
    except Exception as error:
        progress = store.get_proposal(db, proposal_id)["result"]     # keep step-one progress of a two-step change
        store.decide(db, proposal_id, "failed", str(error), progress)
        raise ApplyError(str(error)) from error
    store.decide(db, proposal_id, "applied", "", result)
    return result


def _fresh_account(crm, body):
    """Re-read the target and refuse if any 'before' value moved since the proposal was made."""
    account = crm.get_account(body["target_account_id"])
    for field, change in body["changes"].items():
        if field in account and account[field] != change["from"]:
            raise ApplyError(f"Stale: {field} is now '{account[field]}', the proposal expected '{change['from']}'. "
                             "Run the pipeline again.")
    return account


def _write(db, crm, proposal_id, method, account_id, fields):
    """One logged write, then a read-back check."""
    path = "/accounts" if method == "POST" else f"/accounts/{account_id}"
    try:
        response = crm.create_account(fields) if method == "POST" else crm.update_account(account_id, fields)
    except Exception as error:
        store.log_write(db, proposal_id, method, path, fields, False, str(error))
        raise
    store.log_write(db, proposal_id, method, path, fields, True, response)
    saved_id = response.get("account_id") or account_id
    if not saved_id:
        raise ApplyError(f"The API did not return an account_id after {method} {path}: {response}")
    saved = crm.get_account(saved_id)
    wrong = {f: saved.get(f) for f, v in fields.items() if saved.get(f) != v}
    if wrong:
        raise ApplyError(f"Read-back mismatch after {method} {path}: {wrong}")
    return saved


def _update(db, crm, proposal_id, body):
    account = _fresh_account(crm, body)
    fields = {field: change["to"] for field, change in body["changes"].items()}
    if "parent_id" in fields and sop.plan_parent_change(account) == "chow":
        raise ApplyError("Billing hold: this account now has revenue and open AR. Its parent must not change.")
    if body["type"] == "DUPLICATE" and sop.has_billing_hold(account):
        raise ApplyError("Billing hold: this account now has revenue and open AR. It must not be marked duplicate. "
                         "Run the pipeline again to get a CHOW pointer proposal.")
    if body["type"] == "CHOW_LINK" and set(fields) != {"chow_current_account"}:
        raise ApplyError("A CHOW pointer may only set chow_current_account.")
    saved = _write(db, crm, proposal_id, "PATCH", account["account_id"], fields)
    return {"account_id": saved["account_id"], "updated": sorted(fields)}


def _already_at_address(crm, fields):
    """Guard against a double create: is there already an account under this parent at this address?"""
    for account in crm.list_accounts():
        if (account["parent_id"] == fields["parent_id"]
                and account["billing_state"] == fields["billing_state"]
                and norm_zip(account["billing_zip"]) == norm_zip(fields["billing_zip"])
                and norm_street(account["billing_street"]) == norm_street(fields["billing_street"])):
            return account
    return None


def _create(db, crm, proposal_id, changes):
    fields = {field: change["to"] for field, change in changes.items()}
    existing = _already_at_address(crm, fields)
    if existing:
        raise ApplyError(f"An account already exists at this address under this parent: {existing['account_id']}.")
    saved = _write(db, crm, proposal_id, "POST", None, fields)
    return {"account_id": saved["account_id"], "created": True}


def _chow_create(db, crm, proposal_id, body, progress):
    """Two steps: create the new account, then point the old one at it. Safe to retry after step one."""
    old = crm.get_account(body["target_account_id"])
    if not sop.has_billing_hold(old):
        raise ApplyError("Stale: this account no longer has a billing hold. Run the pipeline again.")
    if old["chow_current_account"]:
        raise ApplyError(f"Stale: the old account already points at {old['chow_current_account']}.")

    new_id = progress.get("new_account_id")
    if not new_id:
        fields = body["extra"]["new_account"]
        existing = _already_at_address(crm, fields)
        new_id = existing["account_id"] if existing else _write(db, crm, proposal_id, "POST", None, fields)["account_id"]
        store.save_progress(db, proposal_id, {"new_account_id": new_id})

    # The old account stays exactly as it is. The pointer is the only field we touch.
    _write(db, crm, proposal_id, "PATCH", old["account_id"], {"chow_current_account": new_id})
    return {"new_account_id": new_id, "old_account_id": old["account_id"], "pointer_set": True}
