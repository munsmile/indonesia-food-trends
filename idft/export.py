"""Static site export for GitHub Pages.

GitHub Pages only serves files, so the SQLite DB stays on the GitHub Actions side (stored as a release asset)
and every run writes the parts the dashboard needs as JSON next to the HTML/JS in web/.

site/
  index.html, app.js, style.css      (copied from web/)
  data/summary.json                  weekly table (last complete week) + rolling 7 days
  data/keywords.json                 tracked foods
  data/series/<id>.json              daily series per metric, recent headlines, latest cause analysis
  data/explore/<slug>.json           on-demand analyses requested through GitHub Issues
  data/candidates.json, trending.json, status.json
  reports/<YYYY-Www>.md, reports/index.json
"""
from __future__ import annotations

import json
import math
import shutil
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import db
from .http import redact
from .analysis import SIGNAL_LABELS, analyze_week, load_daily, metric_cfgs
from .causes import CAUSE_LABELS, CONF_LABELS
from .config import REPORTS_DIR, ROOT, last_completed_week_end, load_keywords, now_wib, today_wib

WEB_DIR = ROOT / "web"


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return None if math.isnan(o) or math.isinf(o) else round(float(o), 4)
    if isinstance(o, (pd.Timestamp,)):
        return o.date().isoformat()
    return o


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_clean(obj), ensure_ascii=False, separators=(",", ":"), default=str), encoding="utf-8")


COLS = ["keyword", "name", "category", "rank", "rank_change", "index", "momentum", "signal", "n_sources",
        "sources_up", "sources_down", "peak_day", "peak_ratio", "sustained", "emerging", "events", "yoy"]


def _table(conn, week_end) -> dict:
    t = analyze_week(conn, week_end)
    if t.empty:
        return {"week_end": week_end.isoformat(), "rows": []}
    rows = t[COLS].to_dict("records")
    return {"week_start": (week_end - timedelta(days=6)).isoformat(), "week_end": week_end.isoformat(), "rows": rows}


def _latest_report() -> dict | None:
    files = sorted(REPORTS_DIR.glob("*.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) | {"name": files[-1].stem} if files else None


def build(out: Path | None = None) -> Path:
    out = out or ROOT / "site"
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(WEB_DIR, out)
    d = out / "data"
    kws = load_keywords()
    labels = {m["key"]: m["label"] for m in metric_cfgs()} | {"trending:appearances": "급상승 목록 등장"}
    rep = _latest_report()
    with db.session() as conn:
        db.scrub_run_messages(conn)
        weekly = _table(conn, last_completed_week_end())
        rolling = _table(conn, today_wib() - timedelta(days=1))
        _write(d / "summary.json", {
            "generated_at": now_wib().isoformat(timespec="minutes"), "weekly": weekly, "rolling": rolling,
            "signal_labels": SIGNAL_LABELS, "metric_labels": labels,
            "report": None if not rep else {k: rep.get(k) for k in ("name", "week_start", "week_end", "analysis_by",
                                                                    "overview_ko", "actions_ko")},
        })
        _write(d / "keywords.json", [{k: kw[k] for k in ("id", "name", "category", "terms")} for kw in kws])

        end = today_wib()
        df = load_daily(conn, end - timedelta(days=400), end)
        df = df[df["key"].isin(labels)]
        causes = (rep or {}).get("causes", {})
        for kw in kws:
            sub = df[df["keyword"] == kw["id"]]
            series = {}
            for key, g in sub.groupby("key"):
                g = g.sort_values("date")
                series[key] = [[t.date().isoformat(), v] for t, v in zip(g["date"], g["value"])]
            arts = [dict(r) for r in conn.execute(
                "SELECT pub_date, title, publisher, url FROM articles WHERE keyword=? ORDER BY pub_date DESC LIMIT 20",
                (kw["id"],))]
            c = causes.get(kw["id"])
            if c:
                c = c | {"cause_label": CAUSE_LABELS.get(c["cause_type"]), "conf_label": CONF_LABELS.get(c["confidence"]),
                         "report": rep["name"]}
            _write(d / "series" / f"{kw['id']}.json", {"keyword": kw, "series": series, "articles": arts, "cause": c})

        _write(d / "candidates.json", [dict(r) | {"sources": json.loads(r["sources"])} for r in conn.execute(
            "SELECT term, hits, sources, sample, first_seen, last_seen FROM candidates WHERE status='new' "
            "ORDER BY last_seen DESC, hits DESC LIMIT 200")])
        _write(d / "trending.json", [dict(r) for r in conn.execute(
            "SELECT date, source, title, url, traffic, matched, food_term FROM trending_items "
            "WHERE is_food=1 AND date>=? ORDER BY date DESC, best_rank LIMIT 300",
            ((end - timedelta(days=7)).isoformat(),))])
        _write(d / "status.json", {
            "runs": [dict(r) | {"message": redact(r["message"])} for r in conn.execute(
                "SELECT source, status, n_items, started_at, finished_at, substr(message,1,200) message "
                "FROM runs ORDER BY id DESC LIMIT 80")],
            "daily": [dict(r) for r in conn.execute(
                "SELECT run_date, source, SUM(status='ok') ok, SUM(status='error') error FROM runs "
                "WHERE run_date>=? GROUP BY run_date, source ORDER BY run_date DESC",
                ((end - timedelta(days=14)).isoformat(),))],
        })
        explored = []
        for r in conn.execute("SELECT key, value FROM kv WHERE key LIKE 'explore:%'"):
            obj = json.loads(r["value"])
            slug = r["key"].split(":", 1)[1]
            _write(d / "explore" / f"{slug}.json", obj)
            explored.append({"slug": slug, "term": obj["term"], "fetched_at": obj["fetched_at"]})
        _write(d / "explore" / "index.json", sorted(explored, key=lambda e: e["fetched_at"], reverse=True))

    rd = out / "reports"
    rd.mkdir(exist_ok=True)
    names = []
    for f in sorted(REPORTS_DIR.glob("*.md"), reverse=True):
        shutil.copy(f, rd / f.name)
        names.append(f.stem)
    _write(rd / "index.json", names)
    (out / ".nojekyll").write_text("")
    return out


def save_exploration(conn, data: dict, stats: dict, report_md: str, by: str) -> str:
    """Store an on-demand keyword analysis so the next site build publishes it."""
    from .config import slugify

    def ser(key):
        s = data.get(key)
        return [] if s is None else [[t.date().isoformat(), v] for t, v in s.sort_index().items()]

    slug = slugify(data["term"])
    obj = {
        "term": data["term"], "fetched_at": now_wib().isoformat(timespec="minutes"), "report_by": by,
        "series": {k: ser(k) for k in ("gt_daily", "gt_weekly", "wiki", "news_daily")},
        "wiki_title": data.get("wiki_title"), "stats": stats, "report_markdown": report_md,
        "related_rising": data.get("related_rising", []), "related_top": data.get("related_top", []),
        "regions": data.get("regions", {}),
        "articles": [{k: a.get(k) for k in ("pub_date", "title", "publisher", "url")} for a in data.get("articles", [])[:30]],
        "youtube": [{"title": v["title"], "views": v.get("views"), "channel": v["channel"],
                     "url": f"https://www.youtube.com/watch?v={v['id']}"} for v in data.get("youtube", [])[:10]],
        "errors": {k: redact(str(v)) for k, v in data.get("errors", {}).items()},
    }
    db.kv_set(conn, f"explore:{slug}", _clean(obj))
    return slug
