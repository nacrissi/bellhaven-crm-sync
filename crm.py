"""Thin client for the CRM sandbox API. Every write is logged by the caller."""
import requests

import config


class CRMError(Exception):
    pass


def clean_row(row):
    """The API can return null. Turn null text into '' and null money into 0, so no rule has to guard for None."""
    for field, value in row.items():
        if value is None:
            row[field] = 0 if field in ("lifetime_revenue", "outstanding_ar") else ""
    return row


def unwrap(body):
    """Accept either a bare object or one wrapped as {"data": {...}}."""
    return body["data"] if isinstance(body, dict) and isinstance(body.get("data"), dict) else body


class CRM:
    def __init__(self, token=None, api_url=None, read_only=False):
        self.read_only = read_only       # the daily job uses a read-only client, so it cannot write
        self.api_url = api_url or config.API_URL
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token or config.TOKEN}"

    def _request(self, method, path, **kwargs):
        if self.read_only and method != "GET":
            raise CRMError(f"{method} {path} refused: this client is read-only.")
        try:
            response = self.session.request(method, self.api_url + path, timeout=30, **kwargs)
        except requests.RequestException as error:
            raise CRMError(f"{method} {path} -> no response: {error}") from error
        if response.status_code >= 400:
            raise CRMError(f"{method} {path} -> {response.status_code}: {response.text[:500]}")
        return response.json()

    def _list_all(self, path):
        """The API pages at 50 by default. Walk every page."""
        rows, page = [], 1
        while True:
            body = self._request("GET", path, params={"page": page, "page_size": 100})
            rows.extend(body["data"])
            if len(rows) >= body["total"] or not body["data"]:
                return rows
            page += 1

    def list_accounts(self):
        return self._list_all("/accounts")

    def list_contacts(self):
        return self._list_all("/contacts")

    def get_account(self, account_id):
        return unwrap(self._request("GET", f"/accounts/{account_id}"))

    def update_account(self, account_id, fields):
        return unwrap(self._request("PATCH", f"/accounts/{account_id}", json=fields))

    def create_account(self, fields):
        return unwrap(self._request("POST", "/accounts", json=fields))
