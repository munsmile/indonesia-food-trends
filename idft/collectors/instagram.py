"""Instagram Graph API hashtag search (official; needs an Instagram professional account linked to a
Facebook app). Set IG_USER_ID and IG_ACCESS_TOKEN in .env and `sources.instagram.enabled: true`.

Limits: at most 30 unique hashtags per 7 days per account, recent_media only covers the last 24 hours.
Metric stored: recent_media = number of public posts with the hashtag in the last 24h (capped by max_pages).
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from .. import db
from ..config import source_cfg
from ..http import get


def collect(conn, keywords: list[dict]) -> int:
    cfg = source_cfg("instagram")
    user, token = os.getenv("IG_USER_ID"), os.getenv("IG_ACCESS_TOKEN")
    if not user or not token:
        raise RuntimeError("IG_USER_ID / IG_ACCESS_TOKEN not set (.env)")
    base = f"https://graph.facebook.com/{cfg.get('graph_version', 'v22.0')}"
    ids = db.kv_get(conn, "ig_hashtag_ids", {})
    tagged = [k for k in keywords if k.get("hashtag")][: int(cfg.get("max_hashtags", 30))]
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    rows, raw = [], {}
    for k in tagged:
        tag = k["hashtag"]
        if tag not in ids:
            js = get(f"{base}/ig_hashtag_search", params={"user_id": user, "q": tag, "access_token": token}).json()
            if not js.get("data"):
                continue
            ids[tag] = js["data"][0]["id"]
            db.kv_set(conn, "ig_hashtag_ids", ids)
        url = f"{base}/{ids[tag]}/recent_media"
        params = {"user_id": user, "fields": "id,timestamp,like_count,comments_count", "limit": 50,
                  "access_token": token}
        count, likes, pages = 0, 0, 0
        while url and pages < int(cfg.get("max_pages", 4)):
            js = get(url, params=params).json()
            for m in js.get("data", []):
                ts = datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00"))
                if ts >= since:
                    count += 1
                    likes += int(m.get("like_count") or 0)
            url, params, pages = js.get("paging", {}).get("next"), None, pages + 1
        raw[tag] = {"recent_media": count, "likes": likes}
        rows += [(k["id"], "recent_media", count), (k["id"], "recent_likes", likes)]
    db.record_observations(conn, "instagram", rows)
    db.save_raw("instagram", raw)
    return len(rows)
