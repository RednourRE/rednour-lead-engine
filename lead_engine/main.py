"""Hourly Jefferson County Clerk feed -> Slack.

Pulls yesterday + today's code liens, lis pendens and wills, filters out the West End,
institutional/commercial owners and duplicates, ranks each lead CALL (Chandler) or MAIL
(nurture list) with a 25-a-day cap on new CALL leads, and posts to Slack."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, slack
from .clerk import ClerkLoginError, fetch_filings
from .leads import Lead, build_leads, enrich_and_rank, rank_key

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


def card(l: Lead) -> tuple[str, str]:
    books = ", ".join(l.books)
    rec = f"*Recorded:* {l.date} · *Book:* {books}"
    pva = (f" · *PVA:* {l.pva_owner or 'owner n/a'}, ${l.assessed:,}" if l.assessed
           else (f" · *PVA:* {l.pva_owner}" if l.pva_owner else " · *PVA:* unverified"))
    log = "_Not called yet — reply in thread with each call: `#1 · (502) 555-1234 · outcome · next: day/time`_"
    if l.kind == "code_lien":
        work = "+".join(sorted(l.work_types))
        text = (f":house: *{l.address.title()}, Louisville KY {l.zip}* — [Jefferson] [Code Lien – {work}] "
                f"[Tier {l.tier}] [CALL]\n*Owner:* {l.owner} · *Filings:* {len(l.books)} · {rec}{pva}\n"
                f"*Why call:* {l.why}\n{log}")
        return config.CH_CODE_LIENS, text
    if l.kind == "lis_pendens":
        others = "; ".join(l.other_parties[:6]) or "n/a"
        text = (f":house: *{l.legal.title() or 'see legal'}* — [Jefferson] [Lis Pendens] [Tier 1] [CALL]\n"
                f"*Owner/defendant:* {l.owner} · *Case:* {l.case or 'n/a'} · *Other parties:* {others}\n"
                f"{rec}\n_Address: look up the owner by name (Forewarn/DataSift)._\n{log}")
        return config.CH_LIS_PENDENS, text
    text = (f":house: *{l.owner}* — [Jefferson] [Probate – Will/Affidavit recorded] [Tier 1] [CALL]\n"
            f"{rec}\n_Find the decedent's property and the heirs/executor (Forewarn/DataSift)._\n{log}")
    return config.CH_PROBATE, text


def main() -> int:
    tz = ZoneInfo(config.TIMEZONE)
    now = datetime.now(tz)
    today = now.strftime("%m/%d/%Y")
    start = (now - timedelta(days=1)).strftime("%m/%d/%Y")
    state = load_state()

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
    blobs = {ch: slack.recent_text(ch) for ch in
             (config.CH_CODE_LIENS, config.CH_LIS_PENDENS, config.CH_PROBATE, config.CH_MAIL)}
    all_blob = "\n".join(blobs.values())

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
    queue = state.setdefault("queue", [])
    while queue and calls_today < config.DAILY_CALL_CAP:
        item = queue.pop(0)
        if slack.already_posted(all_blob, *item["keys"]):
            continue
        slack.post(item["channel"], item["text"])
        calls_today += 1
        posted[2] = posted.get(2, 0) + 1
        per_channel[item["channel"]] = per_channel.get(item["channel"], 0) + 1

    for l in call:
        if slack.already_posted(all_blob, *l.books, l.case, l.address):
            continue
        ch, text = card(l)
        if l.tier != 1 and calls_today >= config.DAILY_CALL_CAP:
            queue.append({"channel": ch, "text": text, "keys": [*l.books, l.address]})
            continue
        slack.post(ch, text)
        calls_today += 1
        posted[l.tier] = posted.get(l.tier, 0) + 1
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
        slack.post(config.CH_COMMERCIAL,
                   f":office: *{l.address.title()}, Louisville KY {l.zip}* — [Jefferson] [Commercial – Code Lien {work}]\n"
                   f"*Owner:* {l.owner} · *Filings:* {len(l.books)} · *Recorded:* {l.date} · *Book:* {', '.join(l.books)} · "
                   f"*PVA:* {l.pva_owner or 'n/a'}, {val}\n*Why:* {l.why} — list or buy")
    if commercial and not quiet:
        slack.post(config.CH_COMMERCIAL, f":office: <@{config.GARRETT}> {len(commercial)} new commercial lead(s) to list or buy.")

    if not quiet:
        for ch, n in per_channel.items():
            slack.post(ch, f":rotating_light: <@{config.CHANDLER}> {n} new CALL leads just posted — "
                           f"call within the hour. Today: {calls_today} of {config.DAILY_CALL_CAP}.")

    state["call_counts"][day_key] = calls_today
    state["seen"] += [f.book for f in new]
    save_state(state)
    print(f"[run] CALL posted T1={posted.get(1,0)} T2={posted.get(2,0)} · MAIL={len(mail)} · "
          f"commercial={len(commercial)} · dropped={len(dropped)} ({', '.join(sorted({d.why for d in dropped}))[:300]}) · "
          f"today {calls_today}/{config.DAILY_CALL_CAP} · queued for tomorrow: {len(queue)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
