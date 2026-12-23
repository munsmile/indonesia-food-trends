"""Indonesian Wikipedia daily page views (Wikimedia REST API, CC0)."""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import quote

from .. import db
from ..config import source_cfg, today_wib
from ..http import get

PV = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/id.wikipedia/all-access/user/"
      "{title}/daily/{start}/{end}")
API = "https://id.wikipedia.org/w/api.php"


def resolve_titles(titles: list[str]) -> dict[str, str]:
    """Map requested titles to canonical article titles (follows redirects). Missing pages are dropped."""
    out: dict[str, str] = {}
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        js = get(API, params={"action": "query", "titles": "|".join(chunk), "redirects": 1,
                              "format": "json", "formatversion": 2}).json()
        q = js.get("query", {})
        norm = {n["from"]: n["to"] for n in q.get("normalized", [])}
        redir = {r["from"]: r["to"] for r in q.get("redirects", [])}
        existing = {p["title"] for p in q.get("pages", []) if not p.get("missing") and not p.get("invalid")}
        for t in chunk:
            c = norm.get(t, t)
            c = redir.get(c, c)
            if c in existing:
                out[t] = c
    return out


def search_title(term: str) -> str | None:
    js = get(API, params={"action": "opensearch", "search": term, "limit": 1, "namespace": 0,
                          "format": "json"}).json()
    return js[1][0] if len(js) > 1 and js[1] else None


def fetch_views(title: str, start, end) -> list[tuple]:
    url = PV.format(title=quote(title.replace(" ", "_"), safe=""), start=start.strftime("%Y%m%d"),
                    end=end.strftime("%Y%m%d"))
    try:
        items = get(url).json().get("items", [])
    except Exception as e:  # 404 = no views recorded yet
        if "404" in str(e):
            return []
        raise
    out = []
    for it in items:
        ts = it["timestamp"]
        out.append((f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}", it["views"]))
    return out


def collect(conn, keywords: list[dict], days: int | None = None) -> int:
    days = days or source_cfg("wikipedia").get("days", 60)
    wanted = {k["id"]: k["wiki"] for k in keywords if k.get("wiki")}
    cache = db.kv_get(conn, "wiki_titles", {})
    missing = [t for t in set(wanted.values()) if t not in cache]
    if missing:
        resolved = resolve_titles(missing)
        for t in missing:
            cache[t] = resolved.get(t)  # None = article does not exist
        db.kv_set(conn, "wiki_titles", cache)
    end = today_wib() - timedelta(days=1)  # page views are published the next day (UTC)
    start = end - timedelta(days=days)
    rows, raw, n_missing = [], {}, 0
    for kid, title in wanted.items():
        canonical = cache.get(title)
        if not canonical:
            n_missing += 1
            continue
        series = fetch_views(canonical, start, end)
        raw[kid] = series
        rows += [(d, "wikipedia", kid, "views", v) for d, v in series]
    db.save_raw("wikipedia", raw)
    db.upsert_daily(conn, rows)
    return len(rows)
