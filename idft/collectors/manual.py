"""Manual CSV import for platforms without an open API (TikTok, Instagram counts read by hand,
GoFood/GrabFood/ShopeeFood best-seller lists, etc.).

CSV columns: date,source,keyword,metric,value
  - date: YYYY-MM-DD (WIB)
  - source: free text, e.g. tiktok, gofood (stored as source "manual" with metric "<source>_<metric>")
  - keyword: keyword id from keywords.yaml (or a food name; it will be slugified)
  - metric ending in "_cum" is a cumulative counter (e.g. hashtag total views). A daily "<name>_new" metric
    (difference from the previous value) is derived automatically.
Example:
  2026-12-22,tiktok,rendang,views_cum,1203000000
"""
from __future__ import annotations

import csv
from pathlib import Path

from .. import db
from ..config import keyword_map, slugify


def import_csv(conn, path: str | Path) -> int:
    known = keyword_map()
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            kid = r["keyword"].strip()
            kid = kid if kid in known else slugify(kid)
            metric = f"{r['source'].strip().lower()}_{r['metric'].strip().lower()}"
            rows.append((r["date"].strip(), "manual", kid, metric, float(str(r["value"]).replace(",", ""))))
    db.upsert_daily(conn, rows)
    derive_cumulative(conn)
    return len(rows)


def derive_cumulative(conn) -> int:
    """For every manual *_cum metric, store per-day increase as *_new (averaged over gaps between readings)."""
    from datetime import date
    cur = conn.execute("SELECT keyword, metric, date, value FROM daily_metrics "
                       "WHERE source='manual' AND metric LIKE '%\\_cum' ESCAPE '\\' ORDER BY keyword, metric, date")
    prev: dict[tuple, tuple] = {}
    rows = []
    for r in cur.fetchall():
        key = (r["keyword"], r["metric"])
        if key in prev:
            pd_, pv = prev[key]
            gap = (date.fromisoformat(r["date"]) - date.fromisoformat(pd_)).days or 1
            rows.append((r["date"], "manual", r["keyword"], r["metric"][:-4] + "_new", max(r["value"] - pv, 0) / gap))
        prev[key] = (r["date"], r["value"])
    db.upsert_daily(conn, rows)
    return len(rows)
