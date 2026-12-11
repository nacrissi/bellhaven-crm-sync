"""The pipeline against the saved snapshot: every finding, the name traps, the billing SOP, and re-run safety."""
import pytest

import apply
import app as review_app
import config
import propose
import run_daily
import scrape
import sop
import store
from conftest import fixture_fetch
from normalize import name_similarity, norm_street, zip_is_swapped

TODAY = "2026-12-11"


def build(crm):
    locations, facts = scrape.scrape(fixture_fetch)
    scrape.check_scrape(locations, facts)
    proposals, matched = propose.build_proposals(locations, crm.list_accounts(), crm.list_contacts(), TODAY)
    return locations, proposals, matched


def titles(proposals, kind):
    return sorted(p["evidence"]["account"]["name"] if p["evidence"].get("account") else p["evidence"]["site"]["name"]
                  for p in proposals if p["type"] == kind)


# ---------- normalizing ----------

def test_street_forms_compare_equal():
    assert norm_street("1250 Northwest Franklin Street") == norm_street("1250 NW Franklin St")
    assert norm_street("3313 Wilmington Pike") == norm_street("3313 Wilmington Pk")
    assert norm_street("118 Union Square Dr") != norm_street("240 Market St")


def test_swapped_zip_is_caught_but_other_zips_are_not():
    assert zip_is_swapped("45662", "45626")
    assert not zip_is_swapped("45662", "45662")
    assert not zip_is_swapped("45662", "45663")


def test_brand_word_does_not_make_names_similar():
    assert name_similarity("Bellhaven of Batavia", "Bellhaven of Marietta") < config.LOOKALIKE_NAME_SIMILARITY


# ---------- scraping ----------

def test_scrape_finds_all_35_including_the_one_missing_from_the_directory():
    locations, facts = scrape.scrape(fixture_fetch)
    assert len(locations) == 35 and facts["directory_claims"] == 34
    findlay = next(l for l in locations if l["slug"] == "bellhaven-meadows-of-findlay")
    assert findlay["found_on"] == "/" and findlay["zip"] == "45840"
    assert findlay["care"] == ["Assisted Living", "Memory Support"]


def test_short_scrape_aborts_instead_of_proposing_closures():
    locations, facts = scrape.scrape(fixture_fetch)
    with pytest.raises(scrape.ScrapeError, match="last good run"):
        scrape.check_scrape(locations[:20], {}, last_good_count=35)          # far fewer than yesterday
    with pytest.raises(scrape.ScrapeError, match="directory claims"):
        scrape.check_scrape(locations[:33], facts)                           # fewer than the site's own count
    with pytest.raises(scrape.ScrapeError, match="no locations"):
        scrape.check_scrape([], facts)
    scrape.check_scrape(locations[:34], {}, last_good_count=35)              # one closure is normal, not an outage


def test_unreadable_page_or_unknown_care_label_stops_the_run():
    with pytest.raises(scrape.ScrapeError, match="layout changed"):
        scrape.parse_detail("<html><body>maintenance</body></html>", "some-slug")
    locations, facts = scrape.scrape(fixture_fetch)
    locations[0]["care"] = ["Hospice"]
    with pytest.raises(scrape.ScrapeError, match="CARE_MAP"):
        scrape.check_scrape(locations, facts)


# ---------- the billing SOP ----------

def test_sop_gate():
    assert sop.plan_parent_change({"lifetime_revenue": 84000, "outstanding_ar": 12400}) == "chow"
    assert sop.plan_parent_change({"lifetime_revenue": 47000, "outstanding_ar": 0}) == "reparent"
    assert sop.plan_parent_change({"lifetime_revenue": 0, "outstanding_ar": 500}) == "reparent"
    assert sop.plan_parent_change({"lifetime_revenue": 0, "outstanding_ar": 0}) == "reparent"


# ---------- every finding in the snapshot ----------

