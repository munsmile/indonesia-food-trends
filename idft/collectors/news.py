"""Indonesian news headlines from Google News RSS (per keyword + generic 'viral food' discovery queries)."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import feedparser

from .. import db
from ..config import keyword_map, source_cfg, to_wib_date
from ..food_filter import match_keyword, match_term
from ..http import get

RSS = "https://news.google.com/rss/search?q={q}&hl=id&gl=ID&ceid=ID:id"


def search(query: str, window: str = "2d") -> list[dict]:
    q = quote(f"{query} when:{window}")
    feed = feedparser.parse(get(RSS.format(q=q)).content)
    out = []
    for e in feed.entries:
        title = e.get("title", "")
        publisher = (e.get("source") or {}).get("title")
        if publisher and title.endswith(f" - {publisher}"):
            title = title[: -len(publisher) - 3]
        try:
            dt = parsedate_to_datetime(e.get("published"))
        except Exception:
            dt = datetime.now(timezone.utc)
        out.append({"title": title.strip(), "url": e.get("link"), "publisher": publisher,
                    "published": dt.isoformat(), "pub_date": to_wib_date(dt).isoformat()})
    return out


def _belongs(title: str, keyword: dict) -> bool:
    """True when the title is about this keyword and not only about a longer dish that contains its term
    (e.g. 'pecel' should not count 'pecel lele' headlines, 'soto' should not count 'soto ayam')."""
    if not match_term(title, keyword["terms"], keyword["exclude"]):
        return False
    other = match_keyword(title)
    if other is None or other == keyword["id"]:
        return True
    longer = keyword_map()[other]["terms"]
    return not any(t in lt and t != lt for t in keyword["terms"] for lt in longer)


def articles_for(keyword: dict, window: str) -> list[dict]:
    """Headlines that actually contain one of the keyword's terms in the title."""
    term = keyword["terms"][0]
    found = search(f'"{term}"', window)
    return [dict(a, keyword=keyword["id"]) for a in found if _belongs(a["title"], keyword)]


def collect(conn, keywords: list[dict], window: str | None = None) -> int:
    cfg = source_cfg("news")
    window = window or cfg.get("window", "2d")
    pause = float(cfg.get("sleep_seconds", 1.0))
    n, raw, errors = 0, {}, 0
    for k in keywords:
        try:
            arts = articles_for(k, window)
        except Exception as e:
            errors += 1
            raw[k["id"]] = f"error: {e}"
            continue
        raw[k["id"]] = arts
        n += db.upsert_articles(conn, arts)
        time.sleep(pause)
    disc = []
    for q in cfg.get("discovery_queries", []):
        try:
            res = search(q, "1d")
        except Exception:
            continue
        disc += [{"title": a["title"], "url": a["url"], "rank": i + 1, "detail": {"query": q, "publisher": a["publisher"]}}
                 for i, a in enumerate(res[:40])]
        time.sleep(pause)
    db.upsert_trending(conn, "news_discovery", disc)
    db.save_raw("news", {"keywords": raw, "discovery": disc})
    if errors > len(keywords) / 2:
        raise RuntimeError(f"news: {errors}/{len(keywords)} keyword queries failed")
    return n
