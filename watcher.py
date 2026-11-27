#!/usr/bin/env python3
"""Watch a public Telegram channel and send matching posts to you via your bot.

Reads the channel's public web preview (https://t.me/s/<channel>), finds posts
newer than the last one it saw, checks them against keywords.txt, and sends each
match to TELEGRAM_CHAT_ID through the bot TELEGRAM_BOT_TOKEN.

Standard library only. Usage:
    python3 watcher.py              # normal run (meant for every 5 minutes)
    python3 watcher.py --dry-run    # print matches, send nothing, don't save state
    python3 watcher.py --recent N   # also consider the latest N posts (for testing)
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHANNEL = os.environ.get("TELEGRAM_CHANNEL", "Udemy4U")
KEYWORDS_FILE = Path(os.environ.get("KEYWORDS_FILE", HERE / "keywords.txt"))
STATE_FILE = Path(os.environ.get("STATE_FILE", HERE / "state.json"))
UA = "Mozilla/5.0 (compatible; keyword-watcher/1.0)"


class ChannelParser(HTMLParser):
    """Collect (post_id, text) for each message on a t.me/s/ page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.posts = []  # list of [id, text]
        self._text_depth = 0  # >0 while inside a message text div
        self._buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        post = a.get("data-post")
        if post and "/" in post:
            pid = post.rsplit("/", 1)[1]
            if pid.isdigit():
                self.posts.append([int(pid), ""])
        if self._text_depth:
            if tag == "div":
                self._text_depth += 1
            if tag == "br":
                self._buf.append("\n")
        elif tag == "div" and "tgme_widget_message_text" in (a.get("class") or ""):
            self._text_depth = 1
            self._buf = []

    def handle_startendtag(self, tag, attrs):
        if self._text_depth and tag == "br":
            self._buf.append("\n")

    def handle_endtag(self, tag):
        if self._text_depth and tag == "div":
            self._text_depth -= 1
            if self._text_depth == 0 and self.posts:
                self.posts[-1][1] += "".join(self._buf).strip()

    def handle_data(self, data):
        if self._text_depth:
            self._buf.append(data)


def fetch_posts():
    req = urllib.request.Request(f"https://t.me/s/{CHANNEL}", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8", "replace")
    p = ChannelParser()
    p.feed(page)
    seen = {}
    for pid, text in p.posts:
        seen[pid] = seen.get(pid, "") or text
    return sorted(seen.items())


def load_keywords():
    kws = []
    for line in KEYWORDS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            kws.append(line)
    return kws


def keyword_pattern(kw):
    # Treat spaces and hyphens as interchangeable/optional ("chat-gpt" ~ "ChatGPT" ~ "Chat GPT"),
    # and require word boundaries so "AI" doesn't match "email".
    parts = [re.escape(p) for p in re.split(r"[\s\-]+", kw) if p]
    body = r"[\s\-]?".join(parts)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


def matches(text, compiled):
    return [kw for kw, rx in compiled if rx.search(text)]


def send(token, chat_id, text):
    data = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "false"}
    ).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.loads(r.read())
    if not body.get("ok"):
        raise RuntimeError(f"Telegram API error: {body}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--recent", type=int, default=0, help="also check the latest N posts")
    args = ap.parse_args()

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not args.dry_run and not (token and chat_id):
        sys.exit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (or use --dry-run).")

    compiled = [(kw, keyword_pattern(kw)) for kw in load_keywords()]
    posts = fetch_posts()
    if not posts:
        sys.exit("No posts found on the channel page (layout changed or page blocked?).")

    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    last = state.get("last_id")
    newest = posts[-1][0]

    if last is None and not args.recent:
        # First run: remember where we are instead of flooding you with old posts.
        print(f"First run: starting after post {newest}.")
        candidates = []
    else:
        candidates = [p for p in posts if last is not None and p[0] > last]
        if args.recent:
            recent = posts[-args.recent:]
            candidates = sorted(dict(candidates + recent).items())

    sent = 0
    for pid, text in candidates:
        hits = matches(text, compiled)
        if not hits:
            continue
        link = f"https://t.me/{CHANNEL}/{pid}"
        snippet = text if len(text) <= 700 else text[:700] + "…"
        msg = (
            f"🔔 <b>{html.escape(', '.join(hits))}</b> in @{CHANNEL}\n\n"
            f"{html.escape(snippet)}\n\n{link}"
        )
        if args.dry_run:
            print(f"--- match {pid} [{', '.join(hits)}]\n{snippet}\n{link}\n")
        else:
            send(token, chat_id, msg)
        sent += 1

    if not args.dry_run:
        STATE_FILE.write_text(json.dumps({"last_id": max(newest, last or 0)}))
    print(f"Checked {len(candidates)} new post(s), {sent} match(es). Newest post: {newest}.")


if __name__ == "__main__":
    main()
