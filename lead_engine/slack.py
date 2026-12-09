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


def recent_text(channel: str, days: int = 3) -> str:
    """All message text in a channel over the last N days (for dedupe)."""
    oldest = str(time.time() - days * 86400)
    texts, cursor = [], None
    while True:
        params = {"channel": channel, "oldest": oldest, "limit": "200"}
        if cursor:
            params["cursor"] = cursor
        data = _call("conversations.history", **params)
        for m in data.get("messages", []):
            # card text can live in blocks/attachments (e.g. Brandon's bot), not just "text"
            texts.append(m.get("text", "") + " " + json.dumps(m.get("blocks", [])) + " "
                         + json.dumps(m.get("attachments", [])))
        cursor = (data.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    return "\n".join(texts).upper()


def already_posted(blob: str, *needles: str) -> bool:
    return any(n and re.sub(r"\s+", " ", n.upper()) in blob for n in needles)