def test_findings_match_the_known_answer(crm):
    _, proposals, matched = build(crm)
    assert titles(proposals, "UPDATE") == sorted([
        "Arbors at Bellhaven Dayton", "Bellhaven Health Care Center of Ashland", "Bellhaven Rehab and Nursing of Grove City",
        "Bellhaven of Portsmouth", "Bellhaven of Sycamore Ridge", "Chesterton Senior Commons",
        "Riverbend Manor Care Center", "Sunny Acres Retirement Home"])
    assert titles(proposals, "REPARENT") == sorted([
        "Bellhaven Crossings of Lima", "Bellhaven Meadows of Findlay", "Cedar Trail of Zanesville", "Kettering Senior Campus"])
    assert titles(proposals, "CHOW_CREATE") == ["Bellhaven of Marietta", "Bellhaven of Tiffin"]
    assert titles(proposals, "CHOW_LINK") == ["Bellhaven of Sandusky"]
    assert titles(proposals, "CREATE") == sorted([
        "Amberly Manor", "Bellhaven at Union Square", "Bellhaven of Batavia", "Bellhaven of Carlisle"])
    assert titles(proposals, "DUPLICATE") == sorted([
        "Bellhaven of Owosso", "Cedar Trail of Monroe", "Monroe Gardens Care Center", "Harborview Nursing & Rehab of Port Clinton",
        "Harborview Shores of Erie", "Kettering Care Centre", "Kettering Nursing & Rehabilitation"])
    assert titles(proposals, "NEEDS_REVIEW") == ["Bellhaven Care Center of Alliance", "Bellhaven of Coldwater"]
    assert len(proposals) == 28
    assert len({p["fingerprint"] for p in proposals}) == 28
    assert sum(1 for row in matched if not row["actions"]) == 13     # clean matches, nothing to do


def test_name_traps_never_match(crm):
    _, proposals, _ = build(crm)
    touched = {p["target_account_id"] for p in proposals}
    for trap in ["Amberly Manor", "Union Square Senior Living", "Maplewood Senior Care Center"]:
        assert crm.by_name(trap)["account_id"] not in touched, trap
    # ...and the trap is shown to the reviewer as looked-at-and-rejected.
    amberly = next(p for p in proposals if p["title"] == "New account: Amberly Manor")
    assert "Colorado Springs" in [l["account"]["billing_city"] for l in amberly["evidence"]["lookalikes"]]


def test_po_box_account_still_matches_on_phone_and_administrator(crm):
    _, _, matched = build(crm)
    row = next(r for r in matched if r["location"]["name"] == "Bellhaven of Ashtabula")
    assert row["account"]["billing_street"] == "PO Box 517" and row["actions"] == []


def test_owosso_duplicate_keeps_the_copy_the_website_confirms(crm):
    _, proposals, _ = build(crm)
    dup = next(p for p in proposals if p["type"] == "DUPLICATE" and "Owosso" in p["title"])
    survivor = crm.get_account(dup["changes"]["duplicate_of_account"]["to"])
    assert survivor["phone"] == "(734) 503-1363"       # the phone on the website
    assert dup["changes"]["status"]["to"] == "Inactive"


def test_sandusky_points_at_the_existing_millstone_account_and_creates_nothing(crm):
    _, proposals, _ = build(crm)
    link = next(p for p in proposals if p["type"] == "CHOW_LINK")
    assert set(link["changes"]) == {"chow_current_account"}
    assert link["changes"]["chow_current_account"]["to"] == crm.by_name("Millstone Care of Sandusky")["account_id"]


# ---------- approving, and running again ----------

def run_and_decide(db, crm, reject_title=None):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    for proposal in store.list_proposals(db, ["pending"]):
        if proposal["title"] == reject_title:
            store.decide(db, proposal["id"], "rejected", "test")
        else:
            apply.apply_proposal(db, crm, proposal["id"])


def test_billing_hold_accounts_are_left_exactly_as_they_were(db, crm):
    before = {name: crm.by_name(name) | {} for name in ["Bellhaven of Marietta", "Bellhaven of Tiffin", "Bellhaven of Sandusky"]}
    ids = {name: a["account_id"] for name, a in before.items()}
    run_and_decide(db, crm)
    for name, old in before.items():
        new = crm.get_account(ids[name])
        changed = {f for f in old if old[f] != new[f]}
        assert changed == {"chow_current_account"}, (name, changed)
        target = crm.get_account(new["chow_current_account"])
        assert norm_street(target["billing_street"]) == norm_street(old["billing_street"])
    assert crm.get_account(crm.get_account(ids["Bellhaven of Tiffin"])["chow_current_account"])["parent_name"] == config.PARENT_NAME


def test_end_state_one_active_bellhaven_account_per_website_location(db, crm):
    run_and_decide(db, crm)
    locations, _ = scrape.scrape(fixture_fetch)
    bellhaven_id = crm.by_name(config.PARENT_NAME)["account_id"]
    for location in locations:
        live = [a for a in crm.list_accounts()
                if a["parent_id"] == bellhaven_id and a["status"] == "Active"
                and not a["duplicate_of_account"]
                and a["billing_state"] == location["state"] and a["name"] == location["name"]]
        assert len(live) == 1, (location["name"], [a["account_id"] for a in live])
    created = [a for a in crm.list_accounts() if a["created_by_candidate"]]
    assert len(created) == 6            # 4 new locations + 2 CHOW accounts. No strays.


