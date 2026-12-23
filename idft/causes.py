"""Why did a food rise or fall? (PDF step 5: interpretation + validation)

Evidence gathered per keyword around the change: news headlines, trending lists it appeared in, top YouTube
videos and the season/event calendar. Claude reads only that evidence and returns a cause + confidence;
without Claude a rule-based summary is produced (season match or "related headlines").
"""
from __future__ import annotations

import json
import logging
import math
from datetime import date, timedelta

from . import llm
from .analysis import SIGNAL_LABELS, metric_cfgs

log = logging.getLogger(__name__)

CAUSE_TYPES = ["event_news", "seasonal_holiday", "viral_social", "celebrity_influencer", "promotion_brand",
               "price_supply", "data_artifact", "unknown"]
CAUSE_LABELS = {"event_news": "이슈·사건 보도", "seasonal_holiday": "시즌·명절", "viral_social": "SNS 바이럴",
                "celebrity_influencer": "유명인·인플루언서", "promotion_brand": "브랜드·프로모션",
                "price_supply": "가격·공급", "data_artifact": "데이터 이상(측정 문제)", "unknown": "원인 불명"}
CONF_LABELS = {"high": "높음", "medium": "보통", "low": "낮음"}


def gather_evidence(conn, keyword: str, start: date, end: date, limit: int = 15) -> dict:
    s, e = (start - timedelta(days=3)).isoformat(), end.isoformat()
    arts = [dict(r) for r in conn.execute(
        "SELECT pub_date, title, publisher, url FROM articles WHERE keyword=? AND pub_date BETWEEN ? AND ? "
        "ORDER BY pub_date DESC LIMIT ?", (keyword, s, e, limit))]
    trend = [dict(r) for r in conn.execute(
        "SELECT date, source, title, traffic, url FROM trending_items WHERE matched=? AND date BETWEEN ? AND ? "
        "ORDER BY date DESC, best_rank LIMIT ?", (keyword, s, e, limit))]
    return {"articles": arts, "trending": trend}


def _fmt_detail(detail: dict) -> dict:
    labels = {m["key"]: m["label"] for m in metric_cfgs()}
    out = {}
    for k, d in detail.items():
        if not d.get("pass"):
            continue
        out[labels.get(k, k)] = {
            "this_week_daily_avg": round(d["cur"], 2),
            "baseline_daily_avg": None if math.isnan(d["base"]) else round(d["base"], 2),
            "growth_pct": None if math.isnan(d["growth"]) else round(d["growth"] * 100, 1),
            "peak_day": d["peak_day"],
            "peak_vs_baseline": None if math.isnan(d["peak_ratio"]) else round(d["peak_ratio"], 2),
        }
    return out


_SYSTEM = (
    "You are a food-trend analyst for the Indonesian market writing for Korean readers. You receive, per food, "
    "measured changes by data source and the evidence collected around the change (Indonesian news headlines, "
    "trending lists, season calendar). Explain the most likely cause using ONLY that evidence. Rules: cite only "
    "URLs that appear in the evidence; if the evidence does not explain the change, use cause_type 'unknown' "
    "and say so; a change seen in only one source, or a sharp drop in a single source with no news, may be "
    "'data_artifact'; distinguish a one-off spike from a sustained trend; confidence 'high' only when the "
    "timing of the evidence matches the peak day and more than one source moved. Write summary_ko in Korean, "
    "2-3 sentences. For the week overview write overview_ko (4-6 sentences, Korean) and 3-5 concrete "
    "actions_ko for a food business considering Indonesia, each tied to a finding."
)

_SCHEMA = llm.obj({
    "items": {"type": "array", "items": llm.obj({
        "keyword": {"type": "string"},
        "cause_type": {"type": "string", "enum": CAUSE_TYPES},
        "summary_ko": {"type": "string"},
        "evidence_urls": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    })},
    "overview_ko": {"type": "string"},
    "actions_ko": {"type": "array", "items": {"type": "string"}},
})


def explain(conn, movers, week_start: date, week_end: date) -> dict:
    """movers: rows (dict-like) from analysis.analyze_week. Returns {"items": {kid: {...}}, "overview_ko", "actions_ko", "by"}."""
    packets, evidence = [], {}
    for r in movers:
        ev = gather_evidence(conn, r["keyword"], week_start, week_end)
        evidence[r["keyword"]] = ev
        packets.append({
            "keyword": r["keyword"], "name": r["name"], "signal": SIGNAL_LABELS[r["signal"]],
            "interest_index": None if math.isnan(r["index"]) else round(r["index"], 1),
            "rank": int(r["rank"]), "previous_rank": None if math.isnan(r["prev_rank"]) else int(r["prev_rank"]),
            "sustained_2_weeks": bool(r["sustained"]), "season_events_in_window": r["events"],
            "metrics": _fmt_detail(r["detail"]), "evidence": ev,
        })
    if packets and llm.enabled():
        try:
            out = llm.ask_json(_SYSTEM, f"Week {week_start}..{week_end}\n\n" +
                               json.dumps(packets, ensure_ascii=False, indent=1), _SCHEMA, effort="medium")
            items = {it["keyword"]: it for it in out.get("items", [])}
            allowed = {kid: {a["url"] for a in ev["articles"]} | {t["url"] for t in ev["trending"] if t["url"]}
                       for kid, ev in evidence.items()}
            for kid, it in items.items():  # never show a URL that was not in the evidence
                it["evidence_urls"] = [u for u in it["evidence_urls"] if u in allowed.get(kid, set())]
            return {"items": items, "overview_ko": out.get("overview_ko", ""),
                    "actions_ko": out.get("actions_ko", []), "by": "claude", "evidence": evidence}
        except (llm.LLMUnavailable, json.JSONDecodeError) as e:
            log.warning("LLM cause analysis unavailable: %s", e)
    return {"items": {p["keyword"]: _rule_based(p) for p in packets}, "overview_ko": "", "actions_ko": [],
            "by": "rules", "evidence": evidence}


def _rule_based(p: dict) -> dict:
    arts = p["evidence"]["articles"]
    if p["season_events_in_window"]:
        return {"keyword": p["keyword"], "cause_type": "seasonal_holiday", "confidence": "medium",
                "summary_ko": f"{', '.join(p['season_events_in_window'])} 시즌 영향 가능성이 있습니다.",
                "evidence_urls": [a["url"] for a in arts[:3]]}
    if arts:
        heads = " / ".join(a["title"] for a in arts[:3])
        return {"keyword": p["keyword"], "cause_type": "unknown", "confidence": "low",
                "summary_ko": f"같은 기간 관련 기사 {len(arts)}건: {heads} (자동 원인 판정은 LLM 설정 시 제공)",
                "evidence_urls": [a["url"] for a in arts[:3]]}
    return {"keyword": p["keyword"], "cause_type": "unknown", "confidence": "low",
            "summary_ko": "같은 기간 관련 기사·급상승 기록을 찾지 못했습니다.", "evidence_urls": []}
