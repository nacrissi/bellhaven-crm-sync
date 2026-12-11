# Bellhaven CRM sync

Keeps the CRM's picture of who owns each Bellhaven facility in line with the Bellhaven website.
It scrapes every location, links each one to its CRM account, proposes fixes with evidence, and writes
a fix to the CRM only after a person approves it in a local review app.

```
website  ->  scrape  ->  match  ->  propose  ->  review app  ->  approve  ->  CRM write (read back, logged)
(source of truth)        (staging: SQLite, nothing written yet)             (the only write path)
```

## Run it

```bash
pip install -r requirements.txt
cp .env.example .env           # paste your CRM token
python -m pytest -q            # offline tests against a saved snapshot, no CRM access
python run_daily.py            # scrape + match + queue proposals. Read-only CRM client.
python app.py                  # review at http://127.0.0.1:5000
```

In the app: **Review queue** shows each proposed change with its evidence and Approve or Reject.
**All 35 locations** shows every scraped location and the account it links to.
**History and audit log** shows every decision and every API write.

## How matching works

**The address is the key. A name alone never makes a match.** Operators reuse names, and this data
proves it: there is an "Amberly Manor" in Colorado under another operator, and a "Union Square Senior
Living" at a different street in the same town as "Bellhaven at Union Square".

1. **Normalize.** `Road`/`Rd`, `Northwest`/`NW`, `Pike`/`Pk` compare equal (`normalize.py`, word table in `config.py`).
2. **Match on street + state, confirmed by zip or city.** A zip with two neighbouring digits swapped still matches, and becomes a proposed zip fix.
3. **PO Box fallback.** A PO Box is a billing address, so the street cannot confirm. Then the match needs city, plus phone or administrator, plus a close name.
4. **Supporting signals, shown on every card:** phone, the website's administrator found among the account's contacts, name similarity. They break ties between copies at one address, and they stand in for the street in the PO Box case above. On their own they never create a match.
5. **Lookalikes are shown, not hidden.** Accounts with a similar name or in the same city that were rejected appear on the card with the reason.

Every account in the CRM is a candidate, not only the ones under the Bellhaven parent. That is how a
facility sitting under a prior owner, or under no parent, gets found.

## What it proposes

| Type | When | What is written on approve |
|---|---|---|
| Fix fields | Matched, but name, zip or care type is out of date. One card per field, so one can be rejected without the other. | PATCH the field, note the old value |
| Re-parent | Matched, wrong parent, **no billing hold** | PATCH `parent_id` (plus any field fixes) |
| CHOW: new account + pointer | Matched, wrong parent, **billing hold** | POST a new account under Bellhaven, then PATCH only `chow_current_account` on the old one |
| CHOW: pointer only | Billing hold, and the right account already exists | PATCH only `chow_current_account` |
| New account | On the website, no account at that address | POST under the Bellhaven parent |
| Duplicate | A second copy at the same address | PATCH `duplicate_of_account`, status `Inactive`, note |
| Needs review | Under the Bellhaven parent, gone from the website, no live successor found. Or two website locations share one account's address. | PATCH status `Needs Review`, note. Parent kept. An account with a billing hold gets the note only. |

Clean matches produce no proposal. They are listed on the "All 35 locations" tab.

### The billing SOP (change of ownership)

One function, `sop.plan_parent_change`, decides. It runs when a proposal is built **and again at
write time on a fresh copy of the account**, so a hold that appears between proposal and approval still blocks the move.

- Revenue history **and** outstanding AR above zero: the old account is left exactly as it is. The only field touched is `chow_current_account`.
- Otherwise: re-parent the existing account directly.

### Choosing which duplicate survives

In order: already under the Bellhaven parent → is Active → has no billing hold (so it can be moved) → has
billing history or contacts → phone or administrator matches the website → sits under the most recent prior
owner the About page names → lowest id. The rules are one list in `propose.py` (`survivor_rules`).
The card says which rule decided, and flags the pick when only a late tie-break separated the copies.
A losing copy with a billing hold is never marked duplicate; it gets a CHOW pointer.

## Judgment calls

- **Old-owner copies at a live Bellhaven address** (for example a Harborview record at the same street as the Bellhaven record) are duplicates of the surviving account: `duplicate_of_account` + `Inactive` + a note. None of them carry a billing hold; the pipeline checks each one.
- **Under Bellhaven, gone from the website, no other account at the address:** `Needs Review` with a note, parent kept. The website proves the facility left Bellhaven's list. It does not say who owns it now, so I flag it for a rep and do not guess.
- **Under Bellhaven, gone from the website, another operator's account at the same address:** ownership moved, and the new owner's account already exists. With a billing hold, the old account gets a CHOW pointer to that existing account and no new account is created. Without a hold, the SOP would allow a direct re-parent, but that would leave two accounts for one facility under the new owner. So the Bellhaven copy is marked duplicate of the existing account. This snapshot has only the billing-hold case (Sandusky).
- **A tie-break is labeled as a tie-break.** At one address (Kettering) three copies exist, none under Bellhaven, with no billing history, contacts, or phone match to separate them. The pick falls to the About page's acquisition order. Those cards are marked medium confidence and say why.
- **Two website locations at one address go to a person.** The pipeline will not guess which location an account is. The reviewer records the answer in `PINNED_MATCHES` in `config.py`, and proposals for both locations start again on the next run.
- **Street formatting is not a fix.** `Rd` vs `Road` is noise, so it is not proposed.
- **A PO Box is left alone.** The CRM has one address field and it is the billing street. One account (Ashtabula) holds a PO Box while the website shows a street address. Overwriting it could redirect billing mail, so I leave it and flag it here.
- **Care type:** the website can list two offerings and the CRM holds one. A change is proposed only when the CRM value is not among the site's offerings. Two locations (Findlay, Erie) list a second offering the CRM field cannot hold.
- **Phone and administrator are evidence only** in this version. The brief's field list is name, address, city, state, zip and care offerings, and a CRM phone can be a valid billing or corporate line. The cost: about 15 matched accounts keep a phone that differs from the website, while accounts this tool creates get the website phone. Turning phone into a proposed fix is a one-line change (`FIX_FIELDS` in `config.py`).
- **Seen, not touched.** Outside the Bellhaven scope the CRM has other oddities: accounts with no parent, care types that contradict the account name, an Inactive account with open AR. This tool has no source of truth for those, so it leaves them.

