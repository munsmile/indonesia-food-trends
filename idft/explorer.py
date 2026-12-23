"""On-demand analysis of any keyword typed in the dashboard (tracked or not).

Fetches live: Google Trends (12 months weekly + 90 days daily, related rising queries, regions),
Wikipedia views, Google News headlines (30 days), YouTube (if key). Then computes the same
week-vs-8-weeks statistics and optionally asks Claude for a written analysis.
"""
from __future__ import annotations

import json
import math
from datetime import timedelta

import pandas as pd

from . import llm
from .analysis import window_stats
from .collectors import google_trends, news, wikipedia, youtube
from .config import settings, source_cfg, today_wib
from .food_filter import match_term


def fetch(term: str, include_youtube: bool = True) -> dict:
    term = term.strip()
    out: dict = {"term": term, "errors": {}}
    gcfg = source_cfg("google_trends")
    anchor, cat = gcfg.get("anchor", "nasi goreng"), gcfg.get("category", 71)
    try:
        py = google_trends._client()
        # own scale (period average = 100): a niche term measured against a big anchor collapses to ~0
        for tf, key in (("today 3-m", "gt_daily"), ("today 12-m", "gt_weekly")):
            s = google_trends.interest([], tf, cat, term, pytrends=py)
            out[key] = pd.Series({pd.Timestamp(d): v for d, v in s.get(term, [])}, dtype=float)
        py.build_payload([term], geo="ID", timeframe="today 3-m", cat=cat)
        rel = py.related_queries().get(term, {})
        out["related_rising"] = [] if rel.get("rising") is None else rel["rising"].head(15).to_dict("records")
        out["related_top"] = [] if rel.get("top") is None else rel["top"].head(15).to_dict("records")
        reg = py.interest_by_region(resolution="REGION", inc_low_vol=False)
        out["regions"] = reg[term].sort_values(ascending=False).head(10).to_dict() if term in reg else {}
    except Exception as e:
        out["errors"]["google_trends"] = str(e)
    try:
        title = wikipedia.search_title(term)
        out["wiki_title"] = title
        if title:
            end = today_wib() - timedelta(days=1)
            pts = wikipedia.fetch_views(title, end - timedelta(days=365), end)
            out["wiki"] = pd.Series({pd.Timestamp(d): v for d, v in pts}, dtype=float)
    except Exception as e:
        out["errors"]["wikipedia"] = str(e)
    try:
        arts = [a for a in news.search(f'"{term}"', "30d") if match_term(a["title"], [term.lower()])]
        out["articles"] = arts
        cnt = pd.Series([a["pub_date"] for a in arts]).value_counts() if arts else pd.Series(dtype=float)
        idx = pd.date_range(today_wib() - timedelta(days=29), today_wib())
        out["news_daily"] = pd.Series({pd.Timestamp(k): v for k, v in cnt.items()}, dtype=float).reindex(idx, fill_value=0)
    except Exception as e:
        out["errors"]["news"] = str(e)
    if include_youtube:
        try:
            vids = [v for v in youtube.search_recent(term, 7) if match_term(v["title"], [term.lower()])]
            out["youtube"] = sorted(vids, key=lambda v: -v.get("views", 0))
        except youtube.MissingKey:
            out["errors"]["youtube"] = "YOUTUBE_API_KEY 미설정"
        except Exception as e:
            out["errors"]["youtube"] = str(e)
    return out