def test_second_run_proposes_nothing_new(db, crm):
    run_and_decide(db, crm, reject_title="No longer on the website: Bellhaven of Coldwater")
    writes_after_first = len(crm.writes)
    summary = run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today="2026-12-12")
    assert summary["new"] == 0
    assert summary["proposed_today"] == 1 and summary["already_decided_skipped"] == 1   # the rejected one, not reopened
    assert store.list_proposals(db, ["pending"]) == []
    assert len(crm.writes) == writes_after_first      # the daily run itself never writes


def test_stale_proposal_is_refused(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    rename = next(p for p in store.list_proposals(db, ["pending"]) if p["title"] == "Fix name: Riverbend Manor Care Center")
    crm.accounts[rename["target_account_id"]]["name"] = "Changed by someone else"
    with pytest.raises(apply.ApplyError, match="Stale"):
        apply.apply_proposal(db, crm, rename["id"])
    assert crm.writes == []


def test_reparent_is_refused_if_a_billing_hold_appeared_since_the_proposal(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    lima = next(p for p in store.list_proposals(db, ["pending"]) if "Lima" in p["title"])
    crm.accounts[lima["target_account_id"]]["outstanding_ar"] = 2500
    with pytest.raises(apply.ApplyError, match="Billing hold"):
        apply.apply_proposal(db, crm, lima["id"])
    assert crm.writes == []


def test_chow_create_retry_does_not_create_a_second_account(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    chow = next(p for p in store.list_proposals(db, ["pending"]) if "Tiffin" in p["title"])
    real_update, calls = crm.update_account, {"n": 0}

    def fail_once(account_id, fields):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("network blip")
        return real_update(account_id, fields)

    crm.update_account = fail_once
    with pytest.raises(apply.ApplyError):
        apply.apply_proposal(db, crm, chow["id"])
    apply.apply_proposal(db, crm, chow["id"])           # retry
    assert sum(1 for w in crm.writes if w[0] == "POST") == 1


# ---------- recovery: failed, stale and returning proposals ----------

def pending(db, text):
    return next(p for p in store.list_proposals(db, ["pending", "failed"]) if text in p["title"])


def test_stale_proposal_recovers_after_a_rerun(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    rename = pending(db, "Riverbend Manor")
    crm.accounts[rename["target_account_id"]]["name"] = "Riverbend Manor (edited by a rep)"
    with pytest.raises(apply.ApplyError, match="Stale"):
        apply.apply_proposal(db, crm, rename["id"])
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    again = store.get_proposal(db, rename["id"])
    assert again["status"] == "pending" and again["body"]["changes"]["name"]["from"] == "Riverbend Manor (edited by a rep)"
    apply.apply_proposal(db, crm, rename["id"])
    assert crm.get_account(rename["target_account_id"])["name"] == "Bellhaven of Chagrin Falls"


def test_proposal_that_disappears_then_returns_is_queued_again(db, crm):
    locations, facts = scrape.scrape(fixture_fetch)
    proposals, matched = propose.build_proposals(locations, crm.list_accounts(), crm.list_contacts(), TODAY)
    without_zip_fix = [p for p in proposals if "Portsmouth" not in p["title"]]
    store.save_run(db, proposals, matched, 35, 121, facts)
    store.save_run(db, without_zip_fix, matched, 35, 121, facts)
    assert len(store.list_proposals(db, ["pending"])) == 27 and len(store.list_proposals(db, ["superseded"])) == 1
    store.save_run(db, proposals, matched, 35, 121, facts)
    assert len(store.list_proposals(db, ["pending"])) == 28 and store.list_proposals(db, ["superseded"]) == []


def test_write_that_landed_but_reported_failure_clears_on_the_next_run(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    rename = pending(db, "Sunny Acres")
    real_update = crm.update_account

    def lands_then_times_out(account_id, fields):
        real_update(account_id, fields)
        raise RuntimeError("timeout after the write landed")

    crm.update_account = lands_then_times_out
    with pytest.raises(apply.ApplyError):
        apply.apply_proposal(db, crm, rename["id"])
    assert store.get_proposal(db, rename["id"])["status"] == "failed"
    crm.update_account = real_update
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    assert store.get_proposal(db, rename["id"])["status"] == "superseded"     # the CRM already agrees
    assert len(store.list_proposals(db, ["pending", "failed"])) == 27


def test_chow_progress_survives_a_failed_second_step(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    chow = pending(db, "Marietta")

    def always_fail(account_id, fields):
        raise RuntimeError("network down")

    real_update, crm.update_account = crm.update_account, always_fail
    with pytest.raises(apply.ApplyError):
        apply.apply_proposal(db, crm, chow["id"])
    saved = store.get_proposal(db, chow["id"])
    assert saved["status"] == "failed" and saved["result"]["new_account_id"].startswith("NEW")
    crm.update_account = real_update
    result = apply.apply_proposal(db, crm, chow["id"])
    assert result["new_account_id"] == saved["result"]["new_account_id"]
    assert sum(1 for w in crm.writes if w[0] == "POST") == 1


# ---------- billing-hold paths that this snapshot does not contain ----------

def test_losing_copy_with_a_billing_hold_gets_a_pointer_not_a_duplicate_mark(crm):
    crm.by_name("Monroe Gardens Care Center").update(lifetime_revenue=40000, outstanding_ar=900)
    _, proposals, _ = build(crm)
    monroe = [p for p in proposals if p["target_account_id"] == crm.by_name("Monroe Gardens Care Center")["account_id"]]
    assert [p["type"] for p in monroe] == ["CHOW_LINK"] and set(monroe[0]["changes"]) == {"chow_current_account"}


def test_clean_copy_is_moved_and_hold_copy_is_pointed_at_it(crm):
    """Three Kettering copies, none under Bellhaven. If one has a billing hold, move a clean one instead of creating."""
    crm.by_name("Kettering Senior Campus").update(lifetime_revenue=90000, outstanding_ar=4000)
    _, proposals, _ = build(crm)
    kettering = {p["evidence"]["account"]["name"]: p["type"] for p in proposals
                 if (p["evidence"].get("site") or {}).get("name") == "Bellhaven of Kettering"}
    assert kettering == {"Kettering Care Centre": "REPARENT", "Kettering Senior Campus": "CHOW_LINK",
                         "Kettering Nursing & Rehabilitation": "DUPLICATE"}


def test_off_site_account_without_a_hold_is_superseded_by_the_account_at_its_address(crm):
    crm.by_name("Bellhaven of Sandusky")["outstanding_ar"] = 0
    _, proposals, _ = build(crm)
    sandusky = next(p for p in proposals if p["target_account_id"] == crm.by_name("Bellhaven of Sandusky")["account_id"])
    assert sandusky["type"] == "DUPLICATE"
    assert sandusky["changes"]["duplicate_of_account"]["to"] == crm.by_name("Millstone Care of Sandusky")["account_id"]


def test_duplicate_mark_is_refused_if_a_billing_hold_appeared_since_the_proposal(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    dup = pending(db, "Harborview Shores of Erie")
    crm.accounts[dup["target_account_id"]].update(lifetime_revenue=5000, outstanding_ar=100)
    with pytest.raises(apply.ApplyError, match="Billing hold"):
        apply.apply_proposal(db, crm, dup["id"])
    assert crm.writes == []


def test_duplicate_note_names_the_survivor_by_its_final_name(crm):
    _, proposals, _ = build(crm)
    dup = next(p for p in proposals if p["title"].startswith("Duplicate: Kettering Care Centre"))
    assert "(Bellhaven of Kettering)" in dup["changes"]["note"]["to"]


# ---------- the review app ----------

@pytest.fixture
def client(tmp_path, monkeypatch, crm):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "sync.db")
    monkeypatch.setattr(review_app, "CRM", lambda: crm)
    run_daily.run(db=store.connect(), crm=crm, fetch=fixture_fetch, today=TODAY)
    return review_app.app.test_client()


def test_app_pages_render(client):
    queue = client.get("/")
    assert queue.status_code == 200 and queue.data.count(b'class="approve"') == 28
    assert client.get("/matched").status_code == 200 and client.get("/history").status_code == 200


def test_app_refuses_a_post_without_the_form_token(client, crm):
    proposal = pending(store.connect(), "Riverbend Manor")
    assert client.post(f"/proposal/{proposal['id']}/approve").status_code == 400
    assert crm.writes == []


def test_app_approve_writes_and_reject_does_not(client, crm):
    db, token = store.connect(), {"token": review_app.FORM_TOKEN}
    rename, review = pending(db, "Riverbend Manor"), pending(db, "Coldwater")
    client.post(f"/proposal/{rename['id']}/approve", data=token)
    client.post(f"/proposal/{review['id']}/reject", data={**token, "note": "sales says still ours"})
    assert [w[0] for w in crm.writes] == ["PATCH"]
    assert crm.get_account(rename["target_account_id"])["name"] == "Bellhaven of Chagrin Falls"
    assert store.get_proposal(db, review["id"])["status"] == "rejected"
    assert client.get("/history").data.count(b"sales says still ours") == 1
