"""Pull every Bellhaven location from the website.

The directory is not the whole truth: a community can be linked from the home page
and missing from the directory. So we crawl the home page, the About page and every
directory page, and follow every /communities/<slug> link we see anywhere.
"""
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import config

DETAIL_LINK = re.compile(r"^/communities/([a-z0-9-]+)$")
PAGER_LINK = re.compile(r"^/communities\?page=(\d+)$")
CITY_LINE = re.compile(r"^(?P<city>.+),\s*(?P<state>[A-Z]{2})\s+(?P<zip>\d{5})(-\d{4})?$")


class ScrapeError(Exception):
    """The scrape cannot be trusted. The pipeline stops and proposes nothing."""


def http_fetch(path):
    """GET a site path, with two retries. Returns the HTML text."""
    url = urljoin(config.BASE_URL, path)
    last_error = None
    for attempt in range(3):
        try:
            response = requests.get(url, timeout=30)
            response.raise_for_status()
            return response.text
        except requests.RequestException as error:
            last_error = error
            time.sleep(1 + attempt)
    raise ScrapeError(f"Could not fetch {url}: {last_error}")


def parse_detail(html, slug):
    """One community page -> one location dict. Any page we cannot read stops the run."""
    try:
        return _parse_detail(html, slug)
    except (AttributeError, KeyError, IndexError) as error:
        raise ScrapeError(f"The page layout changed on /communities/{slug}: {error!r}") from error


def _parse_detail(html, slug):
    soup = BeautifulSoup(html, "html.parser")
    wrap = soup.select_one("div.wrap")
    name = wrap.find("h1").get_text(strip=True)
    fields = {dt.get_text(strip=True): dt.find_next_sibling("dd") for dt in wrap.select("dl.detail dt")}

    address_lines = [line.strip() for line in fields["Address"].get_text("\n").split("\n") if line.strip()]
    city_match = CITY_LINE.match(address_lines[-1]) if len(address_lines) >= 2 else None
    if not city_match:
        raise ScrapeError(f"Could not read the address on /communities/{slug}: {address_lines}")

    def text_of(label):
        return fields[label].get_text(strip=True) if label in fields else ""

    return {
        "slug": slug,
        "url": f"{config.BASE_URL}/communities/{slug}",
        "name": name,
        "street": " ".join(address_lines[:-1]),
        "city": city_match["city"].strip(),
        "state": city_match["state"],
        "zip": city_match["zip"],
        "care": [badge.get_text(strip=True) for badge in fields["Care Offerings"].select(".badge")],
        "administrator": text_of("Administrator"),
        "phone": text_of("Phone"),
    }


def scrape(fetch=http_fetch):
    """Crawl the site. Returns (locations, facts). `fetch` is swappable so tests run offline."""
    to_visit, seen_pages, slugs, found_on = ["/", "/about", "/communities"], set(), {}, {}
    listed_count = None

    while to_visit:
        path = to_visit.pop(0)
        if path in seen_pages:
            continue
        seen_pages.add(path)
        html = fetch(path)
        soup = BeautifulSoup(html, "html.parser")
        claimed = re.search(r"(\d+) communities listed", soup.get_text(" "))
        if claimed:
            listed_count = int(claimed.group(1))
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if PAGER_LINK.match(href) and href not in seen_pages:
                to_visit.append(href)
            detail = DETAIL_LINK.match(href)
            if detail:
                slugs.setdefault(detail.group(1), path)

    locations = []
    for slug, first_seen_on in sorted(slugs.items()):
        location = parse_detail(fetch(f"/communities/{slug}"), slug)
        location["found_on"] = first_seen_on
        locations.append(location)

    facts = {"pages_crawled": sorted(seen_pages), "directory_claims": listed_count, "found": len(locations)}
    return locations, facts


def check_scrape(locations, facts, last_good_count=None):
    """Refuse a scrape that looks broken. A site outage must never read as 'facilities closed'."""
    count = len(locations)
    if count == 0:
        raise ScrapeError("The scrape found no locations.")
    if facts.get("directory_claims") and count < facts["directory_claims"]:
        raise ScrapeError(f"The directory claims {facts['directory_claims']} communities; the scrape found {count}.")
    if last_good_count and count < last_good_count * config.MIN_SCRAPE_RATIO:
        raise ScrapeError(f"The scrape found {count} locations; the last good run had {last_good_count}.")
    for location in locations:
        unknown = [c for c in location["care"] if c not in config.CARE_MAP]
        if unknown:
            raise ScrapeError(f"Unknown care offering {unknown} on {location['slug']}. Add it to CARE_MAP in config.py.")
