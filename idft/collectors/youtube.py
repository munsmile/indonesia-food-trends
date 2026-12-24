"""YouTube Data API v3 (needs YOUTUBE_API_KEY).

Quota (default 10,000 units/day): search.list = 100 units, videos.list = 1 unit.
- youtube_search: one search per keyword (~101 units) -> ~70 keywords fits in the daily quota. The quota day
  resets at midnight US Pacific time (15:00/16:00 WIB), so the search runs once per *quota* day, not per WIB day,
  and stops before the unit budget is used up.
- youtube_popular (each run): Indonesia's most-popular chart (1 unit), filtered for food later.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from .. import db
from ..config import settings, source_cfg
from ..food_filter import match_term
from ..http import redact
from . import Skip

API = "https://www.googleapis.com/youtube/v3"


class MissingKey(RuntimeError):
    pass


class QuotaExceeded(RuntimeError):
    pass


PACIFIC = ZoneInfo("America/Los_Angeles")
UNITS = {"search": 100, "videos": 1}


def quota_day() -> str:
    return datetime.now(PACIFIC).date().isoformat()


def _units(conn, add: int = 0) -> int:
    key = f"yt_units:{quota_day()}"
    used = db.kv_get(conn, key, 0) + add
    if add:
        db.kv_set(conn, key, used)
        conn.commit()
    return used


def get(endpoint: str, conn=None, **params) -> dict:
    """YouTube call with unit accounting. No automatic retry on 403/429: those mean quota, retrying only burns more."""
    cost = UNITS.get(endpoint, 1)
    budget = source_cfg("youtube_search").get("daily_unit_budget", 9500)

    def call(c):
        if _units(c) + cost > budget:
            raise QuotaExceeded(f"YouTube 일일 사용 한도 {budget} units 도달 (리셋: 15:00/16:00 WIB)")
        _units(c, cost)
        r = requests.get(f"{API}/{endpoint}", params={"key": _key(), **params}, timeout=settings()["http"]["timeout"],
                         headers={"User-Agent": settings()["http"]["user_agent"]})
        if r.status_code in (403, 429):
            reason = ""
            try:
                reason = r.json()["error"]["errors"][0]["reason"]
            except Exception:
                pass
            if r.status_code == 429 or "quota" in reason.lower() or "rateLimit" in reason:
                raise QuotaExceeded(f"YouTube API 할당량 초과 ({r.status_code} {reason})")
        if not r.ok:
            raise requests.HTTPError(redact(f"YouTube API {r.status_code}: {r.text[:300]}"))
        return r.json()

    if conn is not None:
        return call(conn)
    with db.session() as c:
        return call(c)


def _key() -> str:
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        raise MissingKey("YOUTUBE_API_KEY is not set (.env)")
    return key


def search_recent(term: str, days: int = 7, max_results: int = 50, conn=None) -> list[dict]:
    after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    js = get("search", conn, part="snippet", q=term, type="video", regionCode="ID", relevanceLanguage="id",
             publishedAfter=after, order="viewCount", maxResults=max_results)
    vids = [{"id": it["id"]["videoId"], "title": it["snippet"]["title"],
             "channel": it["snippet"]["channelTitle"], "published": it["snippet"]["publishedAt"]}
            for it in js.get("items", []) if it.get("id", {}).get("videoId")]
    if vids:
        stats = get("videos", conn, part="statistics", id=",".join(v["id"] for v in vids))
        views = {s["id"]: int(s["statistics"].get("viewCount", 0)) for s in stats.get("items", [])}
        for v in vids:
            v["views"] = views.get(v["id"], 0)
    return vids


def collect_search(conn, keywords: list[dict]) -> int:
    _key()
    day = quota_day()
    if db.kv_get(conn, "yt_search_day") == day:
        raise Skip(f"이번 YouTube 할당량 하루({day} 태평양 시간)에 이미 검색함")
    days = source_cfg("youtube_search").get("days", 7)
    rows, raw, top = [], {}, []
    stopped = None
    for k in keywords:
        try:
            vids = [v for v in search_recent(k["terms"][0], days, conn=conn)
                    if match_term(v["title"], k["terms"], k["exclude"])]
        except QuotaExceeded as e:
            stopped = str(e)
            break
        raw[k["id"]] = vids
        rows.append((k["id"], "new_videos", len(vids)))
        rows.append((k["id"], "views", sum(v.get("views", 0) for v in vids)))
        top += [{"title": v["title"], "url": f"https://www.youtube.com/watch?v={v['id']}", "rank": i + 1,
                 "traffic": str(v.get("views")), "detail": {"keyword": k["id"], "channel": v["channel"]}}
                for i, v in enumerate(sorted(vids, key=lambda x: -x.get("views", 0))[:3])]
    if stopped and not rows:  # quota already used up elsewhere: try again after the next reset
        raise Skip(stopped)
    db.record_observations(conn, "youtube_search", rows)
    db.upsert_trending(conn, "youtube_search", top)
    db.save_raw("youtube_search", raw)
    db.kv_set(conn, "yt_search_day", day)
    return len(rows) // 2


def collect_popular(conn, keywords: list[dict]) -> int:
    try:
        js = get("videos", conn, part="snippet,statistics", chart="mostPopular", regionCode="ID", maxResults=50)
    except QuotaExceeded as e:
        raise Skip(str(e)) from e
    items = [{"title": it["snippet"]["title"], "url": f"https://www.youtube.com/watch?v={it['id']}",
              "rank": i + 1, "traffic": it["statistics"].get("viewCount"),
              "detail": {"channel": it["snippet"]["channelTitle"], "tags": (it["snippet"].get("tags") or [])[:10]}}
             for i, it in enumerate(js.get("items", []))]
    db.save_raw("youtube_popular", js)
    return db.upsert_trending(conn, "youtube_popular", items)
