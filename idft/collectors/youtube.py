"""YouTube Data API v3 (needs YOUTUBE_API_KEY).

Quota (default 10,000 units/day): search.list = 100 units, videos.list = 1 unit.
- youtube_search (daily): one search per keyword (~101 units) -> ~70 keywords fits in the daily quota.
- youtube_popular (each run): Indonesia's most-popular chart (1 unit), filtered for food later.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from .. import db
from ..config import source_cfg
from ..food_filter import match_term
from ..http import get

API = "https://www.googleapis.com/youtube/v3"


class MissingKey(RuntimeError):
    pass


def _key() -> str:
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        raise MissingKey("YOUTUBE_API_KEY is not set (.env)")
    return key


def search_recent(term: str, days: int = 7, max_results: int = 50) -> list[dict]:
    after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    js = get(f"{API}/search", params={
        "key": _key(), "part": "snippet", "q": term, "type": "video", "regionCode": "ID",
        "relevanceLanguage": "id", "publishedAfter": after, "order": "viewCount", "maxResults": max_results,
    }).json()
    vids = [{"id": it["id"]["videoId"], "title": it["snippet"]["title"],
             "channel": it["snippet"]["channelTitle"], "published": it["snippet"]["publishedAt"]}
            for it in js.get("items", []) if it.get("id", {}).get("videoId")]
    if vids:
        stats = get(f"{API}/videos", params={"key": _key(), "part": "statistics",
                                             "id": ",".join(v["id"] for v in vids)}).json()
        views = {s["id"]: int(s["statistics"].get("viewCount", 0)) for s in stats.get("items", [])}
        for v in vids:
            v["views"] = views.get(v["id"], 0)
    return vids


def collect_search(conn, keywords: list[dict]) -> int:
    days = source_cfg("youtube_search").get("days", 7)
    rows, raw, top = [], {}, []
    for k in keywords:
        vids = [v for v in search_recent(k["terms"][0], days)
                if match_term(v["title"], k["terms"], k["exclude"])]
        raw[k["id"]] = vids
        rows.append((k["id"], "new_videos", len(vids)))
        rows.append((k["id"], "views", sum(v.get("views", 0) for v in vids)))
        top += [{"title": v["title"], "url": f"https://www.youtube.com/watch?v={v['id']}", "rank": i + 1,
                 "traffic": str(v.get("views")), "detail": {"keyword": k["id"], "channel": v["channel"]}}
                for i, v in enumerate(sorted(vids, key=lambda x: -x.get("views", 0))[:3])]
    db.record_observations(conn, "youtube_search", rows)
    db.upsert_trending(conn, "youtube_search", top)
    db.save_raw("youtube_search", raw)
    return len(rows)


def collect_popular(conn, keywords: list[dict]) -> int:
    js = get(f"{API}/videos", params={"key": _key(), "part": "snippet,statistics", "chart": "mostPopular",
                                      "regionCode": "ID", "maxResults": 50}).json()
    items = [{"title": it["snippet"]["title"], "url": f"https://www.youtube.com/watch?v={it['id']}",
              "rank": i + 1, "traffic": it["statistics"].get("viewCount"),
              "detail": {"channel": it["snippet"]["channelTitle"], "tags": (it["snippet"].get("tags") or [])[:10]}}
             for i, it in enumerate(js.get("items", []))]
    db.save_raw("youtube_popular", js)
    return db.upsert_trending(conn, "youtube_popular", items)
