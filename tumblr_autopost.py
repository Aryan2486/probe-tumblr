#!/usr/bin/env python3
"""Post new articles from RSS feeds to a Tumblr blog. Runs once a day on GitHub Actions.

Reads feeds.json, skips anything already listed in posted.json, posts the rest to Tumblr
as link posts with tags, then records them in posted.json so nothing is posted twice.

Environment variables (stored as GitHub secrets):
  TUMBLR_CONSUMER_KEY, TUMBLR_CONSUMER_SECRET, TUMBLR_OAUTH_TOKEN, TUMBLR_OAUTH_SECRET
Options:
  DRY_RUN=1   show what would be posted, post nothing
  SEED=1      mark everything currently in the feeds as already posted, post nothing
              (run once at the start so old articles do not flood the blog)
"""
import html
import json
import os
import re
import sys
from pathlib import Path

import feedparser

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "feeds.json"
STATE = HERE / "posted.json"
API = "https://api.tumblr.com/v2/blog/{blog}/posts"


def clean(text, limit=400):
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def tag_ok(t):
    # Tumblr tags: plain text, commas not allowed, keep them short
    t = re.sub(r"[#,]", "", t).strip().lower()
    return t[:140] if t else None


def load_json(path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def collect(cfg):
    items, seen = [], set()
    for f in cfg["feeds"]:
        d = feedparser.parse(f["url"])
        if d.bozo and not d.entries:
            print(f"WARNING: could not read feed {f['url']}: {d.bozo_exception}")
            continue
        for e in d.entries:
            link = (e.get("link") or "").split("#")[0].strip()
            if not link or link in seen:
                continue
            seen.add(link)
            cats = [c.get("term", "") for c in e.get("tags", [])]
            items.append({
                "link": link,
                "title": clean(e.get("title"), 200),
                "summary": clean(e.get("summary") or e.get("description")),
                "published": e.get("published_parsed") or e.get("updated_parsed"),
                "tags": f.get("tags", []) + cats,
            })
    # oldest first, so the blog reads in publishing order
    items.sort(key=lambda i: tuple(i["published"]) if i["published"] else (0,))
    return items


def post(session, blog, item, brand_tags):
    tags = []
    for t in brand_tags + item["tags"]:
        t = tag_ok(t)
        if t and t not in tags:
            tags.append(t)
    body = {
        "content": [
            # url only: Tumblr then reads the page's OpenGraph data and shows the
            # story's own title, description and image as a link card
            {"type": "link", "url": item["link"]},
            {"type": "text", "text": item["title"], "subtype": "heading2"},
            {"type": "text", "text": item["summary"] or item["title"]},
            {"type": "text", "text": "Read the full story on The Probe: " + item["link"]},
        ],
        "tags": ",".join(tags[:20]),
    }
    r = session.post(API.format(blog=blog), json=body, timeout=30)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Tumblr said {r.status_code}: {r.text[:300]}")


def main():
    cfg = load_json(CONFIG, None)
    if not cfg:
        sys.exit("feeds.json is missing")
    posted = load_json(STATE, [])
    done = set(posted)
    new = [i for i in collect(cfg) if i["link"] not in done]
    print(f"{len(new)} new article(s) found")

    if os.getenv("SEED") == "1":
        posted += [i["link"] for i in new]
        STATE.write_text(json.dumps(posted, indent=1), encoding="utf-8")
        print("SEED: marked them as already posted; nothing sent to Tumblr")
        return

    new = new[-int(cfg.get("max_posts_per_run", 10)):]  # newest N if there are too many
    if os.getenv("DRY_RUN") == "1":
        for i in new:
            print("would post:", i["title"], "|", i["link"])
        return

    from requests_oauthlib import OAuth1Session
    keys = [os.environ.get(k) for k in ("TUMBLR_CONSUMER_KEY", "TUMBLR_CONSUMER_SECRET",
                                        "TUMBLR_OAUTH_TOKEN", "TUMBLR_OAUTH_SECRET")]
    if not all(keys):
        sys.exit("Tumblr keys missing: add the four TUMBLR_* secrets in GitHub")
    s = OAuth1Session(keys[0], client_secret=keys[1],
                      resource_owner_key=keys[2], resource_owner_secret=keys[3])

    failures = 0
    for i in new:
        try:
            post(s, cfg["blog"], i, cfg.get("brand_tags", []))
            posted.append(i["link"])
            print("posted:", i["title"])
        except Exception as ex:  # keep going; failed items are retried tomorrow
            failures += 1
            print("FAILED:", i["title"], "-", ex)
    STATE.write_text(json.dumps(posted[-2000:], indent=1), encoding="utf-8")
    if failures and failures == len(new):
        sys.exit(1)


if __name__ == "__main__":
    main()
