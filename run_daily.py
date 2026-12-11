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
from crm import CRM, CRMError

# Any of these means today's picture is not reliable. Abort and propose nothing.
CANNOT_TRUST_RUN = (scrape.ScrapeError, CRMError, ValueError)


def run(db=None, crm=None, fetch=scrape.http_fetch, today=None):
    db = db or store.connect()
    crm = crm or CRM()
    try:
        locations, facts = scrape.scrape(fetch)
        scrape.check_scrape(locations, facts, store.last_good_site_count(db))
        accounts, contacts = crm.list_accounts(), crm.list_contacts()
        proposals, matched_rows = propose.build_proposals(locations, accounts, contacts,
                                                          today or date.today().isoformat())
    except CANNOT_TRUST_RUN as error:
        store.record_failed_run(db, str(error))      # the run is logged as aborted; the queue is left untouched
        raise
    return store.save_run(db, proposals, matched_rows, len(locations), len(accounts), facts)


if __name__ == "__main__":
    try:
        print(json.dumps(run(), indent=2))
    except CANNOT_TRUST_RUN as error:
        print(f"ABORTED, nothing proposed: {error}", file=sys.stderr)
        sys.exit(1)
