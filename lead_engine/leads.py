"""Turn clerk filings into leads: group by property, filter, verify and rank CALL / MAIL."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import config
from .clerk import Filing
from .lookup import decedent_match, names_match, pva_lookup, pva_owner_search, zip_for

CODE_TYPES = {"BLDG & HOUSING", "CITY LIEN", "BOARDING LIEN"}
LP_TYPES = {"LIS PENDENS", "LIS PENDING METRO", "LIS PENDENS STATE"}
PROBATE_TYPES = {"WILL", "WILL NEW", "AFF OF DESCENT"}
CASE_RE = re.compile(r"\b\d{2}[A-Z]{1,2}\d{5,7}\b")


@dataclass
class Lead:
    kind: str                     # code_lien | lis_pendens | probate
    key: str                      # address (code liens) or case/book
    address: str = ""
    owner: str = ""
    work_types: set = field(default_factory=set)   # LIEN / CLEAN / BOARD
    books: list = field(default_factory=list)
    date: str = ""
    legal: str = ""
    case: str = ""
    other_parties: list = field(default_factory=list)
    zip: str = ""
    pva_owner: str = ""
    assessed: int | None = None
    tier: int = 3
    action: str = "MAIL"          # CALL | MAIL | DROP
    why: str = ""
    grantees: list = field(default_factory=list)   # probate: names indexed as grantees
    parcels: list = field(default_factory=list)    # probate: PVA candidate parcels
    research: str = ""            # probate: what still has to be verified


def _norm_addr(s: str) -> str:
    s = s.upper().replace('"R"', "").replace("  ", " ").strip()
    return re.sub(r"\s+", " ", s)


def _is_institutional(name: str) -> bool:
    n = f" {name.upper()} "
    return any(w in n for w in config.INSTITUTIONAL_WORDS)


def _is_entity(name: str) -> bool:
    n = f" {name.upper()} "
    return any(w in n for w in config.ENTITY_WORDS)


def _west_end_by_address(address: str, zip_code: str) -> bool:
    if zip_code in config.WEST_END_ZIPS:
        return True
    if zip_code == "40203":  # Russell: west of 9th St
        m = re.match(r"(\d+)\s+W\s", address)
        if m and int(m.group(1)) >= 900:
            return True
        m = re.match(r"\d+\s+[NS]\s+(\d+)(ST|ND|RD|TH)", address)
        if m and int(m.group(1)) >= 10:
            return True
        m = re.match(r"(\d+)\s+(?![NSE]\s)", address)  # e.g. 2013 COLUMBIA ST, 1811 DUNCAN ST
        if m and int(m.group(1)) >= 1000:
            return True
    return False


def _west_end_by_legal(legal: str) -> bool:
    up = legal.upper()
    if any(w in up for w in config.WEST_END_LEGAL_WORDS):
        return True
    m = re.search(r"\b(\d{2})(ST|ND|RD|TH)\s+ST\b", up)  # e.g. "18TH ST", "28TH ST"
    return bool(m and 13 <= int(m.group(1)) <= 45)


def build_leads(filings: list[Filing]) -> list[Lead]:
    leads: dict[str, Lead] = {}
    for f in filings:
        t = f.doc_type.upper()
        owner = f.grantors[0] if f.grantors else ""
        if t in CODE_TYPES:
            parts = f.legal.split(" ", 1)
            work = parts[0].upper() if len(parts) == 2 else "LIEN"
            addr = _norm_addr(parts[1] if len(parts) == 2 else f.legal)
            lead = leads.setdefault(addr, Lead("code_lien", addr, address=addr, owner=owner, date=f.date))
            lead.work_types.add(work if work in {"LIEN", "CLEAN", "BOARD"} else "LIEN")
            lead.books.append(f.book)
        elif t in LP_TYPES:
            case = (CASE_RE.search(f.legal) or [None])[0] if CASE_RE.search(f.legal) else ""
            key = case or f.book
            lead = leads.setdefault(key, Lead("lis_pendens", key, owner=owner, date=f.date,
                                              legal=CASE_RE.sub("", f.legal).strip(), case=case,
                                              other_parties=f.grantors[1:]))
            lead.books.append(f.book)
        elif t in PROBATE_TYPES:
            key = f"{owner}|{f.book}"
            lead = leads.setdefault(key, Lead("probate", key, owner=owner, date=f.date, legal=f.legal,
                                              grantees=[g for g in f.grantees if g != owner]))
            lead.books.append(f.book)
    return list(leads.values())


def enrich_and_rank(leads: list[Lead]) -> list[Lead]:
    # owners with liens on 2+ different properties in this batch
    owner_props: dict[str, set] = {}
    for l in leads:
        if l.kind == "code_lien":
            owner_props.setdefault(l.owner, set()).add(l.address)

    # look up ZIP + PVA for every code-lien address in parallel (4 at a time)
    todo = [l for l in leads if l.kind == "code_lien" and not _is_institutional(l.owner)]
    def _look(l):
        z = zip_for(l.address)
        return z, (None if z in config.WEST_END_ZIPS else pva_lookup(l.address))
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = dict(zip([id(l) for l in todo], ex.map(_look, todo)))
    print(f"[lookup] {len(todo)} addresses checked")

    for l in leads:
        if _is_institutional(l.owner):
            l.action, l.why = "DROP", "institutional owner"
            continue
        if l.kind == "code_lien":
            l.zip, pva = results.get(id(l), ("", None))
            if _west_end_by_address(l.address, l.zip):
                l.action, l.why = "DROP", "West End"
                continue
            if pva:
                l.pva_owner, l.assessed = pva["owner"], pva["assessed"]
                if l.pva_owner and not names_match(l.owner, l.pva_owner):
                    l.action, l.why = "DROP", f"PVA owner changed ({l.pva_owner})"
                    continue
                if l.assessed and l.assessed >= config.COMMERCIAL_VALUE_LIMIT:
                    l.action, l.why = "COMMERCIAL", f"assessed ${l.assessed:,}"
                    continue
            if any(w in l.owner.upper() for w in config.COMMERCIAL_WORDS):
                l.action, l.why = "COMMERCIAL", "commercial-type owner"
                continue
            reasons = []
            if "BOARD" in l.work_types:
                reasons.append("boarded/vacant")
            if len(l.books) >= 2:
                reasons.append(f"{len(l.books)} liens")
            if len(owner_props.get(l.owner, ())) >= 2:
                reasons.append(f"owner has liens on {len(owner_props[l.owner])} properties")
            if "LIEN" in l.work_types and _is_entity(l.owner):
                reasons.append("investor/entity owner with unpaid fine")
            if reasons:
                l.tier, l.action, l.why = 2, "CALL", ", ".join(reasons)
            else:
                only = "cleaning lien" if l.work_types == {"CLEAN"} else "single lien, owner likely occupant"
                l.tier, l.action, l.why = 3, "MAIL", only
        elif l.kind == "lis_pendens":
            if _west_end_by_legal(l.legal):
                l.action, l.why = "DROP", "West End (legal description)"
                continue
            l.tier, l.action, l.why = 1, "CALL", "lis pendens"
        elif l.kind == "probate":
            if _west_end_by_legal(l.legal):
                l.action, l.why = "DROP", "West End (legal description)"
                continue
            _enrich_probate(l)
    return leads


GRADE_ORDER = {"exact": 0, "initial": 1, "first+last": 2}


def _enrich_probate(l: Lead) -> None:
    """Find the decedent's Jefferson parcels by PVA owner name (strict whole-name match),
    then value + ZIP for each. Never guesses: weak or missing matches are labeled RESEARCH."""
    l.tier, l.action, l.why = 1, "CALL", "will / affidavit of descent recorded"
    toks = l.owner.split()
    cands, failed = [], False
    # most specific search first (full name), then LAST FIRST; common names return many parcels
    for q in dict.fromkeys([" ".join(toks), " ".join(toks[:2])]) if len(toks) >= 2 else []:
        hits = pva_owner_search(q)
        if hits is None:
            failed = True
            continue
        for h in hits:
            g = decedent_match(l.owner, h["owner"])
            if g and all(c["parcel"] != h["parcel"] for c in cands):
                cands.append({**h, "grade": g})
        if cands:
            break
    if failed and not cands:
        l.research = "PVA site did not answer — property not checked yet; look up by name"
        return
    cands.sort(key=lambda c: GRADE_ORDER[c["grade"]])
    for c in cands[:6]:
        c["zip"] = zip_for(c["address"])
    kept = [c for c in cands if not _west_end_by_address(c["address"].upper(), c.get("zip", ""))]
    if cands and not kept:
        l.action, l.why = "DROP", "West End (PVA parcel)"
        return
    l.parcels = kept
    owners = {c["owner"] for c in kept}
    if not kept:
        l.tier = 2
        l.research = ("no Jefferson parcel under this exact name on PVA — may be deeded already, "
                      "titled to a spouse/trust, spelled differently, or outside Jefferson")
    elif any(c["grade"] == "first+last" for c in kept) or len(owners) > 1:
        l.research = ("name-only match (no middle name to confirm) — verify it is the same person "
                      "(deed book/page on the affidavit, obituary address) before calling")
    if kept:
        top = kept[0]
        l.address, l.zip, l.pva_owner, l.assessed = top["address"], top.get("zip", ""), top["owner"], top.get("assessed")


def rank_key(l: Lead) -> tuple:
    order = 0 if l.tier == 1 else (1 if "boarded" in l.why else 2 if "liens" in l.why else 3)
    return (order, -(l.assessed or 0))
