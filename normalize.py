"""Make addresses, zips, phones and names comparable."""
import re
from difflib import SequenceMatcher

from config import NAME_FILLER, NAME_WORDS, STREET_WORDS


def norm_street(street):
    """'1250 Northwest Franklin Street' and '1250 NW Franklin St' -> '1250 nw franklin st'."""
    words = re.sub(r"[^a-z0-9 ]", " ", (street or "").lower()).split()
    return " ".join(STREET_WORDS.get(w, w) for w in words)


def is_po_box(street):
    return norm_street(street).startswith(("po box", "p o box"))


def norm_zip(zip_code):
    return re.sub(r"\D", "", zip_code or "")[:5]


def zip_is_swapped(a, b):
    """True when two zips differ only by two neighbouring digits swapped (45662 vs 45626)."""
    a, b = norm_zip(a), norm_zip(b)
    if len(a) != 5 or len(b) != 5 or a == b:
        return False
    diff = [i for i in range(5) if a[i] != b[i]]
    return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]


def norm_state(state):
    return (state or "").strip().upper()


def address_key(street, state, zip_code):
    """One comparable value for 'the same place'. Used wherever two records are tested for the same address."""
    return (norm_street(street), norm_state(state), norm_zip(zip_code))


def norm_phone(phone):
    return re.sub(r"\D", "", phone or "")[-10:]


def norm_city(city):
    return " ".join((city or "").lower().split())


def norm_name(name):
    text = (name or "").lower().replace("health care", "healthcare")
    words = re.sub(r"[^a-z0-9& ]", " ", text).split()
    words = [NAME_WORDS.get(w, w) for w in words if w not in NAME_FILLER]
    return " ".join(words)


def name_similarity(a, b):
    """0 to 1. Supporting evidence only. A name alone never makes a match."""
    return round(SequenceMatcher(None, norm_name(a), norm_name(b)).ratio(), 2)
