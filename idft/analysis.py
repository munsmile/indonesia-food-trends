"""Weekly trend analysis (PDF step 4: time-series analysis + signal classification).

For every keyword and every metric (source) we compare
    this week's daily average  vs  the previous N weeks (baseline, default 8 weeks)
and keep a metric only when it has enough volume (min_daily) to be meaningful.

Signals
    strong_up / strong_down : rise/fall confirmed by >= 2 independent sources   (강한 신호)
    weak_up                 : rise seen in exactly 1 source                      (약한 신호)
    down                    : fall seen in exactly 1 source
    spike                   : at least one day >= spike_ratio x baseline, but weekly level not up (일시적 급등)
    flat                    : no significant change
    insufficient            : no source with enough volume (노이즈/데이터 부족)
Interest index: each source's share of attention across tracked foods, x number of foods x 100
    (100 = average tracked food), weighted across sources.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

from .config import events_in_window, load_keywords, settings

SIGNAL_LABELS = {
    "strong_up": "강한 상승", "weak_up": "약한 신호(상승)", "spike": "일시적 급등", "flat": "보합",
    "down": "하락", "strong_down": "강한 하락", "insufficient": "데이터 부족",
}


def metric_cfgs() -> list[dict]:
    return settings()["analysis"]["metrics"]


def load_daily(conn, start: date, end: date, keywords: list[str] | None = None) -> pd.DataFrame:
    q = ("SELECT date, source || ':' || metric AS key, keyword, value FROM daily_metrics "
         "WHERE date BETWEEN ? AND ?")
    params: list = [start.isoformat(), end.isoformat()]
    if keywords:
        q += f" AND keyword IN ({','.join('?' * len(keywords))})"
        params += keywords
    df = pd.read_sql_query(q, conn, params=params)
    df["date"] = pd.to_datetime(df["date"])
    return df


def metric_frames(df: pd.DataFrame, start: date, end: date, keyword_ids: list[str]) -> dict[str, pd.DataFrame]:
    """key -> DataFrame(index=every date in range, columns=keywords)."""
    idx = pd.date_range(start, end, freq="D")
    frames = {}
    for m in metric_cfgs():
        sub = df[df["key"] == m["key"]]
        if sub.empty:
            continue
        pv = sub.pivot_table(index="date", columns="keyword", values="value", aggfunc="max").reindex(idx)
        if m.get("zero_fill"):
            # inside the period the source was collected, "no record" means zero (e.g. no articles that day)
            lo, hi = sub["date"].min(), sub["date"].max()
            pv = pv.reindex(columns=sorted(set(pv.columns) | set(keyword_ids)))
            inside = (pv.index >= lo) & (pv.index <= hi)
            pv.loc[inside] = pv.loc[inside].fillna(0)
        frames[m["key"]] = pv
    return frames


def window_stats(s: pd.Series, week_end: date, baseline_weeks: int, min_cov: int) -> dict | None:
    """Compare the 7 days ending week_end against the preceding baseline weeks."""
    we = pd.Timestamp(week_end)
    cur = s[we - pd.Timedelta(days=6): we]
    if cur.count() < min_cov:
        return None
    base = s[we - pd.Timedelta(days=6 + 7 * baseline_weeks): we - pd.Timedelta(days=7)]
    c = float(cur.mean())
    b = float(base.mean()) if base.count() >= 7 else math.nan
    # z-score on weekly means (daily values are autocorrelated, so weekly spread is the honest yardstick)
    weekly = base.resample("7D", origin=base.index.min() if len(base) else "start_day").mean().dropna()
    sd = float(weekly.std()) if len(weekly) >= 3 else math.nan
    growth = (c / b - 1) if b and b > 0 else math.nan
    z = (c - b) / sd if sd and sd > 0 and not math.isnan(b) else math.nan
    peak_day = cur.idxmax() if cur.count() else None
    peak_ratio = float(cur.max() / b) if b and b > 0 else math.nan
    # growth without the single highest day: separates a one-day spike from a real weekly shift
    rest = cur.drop(peak_day) if peak_day is not None else cur
    growth_ex_peak = (float(rest.mean()) / b - 1) if b and b > 0 and rest.count() else math.nan
    return {"cur": c, "base": b, "growth": growth, "growth_ex_peak": growth_ex_peak, "z": z,
            "coverage": int(cur.count()),
            "peak_day": peak_day.date().isoformat() if peak_day is not None else None, "peak_ratio": peak_ratio}


def _classify(detail: dict, cfg: dict) -> tuple[str, list, list]:
    rise, fall = cfg["rise_threshold"], cfg["fall_threshold"]
    zt, spike_ratio = cfg["z_threshold"], cfg["spike_ratio"]
    passing = {k: d for k, d in detail.items() if d["pass"]}
    up = [k for k, d in passing.items() if d["growth"] >= rise and (math.isnan(d["z"]) or d["z"] >= zt)
          and not (d["growth_ex_peak"] < rise)]  # still up without the peak day (NaN passes)
    down = [k for k, d in passing.items() if d["growth"] <= fall and (math.isnan(d["z"]) or d["z"] <= -zt)]
    spikes = [k for k, d in passing.items() if not math.isnan(d["peak_ratio"]) and d["peak_ratio"] >= spike_ratio]
    if not passing:
        sig = "insufficient"
    elif len(up) >= 2:
        sig = "strong_up"
    elif len(down) >= 2:
        sig = "strong_down"
    elif len(up) == 1:
        sig = "weak_up"
    elif len(down) == 1:
        sig = "down"
    elif spikes:
        sig = "spike"
    else:
        sig = "flat"
    return sig, up, down


def score_week(frames: dict[str, pd.DataFrame], week_end: date, keyword_ids: list[str]) -> pd.DataFrame:
    acfg = settings()["analysis"]
    W, min_cov = acfg["baseline_weeks"], acfg["min_coverage_days"]
    cfgs = {m["key"]: m for m in metric_cfgs()}
    per_kw: dict[str, dict] = {k: {} for k in keyword_ids}
    contrib: dict[str, dict] = {k: {} for k in keyword_ids}
    for key, pv in frames.items():
        m = cfgs[key]
        stats = {}
        for kid in keyword_ids:
            if kid not in pv.columns:
                continue
            st = window_stats(pv[kid], week_end, W, min_cov)
            if st is None:
                continue
            # enough volume for the change rate to mean something
            st["pass"] = bool(st["cur"] >= m["min_daily"]
                              or (not math.isnan(st["base"]) and st["base"] >= m["min_daily"]))
            # appeared from zero: growth is undefined, flag it instead
            st["new"] = bool(st["cur"] > 0 and st["base"] == 0)
            stats[kid] = st
        total = sum(s["cur"] for s in stats.values())
        if total <= 0:
            continue
        n = len(stats)
        for kid, st in stats.items():
            per_kw[kid][key] = st
            contrib[kid][key] = st["cur"] / total * n * 100
    rows = []
    for kid in keyword_ids:
        det = per_kw[kid]
        wsum = sum(cfgs[k]["weight"] for k in contrib[kid])
        index = sum(cfgs[k]["weight"] * v for k, v in contrib[kid].items()) / wsum if wsum else math.nan
        clean ={k: d for k, d in det.items() if not math.isnan(d["growth"])}
        sig, up, down = _classify(clean, acfg)
        gw = [(cfgs[k]["weight"], max(min(d["growth"], 3.0), -1.0)) for k, d in clean.items() if d["pass"]]
        momentum = sum(w * g for w, g in gw) / sum(w for w, _ in gw) if gw else math.nan
        peak_key = max(clean, key=lambda k: clean[k]["peak_ratio"] if clean[k]["pass"] and not math.isnan(clean[k]["peak_ratio"]) else -1, default=None)
        rows.append({
            "keyword": kid, "index": index, "momentum": momentum, "signal": sig,
            "sources_up": up, "sources_down": down, "n_sources": sum(1 for d in det.values() if d["pass"]),
            "peak_metric": peak_key, "peak_day": det[peak_key]["peak_day"] if peak_key else None,
            "peak_ratio": det[peak_key]["peak_ratio"] if peak_key else math.nan, "detail": det,
        })
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["rank"] = df["index"].rank(ascending=False, method="min")
    return df


def analyze_week(conn, week_end: date, keywords: list[dict] | None = None) -> pd.DataFrame:
    """Full weekly table with ranking, change vs last week, signals, sustained rise, season and YoY context."""
    keywords = keywords or load_keywords()
    ids = [k["id"] for k in keywords]
    W = settings()["analysis"]["baseline_weeks"]
    start = week_end - timedelta(days=6 + 7 * (W + 1))
    frames = metric_frames(load_daily(conn, start, week_end, ids), start, week_end, ids)
    cur = score_week(frames, week_end, ids)
    if cur.empty:
        return cur
    prev = score_week(frames, week_end - timedelta(days=7), ids)
    prev = prev.set_index("keyword") if not prev.empty else pd.DataFrame()
    meta = {k["id"]: k for k in keywords}
    cur["name"] = cur["keyword"].map(lambda k: meta[k]["name"])
    cur["category"] = cur["keyword"].map(lambda k: meta[k]["category"])
    cur["prev_rank"] = cur["keyword"].map(lambda k: prev["rank"].get(k) if len(prev) else np.nan)
    cur["prev_signal"] = cur["keyword"].map(lambda k: prev["signal"].get(k) if len(prev) else None)
    cur["rank_change"] = cur["prev_rank"] - cur["rank"]
    cur["sustained"] = cur.apply(lambda r: r["signal"] in ("strong_up", "weak_up")
                                 and r["prev_signal"] in ("strong_up", "weak_up"), axis=1)
    # weak signal in the WISDOM sense: small share but high growth
    cur["emerging"] = (cur["signal"].isin(["strong_up", "weak_up"])) & (cur["index"] < 60)
    ws = week_end - timedelta(days=6)
    cur["events"] = cur["keyword"].map(lambda k: [e["name"] for e in events_in_window(ws, week_end, k)])
    cur["yoy"] = cur["keyword"].map(lambda k: yoy_growth(conn, k, week_end))
    return cur.sort_values(["rank", "keyword"]).reset_index(drop=True)


def yoy_growth(conn, keyword: str, week_end: date) -> float:
    """Same week last year vs this year for the first configured metric that has both."""
    ly_end = week_end - timedelta(days=364)
    for m in metric_cfgs():
        src, met = m["key"].split(":", 1)
        q = ("SELECT AVG(value) v, COUNT(*) n FROM daily_metrics WHERE source=? AND metric=? AND keyword=? "
             "AND date BETWEEN ? AND ?")
        a = conn.execute(q, (src, met, keyword, (week_end - timedelta(days=6)).isoformat(), week_end.isoformat())).fetchone()
        b = conn.execute(q, (src, met, keyword, (ly_end - timedelta(days=6)).isoformat(), ly_end.isoformat())).fetchone()
        if a["n"] >= 4 and b["n"] >= 4 and b["v"]:
            return a["v"] / b["v"] - 1
    return math.nan


def series_for(conn, keyword: str, days: int = 120) -> pd.DataFrame:
    """Daily series of every configured metric for one keyword (for the dashboard)."""
    end = date.today()
    df = load_daily(conn, end - timedelta(days=days), end, [keyword])
    labels = {m["key"]: m["label"] for m in metric_cfgs()}
    df = df[df["key"].isin(labels) | df["key"].eq("trending:appearances")]
    df["label"] = df["key"].map(lambda k: labels.get(k, "급상승 목록 등장"))
    return df