def summarize(data: dict) -> dict:
    """Week-vs-baseline stats per source, using the most recent complete day as week end."""
    acfg = settings()["analysis"]
    res = {}
    for key, label in (("gt_daily", "Google 검색(90일)"), ("wiki", "위키백과"), ("news_daily", "뉴스 기사")):
        s = data.get(key)
        if s is None or len(s) == 0:
            continue
        s = s.sort_index()
        we = s.dropna().index.max().date()
        st = window_stats(s.asfreq("D"), we, min(acfg["baseline_weeks"], max(1, (len(s) // 7) - 1)), 4)
        if st:
            res[label] = {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in st.items()}
    g = data.get("gt_weekly")
    if g is not None and len(g) >= 26:
        last12, prev12 = g.iloc[-12:].mean(), g.iloc[-24:-12].mean()
        res["Google 검색(12개월 추세)"] = {"last_12w_avg": round(last12, 2), "prev_12w_avg": round(prev12, 2),
                                         "growth": None if not prev12 else last12 / prev12 - 1}
    return res


_SYSTEM = (
    "You are a food-trend analyst for the Indonesian market. Write in Korean, in Markdown, for a Korean business "
    "reader. Use only the data provided: search interest (relative to the anchor term 'nasi goreng' = 100), "
    "Wikipedia views, news headlines, YouTube videos, related queries and regions. Structure: "
    "## 한 줄 결론, ## 추이 (numbers), ## 원인 분석 (cite headline URLs from the data), ## 관련 검색어·지역, "
    "## 시사점 (what to do), ## 신뢰도와 한계. If the data is thin or contradictory, say so plainly; "
    "do not invent facts or URLs."
)


def llm_report(data: dict, stats: dict) -> str:
    payload = {
        "term": data["term"], "stats": stats,
        "google_weekly_last_26": {} if data.get("gt_weekly") is None else
        {d.date().isoformat(): round(v, 1) for d, v in data["gt_weekly"].iloc[-26:].items()},
        "related_rising": data.get("related_rising", []), "related_top": data.get("related_top", []),
        "regions": data.get("regions", {}),
        "headlines": [{k: a[k] for k in ("pub_date", "title", "publisher", "url")} for a in data.get("articles", [])[:30]],
        "youtube_top": [{"title": v["title"], "views": v.get("views"), "channel": v["channel"]}
                        for v in data.get("youtube", [])[:10]],
        "collection_errors": data.get("errors", {}),
    }
    out = llm.ask_json(_SYSTEM, json.dumps(payload, ensure_ascii=False, default=str),
                       llm.obj({"report_markdown": {"type": "string"}}), effort="medium")
    return out["report_markdown"]


_MIN_DAILY = {"뉴스 기사": 0.5, "위키백과": 20}  # same noise floors as the weekly analysis


def rule_report(data: dict, stats: dict) -> str:
    L = [f"## {data['term']} 요약 (규칙 기반)", ""]
    for label, st in stats.items():
        g = st.get("growth")
        if "cur" in st:
            base = "없음" if st.get("base") is None else f"{st['base']:.1f}"
            chg = "계산 불가(이전 값 0)" if g is None else f"{g * 100:+.0f}%"
            floor = _MIN_DAILY.get(label, 0)
            if max(st.get("cur") or 0, st.get("base") or 0) < floor:
                chg = f"양이 적어 변화율 생략(하루 {floor} 미만)"
            L.append(f"- **{label}**: 최근 7일 평균 {st['cur']:.1f}, 이전 평균 {base} → {chg}")
        else:
            chg = "계산 불가" if g is None else f"{g * 100:+.0f}%"
            L.append(f"- **{label}**: 최근 12주 평균 {st['last_12w_avg']} vs 이전 12주 {st['prev_12w_avg']} → {chg}")
    arts = data.get("articles", [])
    if arts:
        L += ["", f"최근 30일 관련 기사 {len(arts)}건:"] + [f"- {a['pub_date']} {a['title']} ({a['url']})" for a in arts[:5]]
    L += ["", "Claude API를 설정하면 원인 분석과 시사점이 포함된 리포트가 생성됩니다."]
    return "\n".join(L)


def as_frame(data: dict) -> pd.DataFrame:
    """Long-format frame of all fetched series, each scaled to its own max = 100 for comparison."""
    parts = []
    for key, label in (("gt_daily", "Google 검색"), ("wiki", "위키백과"), ("news_daily", "뉴스 기사 수")):
        s = data.get(key)
        if s is None or len(s) == 0:
            continue
        s = s.sort_index()
        mx = s.max() or 1
        parts.append(pd.DataFrame({"date": s.index, "value": s.values, "scaled": s.values / mx * 100, "source": label}))
    return pd.concat(parts) if parts else pd.DataFrame(columns=["date", "value", "scaled", "source"])
