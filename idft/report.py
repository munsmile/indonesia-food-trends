"""Weekly report (PDF step 6): what · how much · why · so what, with confidence and limits."""
from __future__ import annotations

import json
import math
from datetime import date, timedelta

import pandas as pd

from . import causes
from .analysis import SIGNAL_LABELS, analyze_week, metric_cfgs
from .config import REPORTS_DIR, now_wib, settings


def _pct(x) -> str:
    return "–" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:+.0f}%"


def _rank_change(x) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "new"
    x = int(x)
    return f"▲{x}" if x > 0 else (f"▼{-x}" if x < 0 else "–")


def _sources(keys: list[str]) -> str:
    labels = {m["key"]: m["label"] for m in metric_cfgs()}
    return ", ".join(labels.get(k, k) for k in keys) or "–"


def coverage(conn, start: date, end: date) -> pd.DataFrame:
    return pd.read_sql_query(
        "SELECT source, SUM(status='ok') ok, SUM(status='error') error, SUM(status='not_configured') not_configured, "
        "MAX(CASE WHEN status='ok' THEN finished_at END) last_ok FROM runs WHERE run_date BETWEEN ? AND ? "
        "GROUP BY source ORDER BY source", conn, params=(start.isoformat(), end.isoformat()))


def build(conn, week_end: date, use_llm: bool = True) -> dict:
    cfg = settings()["report"]
    ws = week_end - timedelta(days=6)
    table = analyze_week(conn, week_end)
    if table.empty:
        raise RuntimeError("분석할 데이터가 없습니다. 먼저 `idft collect` / `idft backfill`을 실행하세요.")
    ranked = table[table["index"].notna()]
    up = table[table["signal"].isin(["strong_up", "weak_up"])].sort_values("momentum", ascending=False)
    down = table[table["signal"].isin(["strong_down", "down"])].sort_values("momentum")
    spikes = table[table["signal"] == "spike"].sort_values("peak_ratio", ascending=False)
    movers = pd.concat([up.head(cfg["explain_top"]), spikes.head(3), down.head(5)]).drop_duplicates("keyword")
    if not use_llm:
        from . import llm
        llm._disabled_reason = "disabled by --no-llm"
    expl = causes.explain(conn, movers.to_dict("records"), ws, week_end)
    cands = pd.read_sql_query(
        "SELECT term, hits, sources, sample, first_seen, last_seen FROM candidates WHERE last_seen BETWEEN ? AND ? "
        "AND status='new' ORDER BY hits DESC LIMIT 15", conn, params=(ws.isoformat(), week_end.isoformat()))
    cov = coverage(conn, ws, week_end)
    md = render(table, ranked, up, down, spikes, expl, cands, cov, ws, week_end, cfg["top_n"])
    iso = week_end.isocalendar()
    name = f"{iso.year}-W{iso.week:02d}"
    REPORTS_DIR.mkdir(exist_ok=True)
    (REPORTS_DIR / f"{name}.md").write_text(md, encoding="utf-8")
    export = table.drop(columns=["detail"]).copy()
    export["detail"] = table["detail"].map(lambda d: {k: {kk: (None if isinstance(vv, float) and math.isnan(vv) else vv)
                                                         for kk, vv in v.items()} for k, v in d.items()})
    (REPORTS_DIR / f"{name}.json").write_text(json.dumps({
        "week_start": ws.isoformat(), "week_end": week_end.isoformat(), "generated_at": now_wib().isoformat(),
        "analysis_by": expl["by"], "table": json.loads(export.to_json(orient="records", force_ascii=False)),
        "causes": expl["items"], "overview_ko": expl["overview_ko"], "actions_ko": expl["actions_ko"],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"name": name, "path": str(REPORTS_DIR / f"{name}.md"), "markdown": md}


def render(table, ranked, up, down, spikes, expl, cands, cov, ws, we, top_n) -> str:
    items = expl["items"]
    titles = {}
    for ev in expl.get("evidence", {}).values():
        for a in ev["articles"]:
            titles[a["url"]] = f"{a['pub_date']} {a['title']}".replace("[", "(").replace("]", ")")
        for t in ev["trending"]:
            if t["url"]:
                titles[t["url"]] = f"{t['date']} {t['title']}".replace("[", "(").replace("]", ")")
    from . import llm
    if expl["by"] == "claude":
        by = "Claude"
    elif llm.last_error or llm._disabled_reason:
        by = f"규칙 기반 (Claude 호출 실패: {(llm.last_error or llm._disabled_reason).split(' (request_id')[0][:160]})"
    else:
        by = "규칙 기반(LLM 미사용)"
    L = [f"# 인도네시아 음식 트렌드 주간 리포트 ({ws:%Y-%m-%d} ~ {we:%Y-%m-%d})", "",
         f"생성: {now_wib():%Y-%m-%d %H:%M} WIB · 원인 분석: {by}", ""]
    L += ["## 1. 이번 주 요약", ""]
    if expl.get("overview_ko"):
        L += [expl["overview_ko"], ""]
    top3 = ", ".join(f"{r['name']}" for _, r in ranked.head(3).iterrows())
    L += [f"- 관심도 상위: {top3}",
          f"- 상승 신호 {len(up)}개 (강한 상승 {int((up['signal'] == 'strong_up').sum())}개), "
          f"하락 {len(down)}개, 일시적 급등 {len(spikes)}개", ""]
    if expl.get("actions_ko"):
        L += ["**권장 액션**", ""] + [f"{i}. {a}" for i, a in enumerate(expl["actions_ko"], 1)] + [""]

    L += [f"## 2. 관심도 순위 Top {top_n}", "",
          "관심도 지수 100 = 추적 중인 음식의 평균. 소스별 점유율을 가중 평균한 값입니다.", "",
          "| 순위 | 음식 | 지수 | 순위 변화 | 8주 대비 | 신호 | 확인 소스 수 |", "|---|---|---|---|---|---|---|"]
    for _, r in ranked.head(top_n).iterrows():
        L.append(f"| {int(r['rank'])} | {r['name']} | {r['index']:.0f} | {_rank_change(r['rank_change'])} | "
                 f"{_pct(r['momentum'])} | {SIGNAL_LABELS[r['signal']]} | {r['n_sources']} |")
    L.append("")

    def block(title, df, empty_msg):
        L.extend([f"## {title}", ""])
        if df.empty:
            L.extend([empty_msg, ""])
            return
        for _, r in df.iterrows():
            it = items.get(r["keyword"])
            flags = []
            if r["sustained"]:
                flags.append("2주 연속")
            if r["emerging"]:
                flags.append("작은 규모·빠른 성장(약한 신호)")
            if r["events"]:
                flags.append("시즌: " + ", ".join(r["events"]))
            if not (isinstance(r["yoy"], float) and math.isnan(r["yoy"])):
                flags.append(f"전년 동기 {_pct(r['yoy'])}")
            L.append(f"### {r['name']} — {SIGNAL_LABELS[r['signal']]} ({_pct(r['momentum'])})")
            L.append(f"- 상승 확인 소스: {_sources(r['sources_up'])} · 하락 확인 소스: {_sources(r['sources_down'])}")
            if r["peak_day"]:
                pr = r["peak_ratio"]
                L.append(f"- 최고점: {r['peak_day']} (평소의 {pr:.1f}배)" if not math.isnan(pr) else f"- 최고점: {r['peak_day']}")
            if flags:
                L.append(f"- 참고: {' · '.join(flags)}")
            if it:
                L.append(f"- **원인 ({causes.CAUSE_LABELS[it['cause_type']]}, 신뢰도 {causes.CONF_LABELS[it['confidence']]})**: {it['summary_ko']}")
                for u in it["evidence_urls"][:3]:
                    L.append(f"  - 근거: [{titles.get(u, '링크')}]({u})")
            L.append("")

    block("3. 상승 트렌드", up.head(10), "이번 주 의미 있는 상승 신호가 없습니다.")
    block("4. 일시적 급등 (주간 수준은 그대로)", spikes.head(5), "없음")
    block("5. 하락", down.head(5), "없음")

    L += ["## 6. 신규 음식 후보 (추적 목록 밖)", ""]
    if cands.empty:
        L += ["이번 주 새로 발견된 후보가 없습니다.", ""]
    else:
        L += ["| 후보 | 등장 횟수 | 발견 위치 | 예시 |", "|---|---|---|---|"]
        for _, c in cands.iterrows():
            L.append(f"| {c['term']} | {c['hits']} | {', '.join(json.loads(c['sources']))} | {c['sample'][:60]} |")
        L += ["", "대시보드의 '신규 후보' 탭에서 추적 목록에 추가할 수 있습니다.", ""]

    L += ["## 7. 데이터 수집 현황", "", "| 소스 | 성공 | 실패 | 미설정 | 마지막 성공 |", "|---|---|---|---|---|"]
    for _, c in cov.iterrows():
        L.append(f"| {c['source']} | {c['ok']} | {c['error']} | {c['not_configured']} | {c['last_ok'] or '–'} |")
    L += ["", "## 8. 한계와 해석 시 주의", "",
          "- 신호는 '관심(검색·기사·영상)'의 변화이며 판매량이 아닙니다.",
          "- 한 소스에서만 보인 변화는 '약한 신호'로 분류합니다. 두 개 이상 소스에서 확인돼야 '강한 상승'입니다.",
          "- 하루 평균이 기준(min_daily)에 못 미치는 지표는 변화율을 계산하지 않습니다(노이즈 제거).",
          "- Google Trends는 비공식 수집(pytrends)이라 수집 실패가 생길 수 있고, 값은 기준 키워드 대비 상대값입니다.",
          "- TikTok·Instagram은 공개 API 제약으로 수동 입력 또는 공식 Graph API(설정 시)에 의존합니다.",
          "- 원인 분석은 수집된 근거에 기반한 추정입니다. 신뢰도 '낮음'은 참고용으로만 보세요.", ""]
    return "\n".join(L)
