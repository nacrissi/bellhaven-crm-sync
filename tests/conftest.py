"""Offline test kit: the saved website pages, the saved CRM export, and an in-memory fake CRM.

Tests never touch the real sandbox. Every write to the real CRM lands in graded data.
"""
import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
FIXTURES = Path(__file__).parent / "fixtures"

import store  # noqa: E402


def fixture_fetch(path):
    """Serve the saved site snapshot instead of the live website."""
    site = FIXTURES / "site"
    if path == "/":
        return (site / "_home.html").read_text()
    if path == "/about":
        return (site / "_about.html").read_text()
    if path == "/communities":
        return (site / "_communities_p1.html").read_text()
    if path.startswith("/communities?page="):
        return (site / f"_communities_p{path.split('=')[1]}.html").read_text()
    return (site / f"{path.rsplit('/', 1)[1]}.html").read_text()


class FakeCRM:
    """Behaves like the sandbox API, in memory."""

    def __init__(self):
        self.accounts = {a["account_id"]: a for a in json.loads((FIXTURES / "accounts.json").read_text())["data"]}
        self.contacts = json.loads((FIXTURES / "contacts.json").read_text())["data"]
        self.writes = []

    def list_accounts(self):
        return copy.deepcopy(list(self.accounts.values()))

    def list_contacts(self):
        return copy.deepcopy(self.contacts)

    def get_account(self, account_id):
        return copy.deepcopy(self.accounts[account_id])

    def _sync_parent_name(self, account):
        parent = self.accounts.get(account.get("parent_id") or "")
        account["parent_name"] = parent["name"] if parent else ""

    def update_account(self, account_id, fields):
        self.writes.append(("PATCH", account_id, dict(fields)))
        self.accounts[account_id].update(fields)
        self._sync_parent_name(self.accounts[account_id])
        return self.get_account(account_id)

    def create_account(self, fields):
        account_id = f"NEW{len(self.accounts):04d}"
        self.writes.append(("POST", account_id, dict(fields)))
        account = {"account_id": account_id, "name": "", "parent_id": "", "parent_name": "", "billing_street": "",
                   "billing_city": "", "billing_state": "", "billing_zip": "", "care_type": "", "status": "Active",
                   "phone": "", "lifetime_revenue": 0, "outstanding_ar": 0, "chow_current_account": "",
                   "duplicate_of_account": "", "note": "", "created_by_candidate": True}
        account.update(fields)
        self.accounts[account_id] = account
        self._sync_parent_name(account)
        return self.get_account(account_id)

    def by_name(self, name):
        found = [a for a in self.accounts.values() if a["name"] == name]
        assert len(found) == 1, f"{len(found)} accounts named {name}"
        return found[0]


@pytest.fixture(autouse=True)
def pinned_rules(monkeypatch):
    """Tests pin the rule settings they were written for, so a live change to config.py does not break them.
    A test that wants a different setting sets it itself."""
    import config
    monkeypatch.setattr(config, "FIX_FIELDS", ["name", "billing_zip", "care_type"])
    monkeypatch.setattr(config, "BILLING_HOLD_AR_ABOVE", 0)


@pytest.fixture
def crm():
    return FakeCRM()


@pytest.fixture
def db():
    return store.connect(":memory:")
