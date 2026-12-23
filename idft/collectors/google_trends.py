"""Google Trends search interest for Indonesia (pytrends, unofficial) + Google trending-now RSS.

Google Trends only compares 5 terms at once and scales each request to 0-100, so every batch contains the
same anchor term and every value is stored as "% of the anchor's average in that batch". That keeps values
comparable across batches.
"""
from __future__ import annotations

import random
import time

import feedparser

from .. import db
from ..config import source_cfg
from ..http import get

TRENDING_RSS = "https://trends.google.com/trending/rss?geo={geo}"


def _client():
    from pytrends.request import TrendReq
    # retries must stay 0: pytrends' own retry uses an urllib3 argument removed in urllib3 2.x
    return TrendReq(hl="id-ID", tz=-420, timeout=(10, 30), retries=0)


def _retry(fn, attempts: int = 3, wait: float = 20.0):
    """Google answers 429 when hit too often; back off and try again."""
    for i in range(attempts):
        try:
            return fn()
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(wait * (i + 1) + random.uniform(0, 5))


def _sleep(cfg):
    lo, hi = cfg.get("sleep_seconds", [6, 12])
    time.sleep(random.uniform(lo, hi))


def interest(terms: list[str], timeframe: str, cat: int, anchor: str, pytrends=None, sleep_cfg=None):
    """Return {term: [(date_iso, value_relative_to_anchor)]} for all terms (anchor included)."""
    py = pytrends or _client()
    out: dict[str, list] = {}
    others = [t for t in dict.fromkeys(terms) if t != anchor]
    batches = [others[i:i + 4] for i in range(0, len(others), 4)] or [[]]
    for bi, batch in enumerate(batches):
        def fetch(kw=[anchor] + batch):
            py.build_payload(kw, geo="ID", timeframe=timeframe, cat=cat)
            return py.interest_over_time()
        df = _retry(fetch)
        if df is None or df.empty:
            continue
        if "isPartial" in df.columns:  # today's value is incomplete
            df = df[~df["isPartial"].astype(bool)]
        base = df[anchor].mean()
        if not base:
            continue
        for term in [anchor] + batch:
            if term == anchor and anchor in out:
                continue
            out[term] = [(idx.date().isoformat(), round(float(v) / base * 100, 3)) for idx, v in df[term].items()]
        if bi < len(batches) - 1 and sleep_cfg is not None:
            _sleep(sleep_cfg)
    return out


def rising_queries(seed: str, cat: int, timeframe: str = "now 7-d", pytrends=None) -> list[dict]:
    py = pytrends or _client()
    def fetch():
        py.build_payload([seed], geo="ID", timeframe=timeframe, cat=cat)
        return py.related_queries()
    rq = _retry(fetch, attempts=2).get(seed, {})
    df = rq.get("rising")
    if df is None or df.empty:
        return []
    return [{"query": r["query"], "value": str(r["value"])} for _, r in df.iterrows()]


def collect(conn, keywords: list[dict]) -> int:
    cfg = source_cfg("google_trends")
    anchor = cfg.get("anchor", "nasi goreng")
    term_to_kid = {k["terms"][0]: k["id"] for k in keywords}
    py = _client()
    series = interest(list(term_to_kid), cfg.get("timeframe", "today 3-m"), cfg.get("category", 71), anchor,
                      pytrends=py, sleep_cfg=cfg)
    rows = []
    for term, pts in series.items():
        kid = term_to_kid.get(term)
        if kid:
            rows += [(d, "google_trends", kid, "interest", v) for d, v in pts]
    db.upsert_daily(conn, rows)
    raw = {"interest": series, "rising": {}}
    # discovery: rising related queries for generic food seeds
    items = []
    for seed in cfg.get("discovery_seeds", []):
        try:
            _sleep(cfg)
            rq = rising_queries(seed, cfg.get("category", 71), pytrends=py)
        except Exception as e:  # rate limits here should not fail the whole run
            raw["rising"][seed] = f"error: {e}"
            continue
        raw["rising"][seed] = rq
        items += [{"title": r["query"], "rank": i + 1, "traffic": r["value"], "detail": {"seed": seed}}
                  for i, r in enumerate(rq)]
    db.upsert_trending(conn, "google_rising", items)
    db.save_raw("google_trends", raw)
    if not rows:
        raise RuntimeError("Google Trends returned no data (possibly rate-limited, HTTP 429)")
    return len(rows)


def collect_trending(conn, keywords: list[dict]) -> int:
    geo = source_cfg("google_trending").get("geo", "ID")
    content = get(TRENDING_RSS.format(geo=geo)).content
    feed = feedparser.parse(content)
    items = []
    for i, e in enumerate(feed.entries):
        news = []
        for key in ("ht_news_item_title",):
            if e.get(key):
                news.append(e.get(key))
        items.append({"title": e.get("title", "").strip(), "url": e.get("ht_news_item_url") or e.get("link"),
                      "rank": i + 1, "traffic": e.get("ht_approx_traffic"),
                      "detail": {"news": news, "published": e.get("published")}})
    db.save_raw("google_trending", content.decode("utf-8", "replace"))
    return db.upsert_trending(conn, "google_trending", [x for x in items if x["title"]])
