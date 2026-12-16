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


# ---------------------------------------------------------------------------
# Kentucky Secretary of State: the people behind an LLC / corporation owner
# ---------------------------------------------------------------------------
SOS_BASE = "https://sosbes.sos.ky.gov/BusSearchNProfile/"
ENTITY_SUFFIX = {"LLC", "L", "C", "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LTD",
                 "LP", "LLP", "PLLC", "PSC", "THE", "OF", "KY", "KENTUCKY"}
AGENT_SERVICES = ["CORPORATION SERVICE", "CT CORPORATION", "C T CORPORATION", "REGISTERED AGENTS",
                  "REGISTERED AGENT SOLUTIONS", "NORTHWEST REGISTERED", "COGENCY", "NATIONAL REGISTERED",
                  "INCORP SERVICES", "UNITED STATES CORPORATION", "LEGALINC", "VCORP", "URS AGENTS",
                  "CAPITOL CORPORATE", "INCORPORATING SERVICES", "BUSINESS FILINGS", "HARBOR COMPLIANCE"]
_sos_cache: dict[str, dict | None] = {}


def _sos_norm(name: str) -> str:
    words = re.findall(r"[A-Z0-9]+", name.upper().replace("&", " AND "))
    return " ".join(w for w in words if w not in ENTITY_SUFFIX)


def _form_fields(soup) -> dict:
    data = {}
    for el in soup.select("form input, form select"):
        n = el.get("name")
        if not n or el.get("type") in ("submit", "button", "image"):
            continue
        if el.get("type") == "checkbox" and not el.has_attr("checked"):
            continue
        if el.name == "select":
            opt = el.find("option", selected=True) or el.find("option")
            data[n] = opt.get("value", "") if opt else ""
        else:
            data[n] = el.get("value", "")
    return data


def _sos_people(sess, url: str, button: str, label: str, prefix: str) -> list[tuple[str, str]]:
    r = sess.get(url, timeout=30)
    soup = BeautifulSoup(r.text, "html.parser")
    data = _form_fields(soup)
    data[f"ctl00$MainContent${button}"] = label
    r = sess.post(url, data=data, timeout=30)
    soup = BeautifulSoup(r.text, "html.parser")
    # pair each title with its officer by row number (a row can be missing one of the two)
    titles = {el["id"].rsplit("_", 1)[-1]: el.get_text(" ", strip=True)
              for el in soup.select(f"[id^=MainContent_{prefix}_LblTitle_]")}
    names = {el["id"].rsplit("_", 1)[-1]: el.get_text(" ", strip=True)
             for el in soup.select(f"[id^=MainContent_{prefix}_LbOfficer_]")}
    out, seen = [], set()
    for i in sorted(set(titles) | set(names), key=lambda x: int(x) if x.isdigit() else 0):
        t, n = titles.get(i, ""), names.get(i, "")
        if t.upper() == "REGISTERED AGENT":
            continue
        key = (t.upper(), n.upper())
        if n and key not in seen:
            seen.add(key)
            out.append((t, " ".join(w.capitalize() if w.isupper() and len(w) > 2 else w for w in n.split())))
    return out


