"""The change-of-ownership (CHOW) billing rule. Used when proposing AND again when writing.

SOP: when an account needs a different parent, check lifetime_revenue and outstanding_ar first.
  - revenue history AND outstanding AR > 0  -> billing needs the old account preserved.
        Do NOT change its parent. Create (or find) the account under the right parent
        and set chow_current_account on the OLD account to that account's id.
  - no revenue history, or no outstanding AR -> re-parent the existing account directly.
"""
import config


def has_billing_hold(account):
    """True when billing needs this account preserved exactly as it is."""
    revenue, ar = account.get("lifetime_revenue") or 0, account.get("outstanding_ar") or 0
    return revenue > 0 and ar > config.BILLING_HOLD_AR_ABOVE


def plan_parent_change(account):
    """Returns 'chow' or 'reparent' for an account that needs a different parent."""
    return "chow" if has_billing_hold(account) else "reparent"


def explain(account):
    revenue, ar = account.get("lifetime_revenue") or 0, account.get("outstanding_ar") or 0
    if has_billing_hold(account):
        return (f"Lifetime revenue ${revenue:,.0f} and outstanding AR ${ar:,.0f}. "
                "Billing hold: the old account stays exactly as it is and gets a CHOW pointer.")
    return (f"Lifetime revenue ${revenue:,.0f}, outstanding AR ${ar:,.0f}. "
            "No billing hold: safe to change this account directly.")