## Safe to run daily

- **Decided means decided.** Each proposal has a fingerprint built from what makes it that decision (for a re-parent: the account and the new parent; for a field fix: the account, the field and the new value; for a new account: the address and the name). A rejected fingerprint is never asked again, even if wording, evidence or an unrelated field changes.
- **Applied changes disappear on their own**, because the CRM then agrees with the website. If an applied change later shows up again, the CRM has drifted back, so it is re-opened and labeled as such.
- **Open items stay honest.** A proposal that failed, or went stale because someone edited the account, returns to the queue on the next run with fresh "before" values. A proposal the pipeline stops raising is marked superseded, and comes back if the facts return.
- **A double-click cannot write twice.** Approve first claims the proposal in one atomic database update. The second click loses. A daily run that lands in the middle of an approve leaves that proposal alone.
- **A stuck approve is visible.** If the app stops mid-write, the card stays in the queue marked as unfinished, with a "Release for retry" button. A retry is safe: creates check the address first.
- **A partial write never counts as applied.** A failed proposal is confirmed by the next run only when the CRM shows every value it would have written. Otherwise whatever is still off is proposed again.
- **A rejected CHOW does not strand the other copies.** They go to a person as Needs Review.
- **A note added by someone else is kept.** The pipeline's note line is added to whatever note the account holds at write time.
- **A broken run proposes nothing.** If the site returns nothing, fewer locations than the directory claims, far fewer than the last good run, a page it cannot read, or the CRM does not answer, the run is logged as aborted and the queue is left alone. An outage must not read as "29 facilities closed".
- **Stale guard.** Before a write, the account is re-read. If any "before" value moved, the write is refused. A duplicate or CHOW pointer is also refused if the account it would point at has itself gone inactive or points elsewhere.
- **Pointers only land on live accounts.** When a location's account needs the two-step CHOW change, other copies at that address wait a run, so nothing ever points at an old record.
- **Two-step changes resume.** If the CHOW create succeeds and the pointer fails, a retry reuses the created account.
- **Dirty data does not crash it.** Null fields, lower-case states and zip+4 are normalized on read.
- **The billing rule is checked twice:** when the proposal is built, and again on a fresh copy of the account right before the write. That covers re-parents and duplicate marks.
- **Every write is read back and logged** with request and response (`audit_log` table, History tab).

### Schedule

**The schedule I would use for this build** is cron on the machine that hosts the review app, because the
decisions live in that machine's SQLite file and the daily run must read them:

```cron
# 6:00 AM in the machine's local time zone, every day
0 6 * * *  cd /path/to/bellhaven-crm-sync && /usr/bin/python3 run_daily.py >> data/daily.log 2>&1
```

A GitHub Actions version is in [`.github/workflows/daily.yml`](.github/workflows/daily.yml) (daily at 12:00 UTC).
**Its limit, stated plainly:** a hosted runner cannot see a local SQLite file, so that workflow is the right
shape only once the decision store is a shared database (first item under "What I would build next").
Until then it proves the job runs unattended, tests first, and fails loudly on a bad scrape.

## Files

| File | Job |
|---|---|
| `config.py` | Settings and tables: care map, street words, prior owners, thresholds |
| `scrape.py` | Crawl home, About and every directory page; follow every community link; sanity guard |
| `normalize.py` | Street, zip, phone, name comparison |
| `match.py` | The match rule and the evidence signals |
| `sop.py` | The CHOW billing rule |
| `propose.py` | Matches to typed proposals with evidence and fingerprints. Read only. |
| `store.py` | SQLite: runs, proposals, decisions, audit log |
| `apply.py` | The only path that writes to the CRM |
| `app.py`, `templates/` | The review app |
| `run_daily.py` | The scheduled job. Uses a read-only CRM client, so it cannot write. |
| `tests/` | Offline tests on a saved snapshot of the site and CRM, with an in-memory fake CRM |

## What I would build next

1. **A hosted decision store** (Postgres) so the scheduled job and several reviewers share one queue.
2. **Contacts from administrators.** The website names an administrator per community. Propose contact adds and title changes the same way, with approval.
3. **Phone updates** as a proposal type.
4. **A change-log email** after each run: what was proposed, what was decided, what is waiting.
5. **Alerting** when a run aborts or the queue sits unreviewed.
6. **Ownership signals beyond one website:** state licensing data and CMS ownership files, so "gone from the site" can become "now owned by X".
