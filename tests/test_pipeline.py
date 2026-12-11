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
import threading
import time

import crm as crm_module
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
    locations[0]["care"] = ["Some Brand New Service Line"]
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
    assert summary["new"] == 0 and summary["reopened"] == 0
    assert summary["proposed_today"] == 1 and summary["rejected_skipped"] == 1   # the rejected one, not asked again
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
    assert store.get_proposal(db, rename["id"])["status"] == "superseded"     # no write was confirmed, so not "applied"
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
    crm.accounts[dup["target_account_id"]].update(lifetime_revenue=5000, outstanding_ar=4000)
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


# ---------- round two: scenarios an adversarial tester broke, now fixed ----------

def test_double_click_on_approve_creates_one_account_not_two(tmp_path, crm, monkeypatch):
    path = tmp_path / "sync.db"
    run_daily.run(db=store.connect(path), crm=crm, fetch=fixture_fetch, today=TODAY)
    create = pending(store.connect(path), "New account: Amberly Manor")
    # Switch off the second line of defence (the address check), so this test proves the claim alone is enough.
    monkeypatch.setattr(apply, "_already_at_address", lambda crm, fields: time.sleep(0.2))
    assert store.claim(store.connect(path), create["id"]) is True
    assert store.claim(store.connect(path), create["id"]) is False          # the second click loses, every time
    store.decide(store.connect(path), create["id"], "pending")
    outcomes = []

    def click():
        try:
            apply.apply_proposal(store.connect(path), crm, create["id"])
            outcomes.append("applied")
        except apply.ApplyError:
            outcomes.append("refused")

    threads = [threading.Thread(target=click) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(outcomes) == ["applied", "refused"]
    assert sum(1 for w in crm.writes if w[0] == "POST") == 1


def test_two_held_copies_never_get_a_pointer_to_an_old_record(db, crm):
    """Two billing-hold copies at Tiffin. Pointers may only ever land on the NEW Bellhaven account."""
    tiffin = crm.by_name("Bellhaven of Tiffin")
    crm.accounts["CLONE1"] = {**tiffin, "account_id": "CLONE1", "name": "Tiffin Care (old copy)"}
    run_and_decide(db, crm)                                   # day 1: creates the new account, points one copy
    run_and_decide(db, crm)                                   # day 2: points the other copy at the new account
    new = next(a for a in crm.list_accounts() if a["created_by_candidate"] and a["name"] == "Bellhaven of Tiffin")
    assert crm.get_account(tiffin["account_id"])["chow_current_account"] == new["account_id"]
    assert crm.get_account("CLONE1")["chow_current_account"] == new["account_id"]
    tiffin_pointers = [w[2]["chow_current_account"] for w in crm.writes
                       if w[1] in (tiffin["account_id"], "CLONE1") and "chow_current_account" in w[2]]
    assert tiffin_pointers == [new["account_id"], new["account_id"]]          # one write each, both to the new account


def test_two_locations_at_one_address_go_to_a_person(crm):
    locations, _ = scrape.scrape(fixture_fetch)
    portsmouth = next(l for l in locations if l["name"] == "Bellhaven of Portsmouth")
    locations.append({**portsmouth, "slug": "bellhaven-portsmouth-annex", "name": "Bellhaven Portsmouth Annex"})
    proposals, matched = propose.build_proposals(locations, crm.list_accounts(), crm.list_contacts(), TODAY)
    about_portsmouth = [p for p in proposals if p["target_account_id"] == crm.by_name("Bellhaven of Portsmouth")["account_id"]]
    assert [p["type"] for p in about_portsmouth] == ["NEEDS_REVIEW"] and "Annex" in about_portsmouth[0]["reason"]
    assert not any(p["type"] == "CREATE" and "Portsmouth" in p["title"] for p in proposals)
    assert len({p["fingerprint"] for p in proposals}) == len(proposals)


def test_pointer_is_refused_if_its_target_went_inactive_since_the_proposal(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    dup = pending(db, "Duplicate: Kettering Care Centre")
    survivor_id = dup["body"]["changes"]["duplicate_of_account"]["to"]
    crm.accounts[survivor_id].update(status="Inactive", duplicate_of_account=dup["target_account_id"])
    with pytest.raises(apply.ApplyError, match="points elsewhere"):
        apply.apply_proposal(db, crm, dup["id"])
    assert crm.writes == []


def test_off_site_account_is_not_pointed_at_an_inactive_successor(crm):
    crm.by_name("Millstone Care of Sandusky")["status"] = "Inactive"
    _, proposals, _ = build(crm)
    sandusky = next(p for p in proposals if p["target_account_id"] == crm.by_name("Bellhaven of Sandusky")["account_id"])
    assert sandusky["type"] == "NEEDS_REVIEW"


def test_applied_change_that_drifts_back_is_reopened_and_a_rejected_one_is_not(db, crm):
    run_and_decide(db, crm, reject_title="No longer on the website: Bellhaven of Coldwater")
    alliance = crm.by_name("Bellhaven Care Center of Alliance")
    assert alliance["status"] == "Needs Review"
    alliance["status"] = "Active"                              # a rep reactivates it; the site still omits it
    summary = run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today="2026-12-14")
    assert summary["reopened"] == 1 and summary["rejected_skipped"] == 1 and summary["new"] == 0
    assert [p["title"] for p in store.list_proposals(db, ["pending"])] == ["No longer on the website: Bellhaven Care Center of Alliance"]


def test_rejected_reparent_stays_rejected_when_an_unrelated_field_changes(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    zanesville = pending(db, "Cedar Trail of Zanesville")
    store.decide(db, zanesville["id"], "rejected", "sales says not yet")
    crm.accounts[zanesville["target_account_id"]]["name"] = "Bellhaven of Zanesville"      # a rep fixes the name
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today="2026-12-12")
    again = [p for p in store.list_proposals(db, ["pending"]) if p["target_account_id"] == zanesville["target_account_id"]]
    assert again == []


def test_rejected_create_stays_rejected_when_the_site_changes_the_page_slug(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    store.decide(db, pending(db, "New account: Bellhaven of Batavia")["id"], "rejected", "not a customer")
    locations, facts = scrape.scrape(fixture_fetch)
    for location in locations:
        if location["slug"] == "bellhaven-of-batavia":
            location["slug"] = "batavia-ohio"
    proposals, matched = propose.build_proposals(locations, crm.list_accounts(), crm.list_contacts(), "2026-12-12")
    summary = store.save_run(db, proposals, matched, 35, 121, facts)
    assert summary["new"] == 0 and summary["rejected_skipped"] == 1


def test_lower_case_state_and_null_fields_do_not_break_matching(db, crm):
    crm.by_name("Bellhaven of Portsmouth").update(billing_state="oh", note=None, lifetime_revenue=None)
    crm.contacts[0]["name"] = None
    summary = run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    assert summary["proposed_today"] == 28
    assert pending(db, "Portsmouth")["type"] == "UPDATE"       # still the zip fix, not a duplicate create


def test_bad_run_is_logged_as_aborted_and_leaves_the_queue_alone(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    crm.by_name(config.PARENT_NAME)["name"] = "Bellhaven (renamed)"
    with pytest.raises(run_daily.RunAborted, match="not found"):
        run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    assert store.latest_run(db)["status"] == "aborted"
    assert len(store.list_proposals(db, ["pending"])) == 28


def test_write_that_landed_with_a_different_read_back_is_confirmed_by_the_next_run(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    rename = pending(db, "Sunny Acres")
    real_update = crm.update_account

    def server_trims_the_note(account_id, fields):
        saved = real_update(account_id, fields)
        crm.accounts[account_id]["note"] = fields["note"][:20]
        return saved

    crm.update_account = server_trims_the_note
    with pytest.raises(apply.ApplyError, match="read-back differs"):
        apply.apply_proposal(db, crm, rename["id"])
    assert store.get_proposal(db, rename["id"])["status"] == "failed"
    crm.update_account = real_update
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    confirmed = store.get_proposal(db, rename["id"])
    assert confirmed["status"] == "applied" and "Confirmed by the next run" in confirmed["decision_note"]


def test_crm_client_helpers():
    assert crm_module.unwrap({"data": {"account_id": "X"}}) == {"account_id": "X"}
    assert crm_module.unwrap({"account_id": "X"}) == {"account_id": "X"}
    assert crm_module.clean_row({"name": None, "outstanding_ar": None}) == {"name": "", "outstanding_ar": 0}
    with pytest.raises(crm_module.CRMError, match="read-only"):
        crm_module.CRM(token="none", read_only=True).update_account("X", {"name": "y"})


# ---------- settings a reviewer might change live ----------

def test_adding_phone_to_fix_fields_proposes_phone_fixes(crm, monkeypatch):
    _, before, _ = build(crm)
    monkeypatch.setattr(config, "FIX_FIELDS", ["name", "billing_zip", "care_type", "phone"])
    _, after, _ = build(crm)
    phone_fixes = [p for p in after if "phone" in p["changes"] and p["type"] in ("UPDATE", "REPARENT")]
    assert not any("phone" in p["changes"] for p in before if p["type"] in ("UPDATE", "REPARENT"))
    assert len(phone_fixes) >= 10
    goshen = next(p for p in after if p["title"] == "Fix phone: Bellhaven of Goshen")
    assert goshen["changes"]["phone"] == {"from": "(517) 409-8156", "to": "(330) 405-6040"}


def test_raising_the_ar_threshold_turns_a_small_hold_into_a_direct_reparent(crm, monkeypatch):
    monkeypatch.setattr(config, "BILLING_HOLD_AR_ABOVE", 5000)
    _, proposals, _ = build(crm)
    assert titles(proposals, "CHOW_CREATE") == ["Bellhaven of Tiffin"]          # AR 12,400 still holds
    assert "Bellhaven of Marietta" in titles(proposals, "REPARENT")             # AR 3,800 no longer does


def test_care_type_is_fixed_only_when_the_crm_value_is_not_among_the_site_offerings(crm):
    crm.by_name("Bellhaven of Goshen")["care_type"] = "Skilled Nursing"         # site says Assisted Living
    crm.by_name("Bellhaven Shores of Erie")["care_type"] = "Memory Care"        # site lists Assisted + Memory: fine
    _, proposals, _ = build(crm)
    goshen = next(p for p in proposals if p["target_account_id"] == crm.by_name("Bellhaven of Goshen")["account_id"])
    assert goshen["changes"]["care_type"]["to"] == "Assisted Living"
    erie_id = crm.by_name("Bellhaven Shores of Erie")["account_id"]
    assert not any(p["target_account_id"] == erie_id for p in proposals)


def test_matched_account_that_is_inactive_is_reactivated(crm):
    crm.by_name("Bellhaven of Goshen")["status"] = "Inactive"
    _, proposals, _ = build(crm)
    goshen = next(p for p in proposals if p["target_account_id"] == crm.by_name("Bellhaven of Goshen")["account_id"])
    assert goshen["changes"]["status"] == {"from": "Inactive", "to": "Active"}


def test_app_survives_null_money_and_keeps_the_token_out_of_the_page(client, crm, monkeypatch):
    monkeypatch.setattr(config, "TOKEN", "bh_SECRET_TOKEN")
    page = client.get("/")
    assert page.status_code == 200 and b"bh_SECRET_TOKEN" not in page.data
    link = client.get("/crm/ABC123")
    assert link.status_code == 302 and link.headers["Location"].endswith("/crm/bh_SECRET_TOKEN/accounts/ABC123")


# ---------- round three: what the fixes themselves opened, found on the confirmation pass ----------

def test_daily_run_does_not_hand_out_a_proposal_whose_approve_is_in_flight(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    create = pending(db, "New account: Bellhaven of Batavia")
    assert store.claim(db, create["id"])                         # an approve has started and not finished
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    assert store.get_proposal(db, create["id"])["status"] == "applying"
    with pytest.raises(apply.ApplyError, match="in flight"):
        apply.apply_proposal(db, crm, create["id"])
    assert crm.writes == []


def test_stuck_approve_is_visible_and_can_be_released(client, crm):
    db, token = store.connect(), {"token": review_app.FORM_TOKEN}
    create = pending(db, "New account: Bellhaven of Batavia")
    store.claim(db, create["id"])                                # the app died mid-write
    queue = client.get("/").data
    assert b"Release for retry" in queue and queue.count(b'class="approve"') == 27
    client.post(f"/proposal/{create['id']}/release", data=token)
    assert store.get_proposal(db, create["id"])["status"] == "failed"
    client.post(f"/proposal/{create['id']}/approve", data=token)
    assert [w[0] for w in crm.writes] == ["POST"]


def test_partial_write_is_never_confirmed_as_applied(db, crm):
    """The API keeps the duplicate pointer but drops the status. The copy must come back, not count as done."""
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    dup = pending(db, "Duplicate: Kettering Care Centre")
    real_update = crm.update_account
    crm.update_account = lambda account_id, fields: real_update(
        account_id, {f: v for f, v in fields.items() if f != "status"})
    with pytest.raises(apply.ApplyError, match="read-back differs"):
        apply.apply_proposal(db, crm, dup["id"])
    crm.update_account = real_update
    assert crm.get_account(dup["target_account_id"])["status"] == "Active"
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today="2026-12-12")
    again = store.get_proposal(db, dup["id"])
    assert again["status"] == "pending" and list(again["body"]["changes"]) == ["status", "note"]
    apply.apply_proposal(db, crm, dup["id"])
    assert crm.get_account(dup["target_account_id"])["status"] == "Inactive"


def test_rejecting_a_chow_sends_the_other_copy_to_a_person_without_touching_its_status(db, crm):
    tiffin = crm.by_name("Bellhaven of Tiffin")
    crm.accounts["CLONE1"] = {**tiffin, "account_id": "CLONE1", "name": "Tiffin Care (old copy)"}
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    store.decide(db, pending(db, "CHOW: new Bellhaven account for Bellhaven of Tiffin")["id"], "rejected", "no")
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today="2026-12-12")
    review = pending(db, "Unresolved copy")
    assert review["type"] == "NEEDS_REVIEW" and list(review["body"]["changes"]) == ["note"]    # billing hold: note only
    apply.apply_proposal(db, crm, review["id"])
    other = crm.get_account(review["target_account_id"])
    assert other["status"] == "Active" and other["parent_id"] == tiffin["parent_id"]
    summary = run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today="2026-12-13")
    assert summary["new"] == 0 and summary["reopened"] == 0


def test_shared_address_is_resolved_by_pinning_the_location(crm, monkeypatch):
    locations, _ = scrape.scrape(fixture_fetch)
    portsmouth = next(l for l in locations if l["name"] == "Bellhaven of Portsmouth")
    locations.append({**portsmouth, "slug": "bellhaven-portsmouth-annex", "name": "Bellhaven Portsmouth Annex"})
    account_id = crm.by_name("Bellhaven of Portsmouth")["account_id"]
    monkeypatch.setattr(config, "PINNED_MATCHES", {portsmouth["slug"]: account_id})
    proposals, _ = propose.build_proposals(locations, crm.list_accounts(), crm.list_contacts(), TODAY)
    assert [p["title"] for p in proposals if p["target_account_id"] == account_id] == ["Fix billing_zip: Bellhaven of Portsmouth"]
    assert [p["title"] for p in proposals if p["type"] == "CREATE" and "Annex" in p["title"]] == ["New account: Bellhaven Portsmouth Annex"]


def test_rejected_fix_does_not_ride_back_in_with_a_different_fix(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    rename = pending(db, "Riverbend Manor")
    store.decide(db, rename["id"], "rejected", "client prefers the old name")
    crm.accounts[rename["target_account_id"]]["care_type"] = "Hospice"          # a second difference appears
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today="2026-12-12")
    about = [p for p in store.list_proposals(db, ["pending"]) if p["target_account_id"] == rename["target_account_id"]]
    assert [list(p["body"]["changes"]) for p in about] == [["care_type", "note"]]


def test_rejected_create_does_not_block_a_different_community_at_that_address(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    store.decide(db, pending(db, "New account: Bellhaven of Batavia")["id"], "rejected", "not a customer")
    locations, facts = scrape.scrape(fixture_fetch)
    next(l for l in locations if l["slug"] == "bellhaven-of-batavia")["name"] = "Harbor Lights Memory Care"
    proposals, matched = propose.build_proposals(locations, crm.list_accounts(), crm.list_contacts(), "2026-12-12")
    store.save_run(db, proposals, matched, 35, 121, facts)
    assert pending(db, "New account: Harbor Lights Memory Care")["status"] == "pending"


def test_inactive_placeholder_does_not_beat_the_live_account(crm):
    tiffin = crm.by_name("Bellhaven of Tiffin")
    crm.accounts["PLACEHOLDER"] = {**tiffin, "account_id": "PLACEHOLDER", "name": "DO NOT USE", "parent_id": "",
                                   "parent_name": "", "status": "Inactive", "lifetime_revenue": 0, "outstanding_ar": 0}
    _, proposals, _ = build(crm)
    chow = next(p for p in proposals if p["type"] == "CHOW_CREATE" and "Tiffin" in p["title"])
    assert chow["target_account_id"] == tiffin["account_id"]
    assert not any(p["target_account_id"] == "PLACEHOLDER" and p["type"] in ("REPARENT", "UPDATE") for p in proposals)


def test_note_added_by_a_rep_before_approval_is_kept(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    rename = pending(db, "Riverbend Manor")
    crm.accounts[rename["target_account_id"]]["note"] = "Rep: called the facility 12/11."
    apply.apply_proposal(db, crm, rename["id"])
    note = crm.get_account(rename["target_account_id"])["note"]
    assert note.startswith("Rep: called the facility 12/11.") and "Updated from the Bellhaven website" in note


def test_rejecting_a_reopened_proposal_keeps_that_it_was_once_applied(client, crm):
    db, token = store.connect(), {"token": review_app.FORM_TOKEN}
    review = pending(db, "Alliance")
    client.post(f"/proposal/{review['id']}/approve", data=token)
    crm.accounts[review["target_account_id"]]["status"] = "Active"
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today="2026-12-14")
    client.post(f"/proposal/{review['id']}/reject", data={**token, "note": "rep says leave it"})
    note = store.get_proposal(db, review["id"])["decision_note"]
    assert "this was applied on" in note and "rep says leave it" in note


def test_approve_that_finishes_while_a_run_is_reading_is_not_reopened(db, crm):
    run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)
    create = pending(db, "New account: Bellhaven of Batavia")

    class ApprovedMidRun:                    # the run reads the CRM, then the approve lands before the run saves
        list_contacts = crm.list_contacts

        def list_accounts(self):
            before = crm.list_accounts()
            apply.apply_proposal(db, crm, create["id"])
            return before

    summary = run_daily.run(db=db, crm=ApprovedMidRun(), fetch=fixture_fetch, today=TODAY)
    assert summary["reopened"] == 0 and store.get_proposal(db, create["id"])["status"] == "applied"
    assert run_daily.run(db=db, crm=crm, fetch=fixture_fetch, today=TODAY)["reopened"] == 0
