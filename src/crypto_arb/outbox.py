"""Job `post` of collect.yml: send the queued channel posts and report their Telegram message ids.

    python -m crypto_arb.outbox outbox.json posted.json

Standard library only (the job installs nothing). posted.json = {"sent": {ref: message_id}, "failed": [ref]},
added to what the file already holds and pushed to branch `posted`; the next scan reads it
(channel.delivered), so a post that failed is sent again and "no longer passes" replies to the original.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.telegram.org"
TRIES = 3
KEEP = 500          # refs kept in posted.json


def request(token: str, body: dict) -> dict:
    """One sendMessage call. Never lets the URL (it holds the token) into an error text."""
    req = urllib.request.Request(f"{API}/bot{token}/sendMessage", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:         # Telegram explains itself in the body
        try:
            return json.loads(e.read())
        except ValueError:
            return {"ok": False, "error_code": e.code, "description": "no JSON"}
    except (OSError, ValueError) as e:
        return {"ok": False, "error_code": 0, "description": type(e).__name__}


def send(token: str, chat: str, msg: dict, call=request, sleep=time.sleep) -> int | None:
    """Message id, or None when it could not be sent. Waits as told on 429, retries network errors and 5xx."""
    body = {"chat_id": chat, "text": msg["text"], "parse_mode": "HTML", "disable_web_page_preview": True}
    if msg.get("reply_to"):
        body["reply_parameters"] = {"message_id": msg["reply_to"], "allow_sending_without_reply": True}
    for i in range(TRIES):
        d = call(token, body)
        if d.get("ok"):
            return d["result"]["message_id"]
        code = d.get("error_code") or 0
        print(f"  try {i + 1}: {code} {d.get('description', '')}")
        if code and code != 429 and code < 500:
            return None                          # refused: the same text would be refused again
        if i + 1 < TRIES:
            sleep(min(60, (d.get("parameters") or {}).get("retry_after", 3 * (i + 1))))
    return None


def main(argv: list[str], call=request, sleep=time.sleep) -> int:
    src, out = Path(argv[0]), Path(argv[1])
    doc = json.loads(src.read_text(encoding="utf-8"))
    token, chat, msgs = os.getenv("TELEGRAM_BOT_TOKEN"), doc.get("chat_id"), doc.get("messages") or []
    print(f"messages: {len(msgs)}")
    if not (token and chat and msgs):
        return 0
    try:
        rep = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep = {}
    sent, failed = dict(rep.get("sent") or {}), list(rep.get("failed") or [])
    for i, m in enumerate(msgs):
        mid = send(token, chat, m, call, sleep)
        print(f"message {i}: {'sent' if mid else 'FAILED'}{' (reply)' if m.get('reply_to') else ''}")
        if m.get("ref"):
            if mid:
                sent[m["ref"]] = mid
            else:
                failed.append(m["ref"])
        sleep(3.0 if len(msgs) > 15 else 1.0)    # a channel takes about 20 messages a minute
    out.write_text(json.dumps({"sent": dict(list(sent.items())[-KEEP:]), "failed": failed[-KEEP:]}),
                   encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
