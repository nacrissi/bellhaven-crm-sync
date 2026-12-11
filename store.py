"""SQLite store: runs, proposals, decisions and an audit log of every CRM write.

This is the staging layer between the website (source of truth) and the CRM (the write).
Re-run safety lives here: a proposal's fingerprint is unique, and a decided proposal is never reopened.
"""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, started_at TEXT, status TEXT, site_count INTEGER, account_count INTEGER,
    proposed INTEGER, new_proposals INTEGER, already_decided INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE, type TEXT, title TEXT, target_account_id TEXT,
    site_slug TEXT, body TEXT, status TEXT, first_run INTEGER, last_seen_run INTEGER,
    decided_at TEXT, decision_note TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY, at TEXT, proposal_id INTEGER, method TEXT, path TEXT,
    request TEXT, ok INTEGER, response TEXT);
"""
# Proposal status
#   pending    waiting for a reviewer
#   applying   an approve is in flight (claimed, so a double-click cannot write twice)
#   failed     approved, but the write did not land; stays in the queue
#   applied    approved and written to the CRM
#   rejected   reviewer said no. Never proposed again.
#   superseded the pipeline stopped proposing it before anyone decided
OPEN = ("pending", "failed")           # a run may refresh or retire these. It never touches 'applying'.


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def precise_now():
    """To the microsecond. Used where order matters: was a decision made before or after a run read the CRM?"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%fZ")


def connect(path=None):
    path = path or config.DB_PATH
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def last_good_site_count(db):
    row = db.execute("SELECT site_count FROM runs WHERE status='ok' ORDER BY id DESC LIMIT 1").fetchone()
    return row["site_count"] if row else None


def record_failed_run(db, message):
    db.execute("INSERT INTO runs (started_at, status, detail) VALUES (?, 'aborted', ?)", (now(), message))
    db.commit()


def save_run(db, proposals, matched_rows, site_count, account_count, facts, is_in_crm=lambda proposal: False,
             snapshot_at=None):
    """Store one pipeline run. Returns a summary dict.

    For each proposal built today:
      - never seen                     -> queued as pending
      - rejected before                -> skipped. A rejected decision is never asked again.
      - applied before, proposed again -> re-opened: the CRM no longer agrees with what was applied
      - an approve is in flight, or finished after this run read the CRM (snapshot_at)
                                       -> left alone. A run must never hand it out a second time.
      - open or superseded             -> pending, with today's evidence and "before" values
    Open proposals that were NOT built today:
      - a write was sent, and the CRM now shows every value it would write -> applied
      - otherwise                      -> superseded (the facts behind it changed)
    """
    cursor = db.execute("INSERT INTO runs (started_at, status) VALUES (?, 'running')", (now(),))
    run_id, new, skipped, reopened = cursor.lastrowid, 0, 0, 0
    for proposal in proposals:
        existing = db.execute("SELECT id, status, decided_at FROM proposals WHERE fingerprint=?",
                              (proposal["fingerprint"],)).fetchone()
        if not existing:
            new += 1
            db.execute(
                "INSERT INTO proposals (fingerprint, type, title, target_account_id, site_slug, body, status, "
                "first_run, last_seen_run) VALUES (?,?,?,?,?,?, 'pending', ?, ?)",
                (proposal["fingerprint"], proposal["type"], proposal["title"], proposal["target_account_id"],
                 proposal["site_slug"], json.dumps(proposal), run_id, run_id))
        elif existing["status"] == "rejected":
            skipped += 1
            db.execute("UPDATE proposals SET last_seen_run=? WHERE id=?", (run_id, existing["id"]))
        elif existing["status"] == "applying" or (existing["status"] == "applied" and snapshot_at
                                                  and existing["decided_at"] >= snapshot_at):
            # An approve is in flight, or it finished after this run read the CRM. Today's picture of this
            # proposal is out of date, so leave it alone.
            db.execute("UPDATE proposals SET last_seen_run=? WHERE id=?", (run_id, existing["id"]))
        else:
            note = None
            if existing["status"] == "applied":
                reopened += 1
                note = f"Re-opened: this was applied on {existing['decided_at'][:19]}Z, but the CRM no longer agrees."
            db.execute("UPDATE proposals SET title=?, body=?, status='pending', decision_note=?, last_seen_run=? "
                       "WHERE id=?", (proposal["title"], json.dumps(proposal), note, run_id, existing["id"]))

    marks = ",".join("?" * len(OPEN))
    for row in db.execute(f"SELECT * FROM proposals WHERE status IN ({marks}) AND last_seen_run<?",
                          (*OPEN, run_id)).fetchall():
        wrote = db.execute("SELECT 1 FROM audit_log WHERE proposal_id=? AND ok=1", (row["id"],)).fetchone()
        if wrote and is_in_crm(load(row)):
            db.execute("UPDATE proposals SET status='applied', decided_at=?, decision_note=? WHERE id=?",
                       (precise_now(), "Confirmed by the next run: the write landed and the CRM now agrees.", row["id"]))
        elif wrote:
            db.execute("UPDATE proposals SET status='superseded', decided_at=?, decision_note=? WHERE id=?",
                       (precise_now(), "A write was sent, but the CRM does not show all of it. See the audit log. "
                               "Anything still off is proposed again.", row["id"]))
        else:
            db.execute("UPDATE proposals SET status='superseded' WHERE id=?", (row["id"],))

    detail = {"facts": facts, "matched": matched_rows}
    db.execute("UPDATE runs SET status='ok', site_count=?, account_count=?, proposed=?, new_proposals=?, "
               "already_decided=?, detail=? WHERE id=?",
               (site_count, account_count, len(proposals), new, skipped, json.dumps(detail), run_id))
    db.commit()
    return {"run_id": run_id, "site_locations": site_count, "crm_accounts": account_count,
            "proposed_today": len(proposals), "new": new, "reopened": reopened, "rejected_skipped": skipped}


