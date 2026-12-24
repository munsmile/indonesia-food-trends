"""Collection run (2~5 times a day) and daily processing.

collect_all():  run every enabled collector (daily-only sources run once per WIB day)
             -> classify trending items as food / not food (rules + optional Claude)
             -> update new-food candidates
             -> rebuild derived daily metrics (news article counts, trending appearances, manual deltas)
"""
from __future__ import annotations

import json
import logging
import traceback
from datetime import timedelta

from . import db, food_filter, llm
from .collectors import COLLECTORS, SKIP_ERRORS, Skip
from .http import redact
from .collectors.manual import derive_cumulative
from .config import load_keywords, settings, today_wib

log = logging.getLogger("idft")

TRENDING_SOURCES = ("google_trending", "youtube_popular", "google_rising", "news_discovery", "youtube_search")


def collect_all(only: list[str] | None = None, force: bool = False) -> list[dict]:
    keywords = load_keywords()
    results = []
    with db.session() as conn:
        # a run killed mid-way (Mac shut down, timeout) never finishes; close it so the log stays honest
        conn.execute("UPDATE runs SET status='aborted', message='process ended before finishing' "
                     "WHERE status='running' AND started_at < ?",
                     ((db.now_wib() - timedelta(hours=2)).isoformat(timespec="seconds"),))
        db.scrub_run_messages(conn)
        for name, fn in COLLECTORS.items():
            cfg = settings()["sources"].get(name, {})
            if only and name not in only:
                continue
            if not cfg.get("enabled", False) and not only:
                continue
            if cfg.get("frequency") == "daily" and not force and db.ran_ok_today(conn, name):
                results.append({"source": name, "status": "skipped", "message": "already collected today"})
                continue
            run_id = db.start_run(conn, name)
            try:
                n = fn(conn, keywords)
                conn.commit()
                db.finish_run(conn, run_id, "ok", n)
                results.append({"source": name, "status": "ok", "items": n})
            except Skip as e:
                db.finish_run(conn, run_id, "skipped", 0, str(e))
                results.append({"source": name, "status": "skipped", "message": str(e)})
            except SKIP_ERRORS as e:
                db.finish_run(conn, run_id, "not_configured", 0, str(e))
                results.append({"source": name, "status": "not_configured", "message": str(e)})
            except Exception as e:  # keep going with other sources
                conn.rollback()
                db.finish_run(conn, run_id, "error", 0, f"{e}\n{traceback.format_exc()[-1500:]}")
                results.append({"source": name, "status": "error", "message": redact(str(e))})
        post = process(conn)
        results.append({"source": "post-processing", "status": "ok", **post})
    return results


def process(conn) -> dict:
    n_cls = classify_trending(conn)
    n_cand = update_candidates(conn)
    n_daily = build_daily(conn)
    conn.commit()
    return {"classified": n_cls, "candidates": n_cand, "derived_rows": n_daily}


# ── food classification of trending lists ─────────────────────────────────────────────

_CLASSIFY_SYSTEM = (
    "You label Indonesian trending search queries, video titles and news headlines. For each item decide "
    "whether it is mainly about a food, dish, drink, snack, recipe or culinary trend. food_name is the generic "
    "dish/drink name in Indonesian lowercase (e.g. 'es kopi susu', 'mie pedas'), without brand or shop names; "
    "empty string when not food. keyword_id is the id from the given dictionary when the item is about one of "
    "those foods, otherwise empty string. Judge only from the text given."
)


def classify_trending(conn, days: int = 2) -> int:
    since = (today_wib() - timedelta(days=days)).isoformat()
    rows = conn.execute(
        f"SELECT rowid, source, title FROM trending_items WHERE is_food IS NULL AND date>=? "
        f"AND source IN ({','.join('?' * len(TRENDING_SOURCES))})", (since, *TRENDING_SOURCES)).fetchall()
    if not rows:
        return 0
    rule = {}
    for r in rows:
        is_food, kid = food_filter.classify(r["title"])
        if r["source"] == "youtube_search":  # already searched per keyword
            is_food = True
        rule[r["rowid"]] = (is_food, kid)
    llm_res = {}
    if settings()["llm"].get("classify_trending") and llm.enabled():
        pending = [r for r in rows if r["source"] != "youtube_search" and not rule[r["rowid"]][1]][:200]
        if pending:
            ids = [k["id"] for k in load_keywords()]
            schema = llm.obj({"items": {"type": "array", "items": llm.obj({
                "n": {"type": "integer"}, "is_food": {"type": "boolean"},
                "food_name": {"type": "string"}, "keyword_id": {"type": "string"}})}})
            listing = "\n".join(f"{i}. {r['title']}" for i, r in enumerate(pending))
            try:
                out = llm.ask_json(_CLASSIFY_SYSTEM,
                                   f"Keyword dictionary ids: {', '.join(ids)}\n\nItems:\n{listing}",
                                   schema, max_tokens=16000, effort="low")
                for it in out.get("items", []):
                    if 0 <= it["n"] < len(pending):
                        llm_res[pending[it["n"]]["rowid"]] = it
            except (llm.LLMUnavailable, json.JSONDecodeError) as e:
                log.warning("LLM classification skipped: %s", e)
    valid_ids = {k["id"] for k in load_keywords()}
    for r in rows:
        is_food, kid = rule[r["rowid"]]
        term, by = None, "rule"
        if r["rowid"] in llm_res:
            it = llm_res[r["rowid"]]
            is_food, by = it["is_food"], "llm"
            kid = it["keyword_id"] if it["keyword_id"] in valid_ids else kid
            term = it["food_name"].strip().lower() or None
        conn.execute("UPDATE trending_items SET is_food=?, matched=?, food_term=?, classified_by=? WHERE rowid=?",
                     (int(bool(is_food)), kid, term, by, r["rowid"]))
    return len(rows)


