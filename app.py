"""Local review app. A reviewer sees each proposed change with its evidence and approves or rejects it.

    python app.py        then open http://127.0.0.1:5000

Approve -> the change is written to the CRM through the API (apply.py) and read back.
Reject  -> nothing is written, and the same proposal is never raised again.
"""
import os

from flask import Flask, abort, flash, redirect, render_template, request, url_for

import apply
import config
import run_daily
import store
from crm import CRM, CRMError

app = Flask(__name__)
app.secret_key = os.urandom(16)
FORM_TOKEN = os.urandom(16).hex()      # every button carries it, so another web page cannot press Approve for you


@app.before_request
def check_form_token():
    if request.method == "POST" and request.form.get("token") != FORM_TOKEN:
        abort(400, "Missing form token. Reload the page and try again.")

TYPE_ORDER = ["UPDATE", "REPARENT", "CHOW_CREATE", "CHOW_LINK", "CREATE", "DUPLICATE", "NEEDS_REVIEW"]
TYPE_LABEL = {
    "UPDATE": "Fix fields", "REPARENT": "Re-parent", "CHOW_CREATE": "CHOW: new account + pointer",
    "CHOW_LINK": "CHOW: pointer only", "CREATE": "New account", "DUPLICATE": "Duplicate",
    "NEEDS_REVIEW": "Needs review",
}


@app.context_processor
def helpers():
    def crm_link(account_id):
        return url_for("open_in_crm", account_id=account_id)     # keeps the token out of the page
    db = store.connect()
    counts = {row["status"]: row["n"] for row in
              db.execute("SELECT status, COUNT(*) n FROM proposals GROUP BY status").fetchall()}
    return {"form_token": FORM_TOKEN, "crm_link": crm_link, "type_label": TYPE_LABEL, "counts": counts, "run": store.latest_run(db)}


@app.get("/")
def queue():
    db = store.connect()
    proposals = store.list_proposals(db, ["pending", "failed", "applying"])
    proposals.sort(key=lambda p: (TYPE_ORDER.index(p["type"]) if p["type"] in TYPE_ORDER else 99, p["title"]))
    return render_template("queue.html", proposals=proposals, page="queue")


@app.get("/crm/<account_id>")
def open_in_crm(account_id):
    """Open an account in the CRM browser. The redirect happens here so the token never sits in the page."""
    return redirect(f"{config.BASE_URL}/crm/{config.TOKEN}/accounts/{account_id}")


@app.get("/matched")
def matched():
    run = store.latest_run(store.connect())
    rows = run["detail"]["matched"] if run and run["status"] == "ok" else []
    return render_template("matched.html", rows=rows, page="matched")


@app.get("/history")
def history():
    db = store.connect()
    decided = store.list_proposals(db, ["applied", "rejected", "superseded"])
    decided.sort(key=lambda p: p["decided_at"] or "", reverse=True)
    return render_template("history.html", proposals=decided, audit=store.audit_rows(db), page="history")


@app.post("/proposal/<int:proposal_id>/approve")
def approve(proposal_id):
    db = store.connect()
    try:
        result = apply.apply_proposal(db, CRM(), proposal_id)
        flash(f"Approved and written to the CRM. {result}", "ok")
    except (apply.ApplyError, CRMError) as error:
        flash(f"Not applied: {error}", "error")
    return redirect(url_for("queue"))


@app.post("/proposal/<int:proposal_id>/reject")
def reject(proposal_id):
    db = store.connect()
    proposal = store.get_proposal(db, proposal_id)
    if proposal and proposal["status"] in ("pending", "failed"):
        note = request.form.get("note", "").strip()
        if (proposal["decision_note"] or "").startswith("Re-opened"):      # keep the fact that it was once applied
            note = f"{proposal['decision_note']} Then rejected. {note}".strip()
        store.decide(db, proposal_id, "rejected", note, proposal["result"])
        flash("Rejected. Nothing was written, and this proposal will not come back.", "ok")
    return redirect(url_for("queue"))


@app.post("/proposal/<int:proposal_id>/release")
def release(proposal_id):
    if store.release(store.connect(), proposal_id):
        flash("Released. It is back in the queue as failed. Check the audit log before approving again.", "ok")
    return redirect(url_for("queue"))


@app.post("/run")
def run_now():
    try:
        summary = run_daily.run()
        flash(f"Pipeline ran: {summary['new']} new proposals, {summary['reopened']} re-opened, "
              f"{summary['rejected_skipped']} rejected earlier and not asked again.", "ok")
    except run_daily.RunAborted as error:
        flash(f"Pipeline aborted, nothing proposed: {error}", "error")
    return redirect(url_for("queue"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False)
