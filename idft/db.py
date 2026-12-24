"""SQLite storage: run log, daily metrics (analysis mart), trending items, articles, candidates."""
from __future__ import annotations

import gzip
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from typing import Iterable

from .config import DATA_DIR, now_wib

DB_PATH = DATA_DIR / "idft.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT, started_at TEXT, finished_at TEXT, run_date TEXT,
    status TEXT, n_items INTEGER, message TEXT);

-- 분석 마트: 날짜(WIB) x 소스 x 키워드 x 지표
CREATE TABLE IF NOT EXISTS daily_metrics(
    date TEXT, source TEXT, keyword TEXT, metric TEXT, value REAL, updated_at TEXT,
    PRIMARY KEY(date, source, keyword, metric));

-- 하루 안에 여러 번 수집되는 값의 원본 시점 기록
CREATE TABLE IF NOT EXISTS observations(
    ts TEXT, date TEXT, source TEXT, keyword TEXT, metric TEXT, value REAL,
    PRIMARY KEY(ts, source, keyword, metric));

-- 인기 검색어·인기 영상·발견용 기사 등 "급상승 목록"
CREATE TABLE IF NOT EXISTS trending_items(
    date TEXT, source TEXT, title TEXT, url TEXT, best_rank INTEGER, hits INTEGER,
    traffic TEXT, detail TEXT, first_ts TEXT, last_ts TEXT,
    is_food INTEGER, matched TEXT, food_term TEXT, classified_by TEXT,
    PRIMARY KEY(date, source, title));

CREATE TABLE IF NOT EXISTS articles(
    url TEXT, keyword TEXT, title TEXT, publisher TEXT, published TEXT, pub_date TEXT,
    first_seen TEXT, PRIMARY KEY(url, keyword));

-- 추적 목록에 없는 신규 음식 후보
CREATE TABLE IF NOT EXISTS candidates(
    term TEXT PRIMARY KEY, first_seen TEXT, last_seen TEXT, hits INTEGER,
    sources TEXT, sample TEXT, status TEXT DEFAULT 'new');

CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);

CREATE INDEX IF NOT EXISTS ix_daily_kw ON daily_metrics(keyword, date);
CREATE INDEX IF NOT EXISTS ix_articles_kw ON articles(keyword, pub_date);
CREATE INDEX IF NOT EXISTS ix_trending_date ON trending_items(date);
"""


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def session():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _iso(d) -> str:
    return d.isoformat() if isinstance(d, (date, datetime)) else str(d)


def upsert_daily(conn, rows: Iterable[tuple]) -> int:
    """rows: (date, source, keyword, metric, value)"""
    ts = now_wib().isoformat(timespec="seconds")
    data = [(_iso(d), s, k, m, float(v), ts) for d, s, k, m, v in rows if v is not None]
    conn.executemany(
        "INSERT INTO daily_metrics(date,source,keyword,metric,value,updated_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(date,source,keyword,metric) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        data,
    )
    return len(data)


def record_observations(conn, source: str, rows: list[tuple]) -> int:
    """rows: (keyword, metric, value). Stores the intraday point and keeps the daily MAX in daily_metrics."""
    now = now_wib()
    ts, d = now.isoformat(timespec="seconds"), now.date().isoformat()
    conn.executemany(
        "INSERT OR REPLACE INTO observations(ts,date,source,keyword,metric,value) VALUES(?,?,?,?,?,?)",
        [(ts, d, source, k, m, float(v)) for k, m, v in rows if v is not None],
    )
    conn.executemany(
        "INSERT INTO daily_metrics(date,source,keyword,metric,value,updated_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(date,source,keyword,metric) DO UPDATE SET "
        "value=MAX(daily_metrics.value, excluded.value), updated_at=excluded.updated_at",
        [(d, source, k, m, float(v), ts) for k, m, v in rows if v is not None],
    )
    return len(rows)


def upsert_trending(conn, source: str, items: list[dict]) -> int:
    """items: {title, url, rank, traffic, detail(dict|list)}"""
    now = now_wib()
    ts, d = now.isoformat(timespec="seconds"), now.date().isoformat()
    for it in items:
        conn.execute(
            "INSERT INTO trending_items(date,source,title,url,best_rank,hits,traffic,detail,first_ts,last_ts) "
            "VALUES(?,?,?,?,?,1,?,?,?,?) ON CONFLICT(date,source,title) DO UPDATE SET "
            "best_rank=MIN(best_rank, excluded.best_rank), hits=hits+1, traffic=excluded.traffic, "
            "detail=excluded.detail, last_ts=excluded.last_ts, url=COALESCE(excluded.url, url)",
            (d, source, it["title"][:500], it.get("url"), it.get("rank"), it.get("traffic"),
             json.dumps(it.get("detail") or {}, ensure_ascii=False), ts, ts),
        )
    return len(items)


def upsert_articles(conn, rows: list[dict]) -> int:
    ts = now_wib().isoformat(timespec="seconds")
    n = 0
    for r in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO articles(url,keyword,title,publisher,published,pub_date,first_seen) "
            "VALUES(?,?,?,?,?,?,?)",
            (r["url"], r["keyword"], r["title"], r.get("publisher"), r.get("published"), r["pub_date"], ts),
        )
        n += cur.rowcount
    return n


def start_run(conn, source: str) -> int:
    now = now_wib()
    cur = conn.execute(
        "INSERT INTO runs(source,started_at,run_date,status) VALUES(?,?,?,'running')",
        (source, now.isoformat(timespec="seconds"), now.date().isoformat()),
    )
    conn.commit()
    return cur.lastrowid


def finish_run(conn, run_id: int, status: str, n_items: int = 0, message: str = "") -> None:
    from .http import redact
    conn.execute(
        "UPDATE runs SET finished_at=?, status=?, n_items=?, message=? WHERE id=?",
        (now_wib().isoformat(timespec="seconds"), status, n_items, redact(message)[:2000], run_id),
    )
    conn.commit()


def scrub_run_messages(conn) -> int:
    """Redact keys from messages written before redaction existed."""
    from .http import redact
    rows = [(redact(r["message"]), r["id"]) for r in conn.execute(
        "SELECT id, message FROM runs WHERE message LIKE '%key=%' OR message LIKE '%token=%'")]
    rows = [(m, i) for m, i in rows if "=***" in m]
    conn.executemany("UPDATE runs SET message=? WHERE id=?", rows)
    return len(rows)


def ran_ok_today(conn, source: str) -> bool:
    d = now_wib().date().isoformat()
    row = conn.execute(
        "SELECT 1 FROM runs WHERE source=? AND run_date=? AND status='ok' LIMIT 1", (source, d)
    ).fetchone()
    return row is not None


def kv_get(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def kv_set(conn, key: str, value) -> None:
    conn.execute("INSERT OR REPLACE INTO kv(key,value) VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))


def save_raw(source: str, payload) -> None:
    """Data Lake: keep every raw response so processing can be redone later."""
    now = now_wib()
    folder = DATA_DIR / "raw" / source / now.date().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{now.strftime('%H%M%S')}.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, default=str)
