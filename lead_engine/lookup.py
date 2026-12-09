"""Owner check on the Jefferson PVA (free address search) and ZIP via the US Census geocoder."""
from __future__ import annotations

import os
import re
import time
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup

from . import config

UA = {"User-Agent": "Mozilla/5.0 (lead-engine)"}


def pva_lookup(address: str) -> dict | None:
    """Return {'owner','parcel','assessed'} for the first PVA match, or None."""
    url = config.PVA_LISTING.format(addr=quote_plus(address))
    try:
        r = requests.get(url, headers=UA, timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        print(f"[pva] {address}: {e}")
        return None
    text = " ".join(BeautifulSoup(r.text, "html.parser").get_text(" ").split())
    m = re.search(r"Owner:?\s*([A-Z0-9&.,'/ -]{3,80}?)\s+(?:Address|Parcel ID)", text)
    pid = re.search(r"Parcel ID:?\s*([0-9A-Z]+)", text, re.I)
    val = re.search(r"Assessed Value:?\s*\$?([\d,]+)", text, re.I)
    time.sleep(0.5)  # be polite to the PVA site
    if not pid:
        return None
    return {
        "owner": m.group(1).strip() if m else "",
        "parcel": pid.group(1) if pid else "",
        "assessed": int(val.group(1).replace(",", "")) if val else None,
    }


def zip_for(address: str) -> str:
    """ZIP code for a Louisville street address via the Census geocoder ('' if unknown)."""
    url = config.CENSUS_GEOCODER.format(addr=quote_plus(f"{address}, Louisville, KY"))
    try:
        r = requests.get(url, headers=UA, timeout=30)
        matches = r.json()["result"]["addressMatches"]
        if matches:
            return matches[0]["addressComponents"].get("zip", "")
    except Exception as e:  # noqa: BLE001
        print(f"[zip] {address}: {e}")
    return ""


def names_match(a: str, b: str) -> bool:
    """Loose owner-name match: share a surname/entity word of 4+ letters."""
    def words(s: str) -> set:
        return {w for w in re.findall(r"[A-Z0-9]{4,}", s.upper())
                if w not in {"TRUST", "LIVING", "REVOCABLE", "ESTATE", "AMENDED"}}
    return bool(words(a) & words(b)) if a and b else True


SUFFIXES = {"JR", "SR", "II", "III", "IV", "V"}
NAME_NOISE = {"ET", "UX", "AL", "VIR", "ESTATE", "OF", "THE", "DECEASED", "DEC", "TRUSTEE", "TR"}


DETAIL_RE = re.compile(r"Next Property (.+?) Owner (.+?) Parcel ID ([0-9A-Z]{8,14}) Assessed Value ([\d,]+)")


def _pva_get(url: str):
    try:
        r = requests.get(url, headers=UA, timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        print(f"[pva] {url}: {e}")
        return None
    time.sleep(0.5)
    return r


def _detail(text: str) -> dict | None:
    m = DETAIL_RE.search(text)
    if not m:
        return None
    return {"address": m.group(1).strip(), "owner": m.group(2).strip(), "parcel": m.group(3),
            "assessed": int(m.group(4).replace(",", ""))}


def pva_owner_search(name: str) -> list[dict] | None:
    """PVA owner-name search -> [{'address','owner','parcel','assessed'}] read from each parcel's
    detail page (possibly empty), or None if the site could not be read, so a failure never
    looks like 'no property'."""
    r = _pva_get(config.PVA_OWNER_SEARCH.format(name=quote_plus(name)))
    if r is None:
        return None
    soup = BeautifulSoup(r.text, "html.parser")
    text = " ".join(soup.get_text(" ").split())
    one = _detail(text)
    if one:  # a single hit opens the parcel's detail page directly
        return [one]
    links = []
    for a in soup.find_all("a", href=True):
        h = a["href"]
        if "property-details" in h and "lrsn=" in h and h not in links:
            links.append(h if h.startswith("http") else "https://jeffersonpva.ky.gov" + h)
    if not links:
        if re.search(r"\b0 records found", text) or "records found" not in text:
            return []
        print(f"[pva-owner] {name}: results page had no parcel links")
        return None
    out = []
    for h in links[:25]:
        d = _pva_get(h)
        det = _detail(" ".join(BeautifulSoup(d.text, "html.parser").get_text(" ").split())) if d else None
        if det:
            out.append(det)
    return out


def _tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"[A-Z]+", s.upper()) if t not in NAME_NOISE]


def decedent_match(decedent: str, owner_field: str) -> str | None:
    """How well a clerk name ('LAST FIRST MIDDLE [SUFFIX]') matches one PVA owner field.
    Whole-token only. Returns 'exact', 'initial', 'first+last' or None. Conflicting middle
    names/initials or suffixes reject the match. Owner fields are split into people on '&'."""
    d = _tokens(decedent)
    if len(d) < 2:
        return None
    d_suf = {t for t in d if t in SUFFIXES}
    d = [t for t in d if t not in SUFFIXES]
    last, first, mids = d[0], d[1], d[2:]
    segments = [seg for seg in owner_field.upper().split("&")]
    carried_last = ""
    best = None
    for seg in segments:
        t = _tokens(seg)
        if not t:
            continue
        o_suf = {x for x in t if x in SUFFIXES}
        t = [x for x in t if x not in SUFFIXES]
        # PVA writes "FARMER JOSEPH L & SAUNDRA M": the second person inherits the surname
        if t and t[0] != last and carried_last == last and len(t) <= 3:
            t = [last] + t
        if t:
            carried_last = t[0]
        if len(t) < 2 or t[0] != last or t[1] != first:
            continue
        if d_suf and o_suf and d_suf != o_suf:
            continue
        o_mids = t[2:]
        if mids and o_mids:
            if mids[0] == o_mids[0]:
                grade = "exact"
            elif mids[0][0] == o_mids[0][0] and (len(mids[0]) == 1 or len(o_mids[0]) == 1):
                grade = "initial"
            else:
                continue  # different middle name = different person
        else:
            grade = "first+last"
        order = {"exact": 0, "initial": 1, "first+last": 2}
        if best is None or order[grade] < order[best]:
            best = grade
    return best