def update_candidates(conn, days: int = 1) -> int:
    """Food items that do not match any tracked keyword become 'new food' candidates."""
    since = (today_wib() - timedelta(days=days)).isoformat()
    tracked = {t for k in load_keywords() for t in k["terms"]}
    rows = conn.execute(
        "SELECT date, source, title, food_term, classified_by FROM trending_items "
        "WHERE is_food=1 AND matched IS NULL AND date>=?", (since,)).fetchall()
    seen_key = "candidate_seen"
    seen = set(db.kv_get(conn, seen_key, []))
    n = 0
    for r in rows:
        term = r["food_term"]
        if not term and r["source"] == "google_rising":
            term = r["title"].lower().removeprefix("resep ").removesuffix(" resep").strip()
        if not term or term in tracked or len(term) < 3:
            continue
        mark = f"{r['date']}|{r['source']}|{r['title']}"
        if mark in seen:
            continue
        seen.add(mark)
        existing = conn.execute("SELECT sources FROM candidates WHERE term=?", (term,)).fetchone()
        sources = set(json.loads(existing["sources"])) if existing else set()
        sources.add(r["source"])
        conn.execute(
            "INSERT INTO candidates(term,first_seen,last_seen,hits,sources,sample) VALUES(?,?,?,1,?,?) "
            "ON CONFLICT(term) DO UPDATE SET last_seen=excluded.last_seen, hits=hits+1, sources=excluded.sources",
            (term, r["date"], r["date"], json.dumps(sorted(sources)), r["title"][:300]))
        n += 1
    db.kv_set(conn, seen_key, sorted(seen)[-5000:])
    return n


# ── derived daily metrics ──────────────────────────────────────────────────────────────

def refilter_articles(conn) -> int:
    """Re-apply the current keyword dictionary (exclusions, longer-dish rule) to stored headlines."""
    from .collectors.news import _belongs
    from .config import keyword_map
    kws = keyword_map()
    bad = [(r["url"], r["keyword"]) for r in conn.execute("SELECT url, keyword, title FROM articles")
           if r["keyword"] in kws and not _belongs(r["title"], kws[r["keyword"]])]
    conn.executemany("DELETE FROM articles WHERE url=? AND keyword=?", bad)
    return len(bad)


def news_since(conn) -> str | None:
    """First day regular news collection ran. Earlier article counts come from the one-off backfill, which
    Google News caps at ~100 recent items, so they would make every keyword look like it is rising."""
    row = conn.execute("SELECT MIN(run_date) d FROM runs WHERE source='news' AND status='ok'").fetchone()
    return row["d"]


def build_daily(conn, days: int = 70) -> int:
    refilter_articles(conn)
    since = (today_wib() - timedelta(days=days)).isoformat()
    first = news_since(conn)
    conn.execute("DELETE FROM daily_metrics WHERE source='news' AND metric='articles'")
    rows = [] if first is None else [
        (r["pub_date"], "news", r["keyword"], "articles", r["n"]) for r in conn.execute(
            "SELECT pub_date, keyword, COUNT(*) n FROM articles WHERE pub_date>=? "
            "GROUP BY pub_date, keyword", (first,))]
    rows += [(r["date"], "trending", r["matched"], "appearances", r["n"]) for r in conn.execute(
        "SELECT date, matched, COUNT(*) n FROM trending_items WHERE matched IS NOT NULL AND date>=? "
        "AND source != 'youtube_search' GROUP BY date, matched", (since,))]
    db.upsert_daily(conn, rows)
    return len(rows) + derive_cumulative(conn)