def load(row):
    proposal = dict(row)
    proposal["body"] = json.loads(row["body"])
    proposal["result"] = json.loads(row["result"]) if row["result"] else None
    return proposal


def get_proposal(db, proposal_id):
    row = db.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
    return load(row) if row else None


def list_proposals(db, statuses):
    marks = ",".join("?" * len(statuses))
    rows = db.execute(f"SELECT * FROM proposals WHERE status IN ({marks}) ORDER BY type, title", statuses).fetchall()
    return [load(r) for r in rows]


def claim(db, proposal_id):
    """Take a proposal for applying. Atomic: of two clicks at the same moment, exactly one wins."""
    cursor = db.execute("UPDATE proposals SET status='applying' WHERE id=? AND status IN ('pending', 'failed')",
                        (proposal_id,))
    db.commit()
    return cursor.rowcount == 1


def release(db, proposal_id):
    """A reviewer frees a proposal stuck in 'applying' (the app stopped mid-write). It goes back to the queue
    as failed. A retry is safe: creates check the address first, and a two-step change keeps its progress."""
    cursor = db.execute("UPDATE proposals SET status='failed', decision_note=? WHERE id=? AND status='applying'",
                        ("Released by the reviewer after an approve did not finish. Check the audit log, "
                         "then approve again or run the pipeline.", proposal_id))
    db.commit()
    return cursor.rowcount == 1


def rejected_fingerprints(db):
    return frozenset(r["fingerprint"] for r in db.execute("SELECT fingerprint FROM proposals WHERE status='rejected'"))


def decide(db, proposal_id, status, note="", result=None):
    db.execute("UPDATE proposals SET status=?, decided_at=?, decision_note=?, result=? WHERE id=?",
               (status, precise_now(), note, json.dumps(result) if result is not None else None, proposal_id))
    db.commit()


def save_progress(db, proposal_id, result):
    """Keep partial results of a two-step change, so a retry does not repeat step one."""
    db.execute("UPDATE proposals SET result=? WHERE id=?", (json.dumps(result), proposal_id))
    db.commit()


def log_write(db, proposal_id, method, path, request, ok, response):
    db.execute("INSERT INTO audit_log (at, proposal_id, method, path, request, ok, response) VALUES (?,?,?,?,?,?,?)",
               (now(), proposal_id, method, path, json.dumps(request), int(ok), json.dumps(response, default=str)))
    db.commit()


def latest_run(db):
    row = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    run = dict(row)
    run["detail"] = json.loads(row["detail"]) if row["detail"] and row["status"] == "ok" else row["detail"]
    return run


def audit_rows(db, limit=200):
    return [dict(r) for r in db.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