def sos_lookup(*names: str) -> dict | None:
    """Kentucky SOS business search for an LLC/corp owner. Tries each name given (clerk owner, PVA
    owner) and returns {'name','status','org','agent','agent_service','office','officers','initial',
    'url'} for the best matching filing, {} if nothing matched, or None if the site didn't answer."""
    names = [n for n in dict.fromkeys(n.strip() for n in names if n and n.strip())]
    key = "|".join(names).upper()
    if key in _sos_cache:
        return _sos_cache[key]
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0 (rednour-lead-engine)"})
    best = None
    try:
        for name in names:
            want = _sos_norm(name)
            if len(want) < 3:
                continue
            r = sess.get(SOS_BASE + "Search.aspx", timeout=30)
            soup = BeautifulSoup(r.text, "html.parser")
            data = _form_fields(soup)
            data["ctl00$MainContent$txtSearch"] = want
            data["ctl00$MainContent$BSearch"] = "Search"
            r = sess.post(SOS_BASE + "Search.aspx", data=data, timeout=30)
            soup = BeautifulSoup(r.text, "html.parser")
            rows = []
            if "Profile.aspx" in r.url:
                # exactly one match: the site skips the results list and opens the company page
                ptxt = " ".join(soup.get_text(" ").split())
                ptxt = ptxt[max(ptxt.find("General Information"), 0):]
                nm = re.search(r"Organization Number\s+(\S+)\s+Name\s+(.+?)\s+(?:Name in|Profit or)", ptxt)
                st = re.search(r"Status\s+([A-Z] - \w+)", ptxt)
                if nm:
                    got = _sos_norm(nm.group(2))
                    if got == want or got.startswith(want) or want.startswith(got):
                        rows.append((0 if got == want else 1, 0, [nm.group(2), nm.group(1),
                                     st.group(1) if st else "", ""], r.url))
            for tr in soup.select("#MainContent_gvSearchResults tr"):
                a = tr.select_one("a[id*=HlName]")
                cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if not a or len(cells) < 4 or "Assumed Name" in cells[3]:
                    continue
                got = _sos_norm(cells[0])
                # PVA/clerk names are often cut off ("THIRD STREET LOUISVILLE MULT"), so a prefix match counts
                exact = got == want
                if not (exact or got.startswith(want) or want.startswith(got)):
                    continue
                rows.append((0 if exact else 1, 0 if cells[2].startswith("A") else 1, cells, a["href"]))
            time.sleep(0.7)
            if rows:
                rows.sort(key=lambda x: (x[0], x[1]))
                best = rows[0]
                break
        if not best:
            _sos_cache[key] = {}
            return {}
        _, _, cells, href = best
        url = href if href.startswith("http") else SOS_BASE + href.lstrip("/")
        url = url.replace("Profile.aspx/?", "Profile.aspx?")
        r = sess.get(url, timeout=30)
        text = " ".join(BeautifulSoup(r.text, "html.parser").get_text(" ").split())
        text = text[max(text.find("General Information"), 0):]  # skip the left menu ("Registered Agent Search")
        agent = re.search(r"Registered Agent\s+(.+?)(?:\s+Authorized Shares|\s+Kentucky Unbridled|\s+Show Images|$)", text)
        office = re.search(r"Principal Office\s+(.+?)\s+Registered Agent", text)
        agent_txt = re.sub(r"(\s*Loading\.\.\.)+", "", agent.group(1)).strip() if agent else ""
        officers = _sos_people(sess, url, "BtnCurrent", "Show Current Officers", "rptCurrentOfficers")
        initial = [] if officers else _sos_people(sess, url, "BtnInitial", "Show Initial Officers", "rptInitialOfficers")
        res = {"name": cells[0], "org": cells[1], "status": cells[2], "url": url,
               "agent": agent_txt[:120], "agent_service": any(s in agent_txt.upper() for s in AGENT_SERVICES),
               "office": office.group(1).strip()[:120] if office else "",
               "officers": officers, "initial": initial}
    except requests.RequestException as e:
        print(f"[sos] {names}: {e}")
        return None
    _sos_cache[key] = res
    return res


def sos_line(res: dict | None) -> str:
    """One Slack mrkdwn line naming the people to Forewarn."""
    if res is None:
        return "*KY SOS:* site didn't answer — look the LLC up on sos.ky.gov"
    if not res:
        return "*KY SOS:* no Kentucky filing found under this name — try the mailing address / PVA owner"
    people = res["officers"] or res["initial"]
    who = " · ".join(f"{t}: *{n}*" for t, n in people[:5]) if people else "no officers on file"
    if not res["officers"] and res["initial"]:
        who += " _(organizers at filing — no current officers listed)_"
    agent = res["agent"] or "n/a"
    if res["agent_service"]:
        agent += " _(paid agent service, not a decision-maker)_"
    status = res["status"].split(" - ")[-1] if res["status"] else ""
    return (f"*People to Forewarn (KY SOS):* {who}\n"
            f"*Registered agent:* {agent} · *Status:* {status} · <{res['url']}|SOS profile>")
