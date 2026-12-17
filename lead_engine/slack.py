"""Minimal Slack Web API client (bot token)."""
from __future__ import annotations

import json
import re
import time

import requests

from . import config

API = "https://slack.com/api/"


def _call(method: str, **params) -> dict:
    if config.DRY_RUN and method == "chat.postMessage":
        print(f"\n[DRY RUN -> {params.get('channel')}]\n{params.get('text')}\n"
              f"{'(with call-log box)' if 'blocks' in params else ''}")
        return {"ok": True, "ts": "dry"}
    for attempt in range(3):
        r = requests.post(API + method, data=params,
                          headers={"Authorization": f"Bearer {config.SLACK_BOT_TOKEN}"}, timeout=30)
        if r.status_code == 429:
            time.sleep(int(r.headers.get("Retry-After", "3")))
            continue
        data = r.json()
        if not data.get("ok"):
            print(f"[slack] {method} error: {data.get('error')}")
        return data
    return {"ok": False, "error": "rate_limited"}


def post(channel: str, text: str, blocks: list | None = None) -> str:
    params = dict(channel=channel, text=text, unfurl_links="false", unfurl_media="false")
    if blocks:
        params["blocks"] = json.dumps(blocks)
    data = _call("chat.postMessage", **params)
    time.sleep(1.1)  # stay under Slack's 1 msg/sec per channel limit
    return data.get("ts", "")


def recent_messages(channel: str, days: int = 30) -> list[tuple[str, str]]:
    """(ts, UPPERCASED text incl. blocks/attachments) for every message in the last N days.

    Slack's `oldest` must be whole seconds or 6 decimals: a 7-decimal float string silently
    returns ZERO messages, which is what let duplicates through before."""
    oldest = str(int(time.time() - days * 86400))
    out, cursor = [], None
    while True:
        params = {"channel": channel, "oldest": oldest, "limit": "200"}
        if cursor:
            params["cursor"] = cursor
        data = _call("conversations.history", **params)
        for m in data.get("messages", []):
            # card text can live in blocks/attachments (e.g. Brandon's bot), not just "text"
            t = (m.get("text", "") + " " + json.dumps(m.get("blocks", []), ensure_ascii=False) + " "
                 + json.dumps(m.get("attachments", []), ensure_ascii=False))
            out.append((m.get("ts", ""), re.sub(r"\s+", " ", t.upper())))
        cursor = (data.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    print(f"[dedupe] {channel}: {len(out)} messages in the last {days} days")
    return out


def recent_text(channel: str, days: int = 30) -> str:
    return "\n".join(t for _, t in recent_messages(channel, days))


def find_ts(msgs: list[tuple[str, str]], *needles: str) -> str:
    """ts of the OLDEST message containing any needle (the original card), or ''."""
    hits = [ts for ts, t in msgs for n in needles if n and re.sub(r"\s+", " ", n.upper()) in t]
    return min(hits, key=float) if hits else ""


def already_posted(blob: str, *needles: str) -> bool:
    return any(n and re.sub(r"\s+", " ", n.upper()) in blob for n in needles)
