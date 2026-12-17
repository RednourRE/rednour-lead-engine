"""Hourly Jefferson County Clerk feed -> Slack.

Pulls yesterday + today's code liens, lis pendens and wills, filters out the West End,
institutional/commercial owners and duplicates, ranks each lead CALL (Chandler) or MAIL
(nurture list) with a 25-a-day cap on new CALL leads, and posts to Slack."""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, slack
from .clerk import ClerkLoginError, fetch_filings
from .leads import Lead, _is_entity, build_leads, enrich_and_rank, rank_key
from .lookup import sos_line, sos_lookup

STATE = Path(__file__).resolve().parent.parent / "state" / "state.json"


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"seen": [], "call_counts": {}, "last_alert": {}, "queue": []}


def save_state(s: dict) -> None:
    if config.DRY_RUN:  # a test run never marks filings as handled
        print("[dry run] state not saved")
        return
    s["seen"] = s["seen"][-5000:]
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(s, indent=1, sort_keys=True))


OUTCOMES = ["No Answer", "Voicemail", "Wrong Number", "Disconnected", "DNC Correct", "Not Interested",
            "Callback Requested", "Interested – HOT", "Appointment Set", "Already Sold / Listed"]
HOW_TO = ("Type the number you called in the box, then pick what happened: the call is logged on this card "
          "with that number. Another number for the same person: type it and pick again.")


def card_blocks(text: str, name: str) -> list:
    """Lead card in the same layout as the lis pendens cards: details, number box, outcome picker."""
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    if config.CALL_LOGGER:
        blocks += [
            {"type": "context", "block_id": "log_help",
             "elements": [{"type": "mrkdwn", "text": f"_then pick what happened_ · *{name}*\n{HOW_TO}"}]},
            {"type": "input", "block_id": "num_0", "optional": True, "dispatch_action": False,
             "label": {"type": "plain_text", "text": "Number you called"},
             "element": {"type": "plain_text_input", "action_id": "number",
                         "placeholder": {"type": "plain_text", "text": "(502) 555-1234"}}},
            {"type": "actions", "block_id": "log_controls",
             "elements": [{"type": "static_select", "action_id": "log_outcome",
                           "placeholder": {"type": "plain_text", "text": "Pick what happened"},
                           "options": [{"text": {"type": "plain_text", "text": o}, "value": o} for o in OUTCOMES]}]},
        ]
    else:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text":
                       "_Not called yet — reply in thread with each call: `#1 · (502) 555-1234 · outcome · next: day/time`_"}]})
    return blocks


def refresh_blocks(blocks, owner=None):
    """Rebuild an older stored card (reply-in-thread style) into the current number-box + outcome card."""
    if not config.CALL_LOGGER or not blocks or any(b.get("block_id") == "log_controls" for b in blocks):
        return blocks
    text = blocks[0].get("text", {}).get("text", "")
    if not owner:
        import re
        m = re.search(r"\*Owner:\*\s*([^·\n*]+)", text)
        owner = m.group(1).strip() if m else "owner"
    return card_blocks(text, owner)


