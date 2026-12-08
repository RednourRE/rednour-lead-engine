"""Owner check on the Jefferson PVA (free address search) and ZIP via the US Census geocoder."""
from __future__ import annotations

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
