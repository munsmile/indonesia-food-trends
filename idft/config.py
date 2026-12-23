"""Settings, keyword dictionary and time helpers."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = Path(os.getenv("IDFT_DATA_DIR", ROOT / "data"))
REPORTS_DIR = ROOT / "reports"
CUSTOM_KEYWORDS = CONFIG_DIR / "keywords_custom.yaml"

load_dotenv(ROOT / ".env")

WIB = ZoneInfo("Asia/Jakarta")


@lru_cache
def settings() -> dict:
    return yaml.safe_load((CONFIG_DIR / "settings.yaml").read_text(encoding="utf-8"))


def source_cfg(name: str) -> dict:
    return settings()["sources"].get(name, {})


def _normalize_keyword(item: dict) -> dict:
    item = dict(item)
    item.setdefault("terms", [item["name"].lower()])
    item["terms"] = [str(t).lower() for t in item["terms"]]
    item.setdefault("category", "main")
    item.setdefault("wiki", None)
    item.setdefault("hashtag", None)
    item["exclude"] = [str(x).lower() for x in item.get("exclude") or []]
    item.setdefault("custom", False)
    return item


def load_keywords() -> list[dict]:
    """Keyword dictionary: config/keywords.yaml + config/keywords_custom.yaml."""
    items = yaml.safe_load((CONFIG_DIR / "keywords.yaml").read_text(encoding="utf-8"))["foods"]
    if CUSTOM_KEYWORDS.exists():
        custom = yaml.safe_load(CUSTOM_KEYWORDS.read_text(encoding="utf-8")) or {}
        for c in custom.get("foods") or []:
            c["custom"] = True
            items.append(c)
    seen, out = set(), []
    for it in items:
        it = _normalize_keyword(it)
        if it["id"] in seen:
            continue
        seen.add(it["id"])
        out.append(it)
    return out


def keyword_map() -> dict[str, dict]:
    return {k["id"]: k for k in load_keywords()}


def slugify(text: str) -> str:
    return "-".join("".join(c if c.isalnum() else " " for c in text.lower()).split())


def add_custom_keyword(name: str, terms: list[str] | None = None, wiki: str | None = None,
                       hashtag: str | None = None, category: str = "main") -> dict:
    """Append a keyword to keywords_custom.yaml (used by the dashboard and CLI)."""
    kid = slugify(name)
    if kid in keyword_map():
        return keyword_map()[kid]
    data = {"foods": []}
    if CUSTOM_KEYWORDS.exists():
        data = yaml.safe_load(CUSTOM_KEYWORDS.read_text(encoding="utf-8")) or {"foods": []}
        data.setdefault("foods", [])
    entry = {
        "id": kid, "name": name, "category": category,
        "terms": terms or [name.lower()], "wiki": wiki,
        "hashtag": hashtag if hashtag is not None else name.lower().replace(" ", "").replace("-", ""),
    }
    data["foods"].append(entry)
    CUSTOM_KEYWORDS.write_text(
        "# 대시보드/CLI에서 추가한 키워드 (자동 생성)\n" + yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return _normalize_keyword(entry)


@lru_cache
def events() -> list[dict]:
    raw = yaml.safe_load((CONFIG_DIR / "events.yaml").read_text(encoding="utf-8"))["events"]
    out = []
    for e in raw:
        start = e["start"] if isinstance(e["start"], date) else date.fromisoformat(str(e["start"]))
        end = e["end"] if isinstance(e["end"], date) else date.fromisoformat(str(e["end"]))
        out.append({**e, "start": start, "end": end, "foods": e.get("foods") or [],
                    "lead_days": int(e.get("lead_days", 0))})
    return out


def events_in_window(start: date, end: date, keyword_id: str | None = None) -> list[dict]:
    """Events whose influence period (start - lead_days .. end) overlaps [start, end]."""
    hits = []
    for e in events():
        lo = e["start"] - timedelta(days=e["lead_days"])
        if lo <= end and e["end"] >= start and (keyword_id is None or keyword_id in e["foods"]):
            hits.append(e)
    return hits


def now_wib() -> datetime:
    return datetime.now(WIB)


def today_wib() -> date:
    return now_wib().date()


def to_wib_date(dt: datetime) -> date:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(WIB).date()


def last_completed_week_end(ref: date | None = None) -> date:
    """Most recent Sunday strictly before `ref` (weeks run Monday..Sunday)."""
    ref = ref or today_wib()
    delta = (ref.weekday() + 1) % 7 or 7
    return ref - timedelta(days=delta)