def sos_backfill(channels, days: int = 21) -> int:
    """Add the KY SOS 'People to Forewarn' line to bot cards already posted for LLC/corp owners.
    Only the card's first text section changes; the number box, outcome picker and call log stay."""
    import re
    done = 0
    me = slack._call("auth.test").get("user_id")
    oldest = (datetime.now(ZoneInfo(config.TIMEZONE)) - timedelta(days=days)).timestamp()
    for ch in channels:
        cursor = None
        while True:
            params = dict(channel=ch, oldest=str(oldest), limit=200)
            if cursor:
                params["cursor"] = cursor
            r = slack._call("conversations.history", **params)
            for m in r.get("messages", []):
                blocks = m.get("blocks") or []
                if m.get("user") != me or not blocks or blocks[0].get("type") != "section":
                    continue
                text = blocks[0].get("text", {}).get("text", "")
                if "KY SOS" in text:
                    continue
                mo = re.search(r"\*(?:Owner|Defendant / owner):\*\s*([^·\n*]+)", text)
                pv = re.search(r"\*PVA:\*\s*([^·\n*]+)", text)
                owner = mo.group(1).strip() if mo else ""
                pva_owner = pv.group(1).strip() if pv else ""
                if pva_owner.lower() in ("n/a", "unverified", "owner n/a"):
                    pva_owner = ""
                people = sos_for(owner, pva_owner, force=(ch == config.CH_COMMERCIAL)) if owner else ""
                if not people:
                    continue
                blocks[0]["text"]["text"] = (text.rstrip() + "\n" + people)[:2990]
                res = slack._call("chat.update", channel=ch, ts=m["ts"], text=m.get("text", ""),
                                  blocks=json.dumps(blocks))
                done += 1 if res.get("ok") else 0
                print(f"[sos-backfill] {ch} {owner} -> {res.get('ok')} {res.get('error', '')}")
                time.sleep(1.2)
            cursor = (r.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
    return done


def upgrade_posted_cards(channels) -> int:
    """Convert today's bot cards still in the old reply-in-thread format to the number-box card."""
    import re
    done = 0
    me = slack._call("auth.test").get("user_id")
    oldest = (datetime.now(ZoneInfo(config.TIMEZONE)) - timedelta(days=2)).timestamp()
    for ch in channels:
        r = slack._call("conversations.history", channel=ch, oldest=str(oldest), limit=200)
        for m in r.get("messages", []):
            blocks = m.get("blocks") or []
            if m.get("user") != me or not blocks:
                continue
            if any(b.get("block_id") == "log_controls" for b in blocks):
                continue
            if "Not called yet" not in json.dumps(blocks):
                continue
            text = blocks[0].get("text", {}).get("text", "") if blocks[0].get("type") == "section" else ""
            text = text or m.get("text", "")
            text = re.sub(r"\n?_?Not called yet.*$", "", text, flags=re.S).rstrip()
            mo = re.search(r"\*Owner:\*\s*([^·\n*]+)", text)
            new = card_blocks(text, mo.group(1).strip() if mo else "owner")
            res = slack._call("chat.update", channel=ch, ts=m["ts"], text=m.get("text", ""), blocks=json.dumps(new))
            done += 1 if res.get("ok") else 0
            print(f"[upgrade] {ch} {m['ts']} -> {res.get('ok')} {res.get('error', '')} "
                  f"{res.get('response_metadata', '')}")

    return done


def sos_for(owner: str, pva_owner: str = "", force: bool = False) -> str:
    """'People to Forewarn' line for LLC/corporation owners ('' for individuals, or when the SOS site
    didn't answer, so a later run or backfill fills it in)."""
    if not (force or _is_entity(owner) or _is_entity(pva_owner)):
        return ""
    # PVA usually has the fuller name; the clerk index name is often cut off
    res = sos_lookup(pva_owner, owner)
    return "" if res is None else sos_line(res)


def _pva(l: Lead) -> str:
    if l.assessed:
        return f"{l.pva_owner or 'owner n/a'} · ${l.assessed:,}"
    return l.pva_owner or "unverified"


def card(l: Lead) -> tuple[str, str, list]:
    books = ", ".join(l.books)
    if l.kind == "code_lien":
        work = "+".join(sorted(l.work_types))
        label = {"BOARD": "Boarded / vacant", "CLEAN": "Lot cleaning", "LIEN": "Code fine lien"}
        kinds = " + ".join(label.get(w, w) for w in sorted(l.work_types))
        text = (f":rotating_light: *New code lien — Jefferson County KY* · recorded {l.date} · [Tier {l.tier}]\n"
                f"*Property:* {l.address.title()}, Louisville KY {l.zip}\n"
                f"*Owner:* {l.owner}\n"
                f"*Lien type:* {kinds} · *Filings:* {len(l.books)} · *Book/Page:* {books}\n"
                f"*PVA:* {_pva(l)}\n*Why call:* {l.why}")
        people = sos_for(l.owner, l.pva_owner)
        if people:
            text += "\n" + people
        return config.CH_CODE_LIENS, f"New code lien: {l.address.title()} ({work})", card_blocks(text, l.owner)
    if l.kind == "lis_pendens":
        others = "; ".join(l.other_parties[:6]) or "n/a"
        text = (f":rotating_light: *New lis pendens — Jefferson County KY* · recorded {l.date} · [Tier 1]\n"
                f"*Defendant / owner:* {l.owner}\n*Other parties:* {others}\n"
                f"*Case:* {l.case or 'n/a'} · *Book/Page:* {books}\n*Legal:* {l.legal or 'n/a'}\n"
                f"_Street address is not on the clerk index — look the owner up by name (Forewarn/DataSift)._")
        people = sos_for(l.owner)
        if people:
            text += "\n" + people
        return config.CH_LIS_PENDENS, f"New lis pendens: {l.owner}", card_blocks(text, l.owner)
    return config.CH_PROBATE, f"New will/estate: {l.owner}", card_blocks(probate_text(l), l.owner)


def owner_card(group: list[Lead]) -> tuple[str, str, list]:
    """One card for an owner with code liens on several properties (one call covers them all)."""
    l = group[0]
    label = {"BOARD": "Boarded / vacant", "CLEAN": "Lot cleaning", "LIEN": "Code fine lien"}
    tier = min(g.tier for g in group)
    lines = [f":rotating_light: *New code liens — {len(group)} properties, same owner — Jefferson County KY* · "
             f"recorded {l.date} · [Tier {tier}]",
             f"*Owner:* {l.owner}  _(one call covers all {len(group)})_"]
    for i, g in enumerate(group, 1):
        kinds = " + ".join(label.get(w, w) for w in sorted(g.work_types))
        lines.append(f"*{i}.* {g.address.title()}, Louisville KY {g.zip} · {kinds} · {len(g.books)} filing(s) · "
                     f"Book/Page {', '.join(g.books)} · PVA: {_pva(g)}")
    whys = sorted({w.strip() for g in group for w in g.why.split(",") if w.strip()})
    lines.append(f"*Why call:* {', '.join(whys)}")
    text = "\n".join(lines)
    people = sos_for(l.owner, l.pva_owner)
    if people:
        text += "\n" + people
    return (config.CH_CODE_LIENS, f"New code liens: {l.owner} ({len(group)} properties)",
            card_blocks(text, l.owner))


def probate_text(l: Lead) -> str:
    books = ", ".join(l.books)
    lines = [f":rotating_light: *New will / estate — Jefferson County KY* · recorded {l.date} · [Tier {l.tier}]",
             f"*Decedent (clerk index):* {l.owner} · *Book/Page:* {books}"]
    if l.parcels:
        for i, c in enumerate(l.parcels[:3], 1):
            val = f"${c['assessed']:,} PVA assessment (not ARV)" if c.get("assessed") else "value n/a"
            lines.append(f"*Property {i}:* {c['address'].title()}, Louisville KY {c.get('zip', '')} · {val} · "
                         f"parcel {c['parcel']} · name match: {c['grade']}")
            lines.append(f"     PVA-listed owners: {c['owner']} _(other owners' status/survivorship not verified)_")
        if len(l.parcels) > 3:
            lines.append(f"     + {len(l.parcels) - 3} more matching parcels on PVA")
    else:
        lines.append("*Property:* not found on PVA")
    lines.append(f"*Indexed grantees (clerk):* {'; '.join(l.grantees[:8]) if l.grantees else 'none indexed'}")
    lines.append("*Personal representative:* appointment not verified — check kypublicnotice.com "
                 "(Jefferson fiduciary notices) and the District Court probate file")
    if l.research:
        lines.append(f":mag: *RESEARCH:* {l.research}")
    return "\n".join(lines)


def main() -> int:
    tz = ZoneInfo(config.TIMEZONE)
    now = datetime.now(tz)
    today = now.strftime("%m/%d/%Y")
    start = (now - timedelta(days=1)).strftime("%m/%d/%Y")
    state = load_state()

    import os
    if os.environ.get("TEST_PROBATE"):
        from .leads import _enrich_probate
        for name in os.environ["TEST_PROBATE"].split(";"):
            l = Lead("probate", name, owner=name.strip().upper(), date=today, books=["TEST"])
            _enrich_probate(l)
            print(f"\n=== {l.owner} -> {l.action} ({l.why})\n{probate_text(l)}")
        return 0

    if os.environ.get("POST_LEADS"):
        # leads found by the other feeds (county sites, Indiana, commissioner sales) posted through this bot
        import re
        items = json.loads(os.environ["POST_LEADS"])
        allowed = {config.CH_CODE_LIENS, config.CH_LIS_PENDENS, config.CH_PROBATE, config.CH_COMMERCIAL,
                   config.CH_MAIL, config.CH_FOLLOWUPS, getattr(config, "CH_COUNTY", "C0CQK2S4K4M")}
        blobs: dict[str, str] = {}
        n = 0
        for it in items:
            ch, text = it.get("channel"), (it.get("text") or "").strip()
            if ch not in allowed or not text:
                print(f"[post] skipped (channel {ch} not allowed or empty text)")
                continue
            if ch not in blobs:
                blobs[ch] = slack.recent_text(ch, days=7)
            keys = [k for k in it.get("keys", []) if k]
            if keys and slack.already_posted(blobs[ch], *keys):
                print(f"[post] already posted: {keys[0]}")
                continue
            if not it.get("plain") and "KY SOS" not in text and it.get("owner"):
                people = sos_for(it["owner"], it.get("pva_owner", ""), force=(ch == config.CH_COMMERCIAL))
                if people:
                    text += "\n" + people
            if it.get("plain"):
                slack.post(ch, text)
            else:
                slack.post(ch, it.get("fallback") or text.split("\n")[0][:150],
                           card_blocks(text, it.get("owner") or "owner"))
            blobs[ch] += "\n" + re.sub(r"\s+", " ", text.upper())
            n += 1
        print(f"[post] {n} of {len(items)} posted")
        return 0

    if os.environ.get("TEST_SOS"):
        for name in os.environ["TEST_SOS"].split(";"):
            print(f"\n=== {name}\n{sos_line(sos_lookup(name))}")
        return 0

    if os.environ.get("SOS_BACKFILL") == "1":
        n = sos_backfill([config.CH_COMMERCIAL, config.CH_CODE_LIENS, config.CH_LIS_PENDENS, config.CH_COUNTY], days=21)
        print(f"[sos-backfill] {n} cards updated")
        return 0

    if os.environ.get("UPGRADE_CARDS") == "1":
        n = upgrade_posted_cards([config.CH_CODE_LIENS, config.CH_LIS_PENDENS, config.CH_PROBATE, config.CH_COMMERCIAL])
        print(f"[upgrade] {n} cards converted")
        return 0

    if os.environ.get("TEST_CARD") == "1":
        text = (":rotating_light: *TEST card — call logger check* · not a real lead\n"
                "*Owner:* TEST OWNER\n_Type any 10-digit number, pick an outcome, and the call should log below._")
        slack.post(config.CH_COMMERCIAL, "Test card", card_blocks(text, "TEST OWNER"))
        return 0

    if not config.DRY_RUN and not slack._call("auth.test").get("ok"):
        print("[slack] bot token rejected — not running, so no filings get marked as handled")
        return 1

    try:
        filings = fetch_filings(start, today)
    except ClerkLoginError as e:
        print(e)
        day = now.strftime("%Y-%m-%d")
        if state["last_alert"].get("login") != day:
            slack.post(config.CH_FOLLOWUPS,
                       f":key: <@{config.GARRETT}> The 24/7 Jefferson clerk feed can't sign in to "
                       f"search.jeffersondeeds.com ({e}). Update the CLERK_USERNAME / CLERK_PASSWORD "
                       f"secrets in the rednour-lead-engine repo.")
            state["last_alert"]["login"] = day
            save_state(state)
        return 1

    print(f"[run] {len(filings)} filings {start}–{today}")
    seen = set(state["seen"])
    new = [f for f in filings if f.book not in seen]
    leads = enrich_and_rank(build_leads(new))

    # cross-check Slack so we never repost what another feed (or Brandon's bot) already posted
    msgs = {ch: slack.recent_messages(ch) for ch in
            (config.CH_CODE_LIENS, config.CH_LIS_PENDENS, config.CH_PROBATE, config.CH_MAIL,
             config.CH_COMMERCIAL)}
    blobs = {ch: "\n".join(t for _, t in m) for ch, m in msgs.items()}
    all_blob = "\n".join(blobs.values())
    if not config.DRY_RUN and not any(msgs.values()):
        print("[dedupe] could not read any Slack history — not posting, so nothing gets duplicated")
        return 1

    day_key = now.strftime("%Y-%m-%d")
    calls_today = state["call_counts"].get(day_key, 0)
    quiet = now.hour >= config.QUIET_START_HOUR or now.hour < config.QUIET_END_HOUR

    call = sorted([l for l in leads if l.action == "CALL"], key=rank_key)
    mail = [l for l in leads if l.action == "MAIL"]
    dropped = [l for l in leads if l.action == "DROP"]
    commercial = [l for l in leads if l.action == "COMMERCIAL"
                  and not slack.already_posted(all_blob, *l.books, l.address)]
    posted = {1: 0, 2: 0}
    per_channel: dict[str, int] = {}

    # Tier 2 leads held over from earlier days go first, while there's room under today's cap
    # (held until 8 AM so they post with Chandler's ping, and always in the current card format)
    queue = state.setdefault("queue", [])
    while queue and not quiet and calls_today < config.DAILY_CALL_CAP:
        item = queue.pop(0)
        if slack.already_posted(all_blob, *item["keys"]):
            continue
        slack.post(item["channel"], item["text"], refresh_blocks(item.get("blocks"), item.get("owner")))
        calls_today += 1
        posted[2] = posted.get(2, 0) + 1
        per_channel[item["channel"]] = per_channel.get(item["channel"], 0) + 1

    refiled = 0
    fresh = []
    for l in call:
        if slack.already_posted(all_blob, *l.books, l.case):
            continue  # this exact filing is already on a card (ours or Brandon's bot)
        if l.kind == "code_lien" and l.address:
            ts = slack.find_ts(msgs[config.CH_CODE_LIENS], l.address.upper())
            if ts:  # same property already has a card: add the new filing to its thread, no new card
                label = {"BOARD": "Boarded / vacant", "CLEAN": "Lot cleaning", "LIEN": "Code fine lien"}
                kinds = " + ".join(label.get(w, w) for w in sorted(l.work_types))
                slack._call("chat.postMessage", channel=config.CH_CODE_LIENS, thread_ts=ts,
                            text=f":repeat: *New filing on this property* · {kinds} · Book/Page {', '.join(l.books)}"
                                 f" · recorded {l.date} — 2nd filing, treat as *Tier 1* (call history above still counts)")
                refiled += 1
                continue
        fresh.append(l)

    # one card per owner: several code-lien properties with the same owner become one call
    units: list[list[Lead]] = []
    by_owner: dict[str, list[Lead]] = {}
    for l in fresh:
        if l.kind == "code_lien" and l.owner:
            k = re.sub(r"[^A-Z0-9]", "", l.owner.upper())
            if k in by_owner:
                by_owner[k].append(l)
                continue
            by_owner[k] = [l]
            units.append(by_owner[k])
        else:
            units.append([l])

    for group in units:
        l = group[0]
        if len(group) == 1:
            ch, text, blocks = card(l)
        else:
            ch, text, blocks = owner_card(group)
        tier = min(g.tier for g in group)
        keys = [k for g in group for k in (*g.books, g.address)]
        if tier != 1 and calls_today >= config.DAILY_CALL_CAP:
            queue.append({"channel": ch, "text": text, "blocks": blocks, "owner": l.owner, "keys": keys})
            continue
        slack.post(ch, text, blocks)
        calls_today += 1
        posted[tier] = posted.get(tier, 0) + 1
        per_channel[ch] = per_channel.get(ch, 0) + 1

    mail = [l for l in mail if not slack.already_posted(all_blob, *l.books, l.address)]
    if mail:
        lines = [f":mailbox: *Mail/nurture — {now:%m/%d %I:%M %p} — {len(mail)} leads*"]
        for l in mail:
            lines.append(f"• {l.address.title()} {l.zip} · {l.owner} · {'+'.join(sorted(l.work_types))} · "
                         f"{l.why} · Book {', '.join(l.books)}")
        for i in range(0, len(lines), 40):
            slack.post(config.CH_MAIL, "\n".join(lines[i:i + 40]))

    for l in commercial:  # Garrett's list-or-buy pile; not on Chandler's cap
        work = "+".join(sorted(l.work_types))
        val = f"${l.assessed:,}" if l.assessed else "n/a"
        ctext = (f":office: *New commercial lead — Jefferson County KY* · recorded {l.date}\n"
                 f"*Property:* {l.address.title()}, Louisville KY {l.zip}\n*Owner:* {l.owner}\n"
                 f"*Code lien:* {work} · *Filings:* {len(l.books)} · *Book/Page:* {', '.join(l.books)}\n"
                 f"*PVA:* {l.pva_owner or 'n/a'} · {val}\n*Why:* {l.why} — list or buy")
        people = sos_for(l.owner, l.pva_owner, force=True)
        if people:
            ctext += "\n" + people
        slack.post(config.CH_COMMERCIAL, f"Commercial lead: {l.address.title()}", card_blocks(ctext, l.owner))
    if commercial and not quiet:
        slack.post(config.CH_COMMERCIAL, f":office: <@{config.GARRETT}> {len(commercial)} new commercial lead(s) to list or buy.")

    # overnight posts go out without a ping; the first run at/after 8 AM pings Chandler for them
    pending = state.setdefault("pending_ping", {})
    if quiet:
        for ch, n in per_channel.items():
            pending[ch] = pending.get(ch, 0) + n
    else:
        for ch in set(per_channel) | set(pending):
            n, over = per_channel.get(ch, 0), pending.get(ch, 0)
            what = " + ".join(x for x in (f"{n} new" if n else "", f"{over} from overnight" if over else "") if x)
            slack.post(ch, f":rotating_light: <@{config.CHANDLER}> {what} CALL leads in this channel — "
                           f"call within the hour. Today: {calls_today} of {config.DAILY_CALL_CAP}.")
        state["pending_ping"] = {}

    state["call_counts"][day_key] = calls_today
    state["seen"] += [f.book for f in new]
    save_state(state)
    print(f"[run] refiled on existing cards: {refiled}")
    print(f"[run] CALL posted T1={posted.get(1,0)} T2={posted.get(2,0)} · MAIL={len(mail)} · "
          f"commercial={len(commercial)} · dropped={len(dropped)} ({', '.join(sorted({d.why for d in dropped}))[:300]}) · "
          f"today {calls_today}/{config.DAILY_CALL_CAP} · queued for tomorrow: {len(queue)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
