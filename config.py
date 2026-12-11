"""All settings in one place. If a rule needs to change, it most likely changes here."""
import os
from pathlib import Path

ROOT = Path(__file__).parent


def _load_dotenv():
    """Tiny .env reader so the project has no extra dependency."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()

BASE_URL = os.environ.get("BELLHAVEN_BASE_URL", "https://analyst-assessment-production.up.railway.app")
API_URL = BASE_URL + "/api/v1"
TOKEN = os.environ.get("BELLHAVEN_TOKEN", "")
DB_PATH = Path(os.environ.get("BELLHAVEN_DB", ROOT / "data" / "sync.db"))

# The parent account every website location should sit under.
PARENT_NAME = "Bellhaven Senior Living (Parent Account)"

# Fields the pipeline proposes to fix when the website and the CRM disagree.
# Phone is collected and shown as evidence. Add "phone" here to also propose phone fixes.
FIX_FIELDS = ["name", "billing_zip", "care_type"]

# The billing SOP: revenue history AND outstanding AR above this amount = billing hold (see sop.py).
BILLING_HOLD_AR_ABOVE = 0

# Website care label -> CRM care_type.
CARE_MAP = {
    "Assisted Living": "Assisted Living",
    "Memory Support": "Memory Care",
    "Short-Term Rehabilitation & Nursing": "Skilled Nursing",
    "Independent Living": "Independent Living",
}

# Operators the About page names as acquired, most recent first.
# Used only as a late tie-break when choosing which duplicate survives.
PRIOR_OWNERS = ["Cedar Trail", "Harborview"]

# Street words that mean the same thing. Long form -> short form.
STREET_WORDS = {
    "street": "st", "road": "rd", "avenue": "ave", "av": "ave", "drive": "dr",
    "lane": "ln", "boulevard": "blvd", "pike": "pk", "court": "ct", "place": "pl",
    "highway": "hwy", "parkway": "pkwy", "circle": "cir", "terrace": "ter",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
}

# Name words that mean the same thing, and filler words to ignore.
NAME_WORDS = {"rehab": "rehabilitation", "centre": "center", "&": "and"}
# "bellhaven" is the brand, so it says nothing about which facility this is.
NAME_FILLER = {"of", "at", "the", "and", "-", "bellhaven"}

# Two names count as "lookalikes" at or above this similarity (0 to 1).
LOOKALIKE_NAME_SIMILARITY = 0.6

# When the CRM street is a PO Box, the name must agree at least this much (plus city, plus phone or administrator).
PO_BOX_NAME_SIMILARITY = 0.8

# Scrape safety: abort if today's scrape has fewer than this share of the last good run.
MIN_SCRAPE_RATIO = 0.8


# A person's decision about which CRM account a website location is: {"website-slug": "account_id"}.
# Use it when two locations share one address and the pipeline sends the account to Needs Review.
# A pinned location matches only its pinned account, and no other location can match that account.
PINNED_MATCHES = {}
