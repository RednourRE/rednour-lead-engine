"""Jefferson County Clerk (search.jeffersondeeds.com) scraper.

Logs in with Garrett's account, runs Instrument Type searches for a date range,
and returns one dict per hit-list row. Uses a real headless browser (Playwright)
because the site is a form-driven PHP app."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from playwright.sync_api import Page, sync_playwright

from . import config


class ClerkLoginError(RuntimeError):
    pass


@dataclass
class Filing:
    grantors: list[str]
    grantees: list[str]
    legal: str
    date: str          # MM/DD/YYYY
    book: str          # e.g. "L 2975 368"
    doc_type: str      # e.g. "BLDG & HOUSING"
    extra: dict = field(default_factory=dict)


BOOK_RE = re.compile(r"\b[A-Z]{1,2}\s+\d{3,5}\s+\d{1,5}\b")
DATE_RE = re.compile(r"\b\d{2}/\d{2}/\d{4}\b")


def _login(page: Page) -> None:
    page.goto(f"{config.CLERK_BASE}/login.php", wait_until="domcontentloaded")
    if "index.php" in page.url and "Signed in as" in page.content():
        return
    page.get_by_label(re.compile("Username", re.I)).fill(config.CLERK_USERNAME)
    page.get_by_label(re.compile("Password", re.I)).fill(config.CLERK_PASSWORD)
    page.get_by_role("button", name=re.compile("Sign In", re.I)).click()
    page.wait_for_load_state("domcontentloaded")
    body = page.inner_text("body")
    if "Signed in as" not in body:
        msg = "Invalid username or password" if "Invalid" in body else body[:200]
        raise ClerkLoginError(f"Clerk login failed: {msg}")


def _search(page: Page, types: list[str], start: str, end: str) -> list[Filing]:
    page.goto(f"{config.CLERK_BASE}/insttype.php", wait_until="domcontentloaded")
    selects = page.locator("select")
    for i, t in enumerate(types[:3]):
        selects.nth(i).select_option(label=t)
    page.get_by_label(re.compile("Start Date", re.I)).fill(start)
    page.get_by_label(re.compile("End Date", re.I)).fill(end)
    page.keyboard.press("Escape")
    page.get_by_role("button", name=re.compile("Execute Search", re.I)).click()
    page.wait_for_load_state("domcontentloaded")
    if "HIT LIST" not in page.inner_text("body").upper():
        return []
    return _parse_hits(page)


def _cell_lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines()
            if ln.strip() and ln.strip().upper() not in {"MORE", "VIEW", "DETAILS"}]


def _parse_hits(page: Page) -> list[Filing]:
    out: list[Filing] = []
    for row in page.locator("table tr").all():
        cells = row.locator("td").all()
        if len(cells) < 8:
            continue
        texts = [c.inner_text() for c in cells]
        # Columns: Image? | Details | Grantor/Debtor | Grantee | Legal | Date | Book | Type | Xref
        date = next((t.strip() for t in texts if DATE_RE.fullmatch(t.strip())), "")
        book = next((t.strip() for t in texts if BOOK_RE.fullmatch(t.strip())), "")
        if not date or not book:
            continue
        idx_date = [t.strip() for t in texts].index(date)
        grantors = _cell_lines(texts[idx_date - 3]) if idx_date >= 3 else []
        grantees = _cell_lines(texts[idx_date - 2]) if idx_date >= 2 else []
        legal = " ".join(_cell_lines(texts[idx_date - 1]))
        doc_type = texts[idx_date + 2].strip() if len(texts) > idx_date + 2 else ""
        out.append(Filing(grantors, grantees, legal, date, book, doc_type))
    return out


def fetch_filings(start: str, end: str) -> list[Filing]:
    """start/end as MM/DD/YYYY. Returns all filings across config.SEARCHES, deduped by book."""
    if not config.CLERK_USERNAME or not config.CLERK_PASSWORD:
        raise ClerkLoginError("CLERK_USERNAME / CLERK_PASSWORD secrets are not set")
    seen: dict[str, Filing] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(45_000)
        _login(page)
        for types in config.SEARCHES:
            try:
                for f in _search(page, types, start, end):
                    seen.setdefault(f.book, f)
            except Exception as e:  # one bad search shouldn't kill the run
                print(f"[clerk] search {types} failed: {e}")
        browser.close()
    return list(seen.values())
