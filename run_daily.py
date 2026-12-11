"""The daily job: scrape the website, read the CRM, queue proposals for review.

This script never writes to the CRM. Writes happen only when a reviewer approves a proposal in the app.

    python run_daily.py
"""
import json
import sys
from datetime import date

import propose
import scrape
import store
from crm import CRM, clean_row


class RunAborted(Exception):
    """Today's picture is not reliable. The run is logged as aborted and the queue is left untouched."""


def run(db=None, crm=None, fetch=scrape.http_fetch, today=None):
    db = db or store.connect()
    crm = crm or CRM(read_only=True)                 # this job can read the CRM and nothing else
    snapshot_at = store.precise_now()                        # approvals that finish after this are newer than our picture
    try:
        locations, facts = scrape.scrape(fetch)
        scrape.check_scrape(locations, facts, store.last_good_site_count(db))
        accounts = [clean_row(a) for a in crm.list_accounts()]
        contacts = [clean_row(c) for c in crm.list_contacts()]
        proposals, matched_rows = propose.build_proposals(locations, accounts, contacts,
                                                          today or date.today().isoformat(),
                                                          rejected=store.rejected_fingerprints(db))
    except Exception as error:                       # site down, CRM down, layout changed, bad data: all abort
        store.record_failed_run(db, f"{type(error).__name__}: {error}")
        raise RunAborted(f"{type(error).__name__}: {error}") from error
    return store.save_run(db, proposals, matched_rows, len(locations), len(accounts), facts,
                          is_in_crm=lambda proposal: propose.is_in_crm(proposal, accounts),
                          snapshot_at=snapshot_at)


if __name__ == "__main__":
    try:
        print(json.dumps(run(), indent=2))
    except RunAborted as error:
        print(f"ABORTED, nothing proposed: {error}", file=sys.stderr)
        sys.exit(1)
