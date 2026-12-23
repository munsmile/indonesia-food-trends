"""Streamlit dashboard: python -m idft dashboard"""
from __future__ import annotations

import math
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from idft import db, explorer, llm, pipeline, report  # noqa: E402
from idft.analysis import SIGNAL_LABELS, analyze_week, metric_cfgs, series_for  # noqa: E402
from idft.config import (REPORTS_DIR, add_custom_keyword, last_completed_week_end, load_keywords,  # noqa: E402
                         today_wib)
from idft.food_filter import match_keyword, reset_cache  # noqa: E402

st.set_page_config(page_title="인도네시아 음식 트렌드", page_icon="🍜", layout="wide")


def conn():
    return db.connect()


def pct(x):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(x * 100, 1)


@st.cache_data(ttl=600, show_spinner="주간 분석 계산 중…")
def weekly_table(week_end_iso: str) -> pd.DataFrame:
    from datetime import date
    c = conn()
    try:
        return analyze_week(c, date.fromisoformat(week_end_iso))
    finally:
        c.close()


@st.cache_data(ttl=3600, show_spinner="실시간 데이터 수집 중… (Google Trends는 30초~1분 걸릴 수 있습니다)")
def live_fetch(term: str) -> dict:
    return explorer.fetch(term)


st.title("🍜 인도네시아 음식 트렌드")
tab_over, tab_kw, tab_rep, tab_trend, tab_status = st.tabs(
    ["📊 개요", "🔎 키워드 분석", "📝 주간 리포트", "🔥 급상승·신규 후보", "⚙️ 수집 현황"])

# ── 개요 ────────────────────────────────────────────────────────────────────────────────
with tab_over:
    choice = st.radio("기간", ["지난주(완료)", "최근 7일(어제까지)"], horizontal=True)
    we = last_completed_week_end() if choice.startswith("지난주") else today_wib() - timedelta(days=1)
    st.caption(f"{we - timedelta(days=6)} ~ {we} · 비교 기준: 직전 8주 평균 · 지수 100 = 추적 음식 평균")
    table = weekly_table(we.isoformat())
    if table.empty:
        st.info("아직 데이터가 없습니다. 터미널에서 `python -m idft backfill`을 먼저 실행하세요.")
    else:
        ranked = table[table["index"].notna()]
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("추적 음식", len(table))
        c2.metric("강한 상승", int((table["signal"] == "strong_up").sum()))
        c3.metric("약한 신호", int((table["signal"] == "weak_up").sum()))
        c4.metric("하락", int(table["signal"].isin(["down", "strong_down"]).sum()))
        view = pd.DataFrame({
            "순위": ranked["rank"].astype(int), "음식": ranked["name"], "지수": ranked["index"].round(0),
            "순위변화": ranked["rank_change"], "8주 대비 %": ranked["momentum"].map(pct),
            "신호": ranked["signal"].map(SIGNAL_LABELS), "확인 소스": ranked["n_sources"],
            "2주 연속": ranked["sustained"], "시즌": ranked["events"].map(lambda e: ", ".join(e)),
        })
        left, right = st.columns([3, 2])
        left.dataframe(view, hide_index=True, width="stretch", height=520)
        top = ranked.head(20).iloc[::-1]
        fig = px.bar(top, x="index", y="name", orientation="h", color=top["signal"].map(SIGNAL_LABELS),
                     labels={"index": "관심도 지수", "name": "", "color": "신호"}, height=520)
        right.plotly_chart(fig, width="stretch")

        movers = table[table["signal"].isin(["strong_up", "weak_up", "spike", "down", "strong_down"])]
        if not movers.empty:
            st.subheader("움직임이 있는 음식")
            st.dataframe(pd.DataFrame({
                "음식": movers["name"], "신호": movers["signal"].map(SIGNAL_LABELS),
                "8주 대비 %": movers["momentum"].map(pct), "최고점": movers["peak_day"],
                "평소 대비 배수": movers["peak_ratio"].round(1),
                "상승 확인": movers["sources_up"].map(lambda s: ", ".join(s)),
            }), hide_index=True, width="stretch")

        st.subheader("음식별 추이")
        names = dict(zip(table["name"], table["keyword"]))
        pick = st.selectbox("음식 선택", list(names))
        c = conn()
        s = series_for(c, names[pick], days=120)
        c.close()
        if s.empty:
            st.write("저장된 시계열이 없습니다.")
        else:
            fig = px.line(s, x="date", y="value", facet_row="label", height=170 * s["label"].nunique() + 60)
            fig.update_yaxes(matches=None, title=None)
            fig.for_each_annotation(lambda a: a.update(text=a.text.split("=")[-1]))
            st.plotly_chart(fig, width="stretch")

# ── 키워드 분석 ────────────────────────────────────────────────────────────────────────────
with tab_kw:
    st.write("궁금한 음식·키워드를 입력하면 실시간으로 데이터를 모아 추이와 원인을 분석합니다. "
             "인도네시아어 표기로 입력하세요 (예: `mie pedas`, `es kopi susu`, `cromboloni`).")
    term = st.text_input("키워드", placeholder="예: seblak")
    if term:
        kid = match_keyword(term)
        if kid:
            st.success(f"추적 중인 키워드입니다 ({kid}). 저장된 데이터도 함께 보여줍니다.")
            c = conn()
            s = series_for(c, kid, days=180)
            c.close()
            if not s.empty:
                fig = px.line(s, x="date", y="value", facet_row="label", height=160 * s["label"].nunique() + 60,
                              title="저장된 일별 데이터")
                fig.update_yaxes(matches=None, title=None)
                fig.for_each_annotation(lambda a: a.update(text=a.text.split("=")[-1]))
                st.plotly_chart(fig, width="stretch")
        if st.button("실시간 분석 실행", type="primary"):
            st.session_state["live_term"] = term
        if st.session_state.get("live_term") == term:
            data = live_fetch(term)
            stats = explorer.summarize(data)
            if data["errors"]:
                st.warning("일부 소스 수집 실패: " + "; ".join(f"{k}: {v[:120]}" for k, v in data["errors"].items()))
            frame = explorer.as_frame(data)
            if not frame.empty:
                st.plotly_chart(px.line(frame, x="date", y="scaled", color="source",
                                        labels={"scaled": "각 소스 최대값=100", "date": ""},
                                        title="소스별 추이 비교 (각 소스 최대값을 100으로 환산)"), width="stretch")
            if data.get("gt_weekly") is not None and len(data["gt_weekly"]):
                g = data["gt_weekly"]
                st.plotly_chart(px.area(x=g.index, y=g.values, labels={"x": "", "y": "기간 평균=100"},
                                        title="Google 검색 관심도 12개월 (주간)"), width="stretch")
            if stats:
                st.subheader("최근 7일 vs 이전 기간")
                st.dataframe(pd.DataFrame([{"소스": k, "최근 7일 평균": v.get("cur"), "이전 평균": v.get("base"),
                                            "변화 %": pct(v.get("growth")), "최고점": v.get("peak_day")}
                                           for k, v in stats.items()]), hide_index=True)
            col1, col2 = st.columns(2)
            with col1:
                st.subheader("급상승 관련 검색어")
                st.dataframe(pd.DataFrame(data.get("related_rising", [])), hide_index=True)
                st.subheader("관심 많은 지역")
                st.dataframe(pd.DataFrame(list(data.get("regions", {}).items()), columns=["지역", "관심도"]),
                             hide_index=True)
            with col2:
                st.subheader(f"최근 30일 기사 ({len(data.get('articles', []))}건)")
                for a in data.get("articles", [])[:15]:
                    st.markdown(f"- {a['pub_date']} [{a['title']}]({a['url']}) · {a.get('publisher') or ''}")
                if data.get("youtube"):
                    st.subheader("YouTube 최근 7일 인기 영상")
                    for v in data["youtube"][:8]:
                        st.markdown(f"- [{v['title']}](https://www.youtube.com/watch?v={v['id']}) · "
                                    f"{v.get('views', 0):,}회 · {v['channel']}")
            st.divider()
            if st.button("AI 분석 리포트 생성"):
                with st.spinner("Claude가 분석 중…"):
                    try:
                        st.session_state["kw_report"] = explorer.llm_report(data, stats)
                    except llm.LLMUnavailable as e:
                        st.info(f"Claude를 사용할 수 없어 규칙 기반 요약을 보여줍니다. ({e})")
                        st.session_state["kw_report"] = explorer.rule_report(data, stats)
            if st.session_state.get("kw_report"):
                st.markdown(st.session_state["kw_report"])
                st.download_button("리포트 다운로드 (.md)", st.session_state["kw_report"], file_name=f"{term}.md")
            if not kid and st.button("이 키워드를 매일 추적 목록에 추가"):
                kw = add_custom_keyword(term.title(), terms=[term.lower()], wiki=data.get("wiki_title"))
                reset_cache()
                st.success(f"추가됨: {kw['id']} — 다음 수집부터 반영됩니다.")

# ── 주간 리포트 ────────────────────────────────────────────────────────────────────────────
with tab_rep:
    files = sorted(REPORTS_DIR.glob("*.md"), reverse=True)
    col1, col2 = st.columns([3, 1])
    with col2:
        we_in = st.date_input("리포트 주 마지막 날(일요일)", value=last_completed_week_end())
        if st.button("리포트 생성"):
            with st.spinner("리포트 생성 중…"):
                c = conn()
                try:
                    pipeline.process(c)
                    out = report.build(c, we_in)
                    st.success(f"생성됨: {out['name']}")
                    files = sorted(REPORTS_DIR.glob("*.md"), reverse=True)
                except Exception as e:
                    st.error(str(e))
                finally:
                    c.close()
    with col1:
        if not files:
            st.info("아직 리포트가 없습니다.")
        else:
            sel = st.selectbox("리포트", files, format_func=lambda p: p.stem)
            md = Path(sel).read_text(encoding="utf-8")
            st.download_button("다운로드 (.md)", md, file_name=Path(sel).name)
            st.markdown(md)

# ── 급상승·신규 후보 ────────────────────────────────────────────────────────────────────────
with tab_trend:
    days = st.slider("최근 며칠", 1, 14, 3)
    c = conn()
    since = (today_wib() - timedelta(days=days)).isoformat()
    tr = pd.read_sql_query(
        "SELECT date, source, best_rank, hits, title, traffic, matched, food_term, classified_by, url "
        "FROM trending_items WHERE is_food=1 AND date>=? AND source!='youtube_search' ORDER BY date DESC, source, best_rank",
        c, params=(since,))
    st.subheader(f"음식 관련 급상승 항목 ({len(tr)}건)")
    st.caption("google_trending=Google 인기 검색어 · google_rising=Google 급상승 관련 검색어 · "
               "youtube_popular=YouTube 인기 동영상 · news_discovery='viral' 음식 기사")
    st.dataframe(tr, hide_index=True, width="stretch",
                 column_config={"url": st.column_config.LinkColumn("링크")})
    st.subheader("신규 음식 후보 (추적 목록 밖)")
    cands = pd.read_sql_query("SELECT term, hits, sources, sample, first_seen, last_seen FROM candidates "
                              "WHERE status='new' ORDER BY hits DESC, last_seen DESC LIMIT 100", c)
    st.dataframe(cands, hide_index=True, width="stretch")
    if not cands.empty:
        cc1, cc2, cc3 = st.columns([2, 1, 1])
        pick = cc1.selectbox("후보 선택", cands["term"])
        if cc2.button("추적 목록에 추가"):
            add_custom_keyword(pick.title(), terms=[pick])
            c.execute("UPDATE candidates SET status='tracked' WHERE term=?", (pick,))
            c.commit()
            reset_cache()
            st.success(f"{pick} 추가됨")
        if cc3.button("무시"):
            c.execute("UPDATE candidates SET status='ignored' WHERE term=?", (pick,))
            c.commit()
            st.rerun()
    c.close()

# ── 수집 현황 ────────────────────────────────────────────────────────────────────────────
with tab_status:
    c = conn()
    last = pd.read_sql_query(
        "SELECT source, MAX(CASE WHEN status='ok' THEN finished_at END) AS 마지막_성공, "
        "SUM(status='ok') AS 성공, SUM(status='error') AS 실패, SUM(status='not_configured') AS 미설정 "
        "FROM runs WHERE run_date >= ? GROUP BY source", c, params=((today_wib() - timedelta(days=7)).isoformat(),))
    st.subheader("최근 7일 소스별 수집")
    st.dataframe(last, hide_index=True, width="stretch")
    runs = pd.read_sql_query("SELECT id, source, status, n_items, started_at, finished_at, message FROM runs "
                             "ORDER BY id DESC LIMIT 100", c)
    st.subheader("최근 실행 로그")
    st.dataframe(runs, hide_index=True, width="stretch")
    cov = pd.read_sql_query("SELECT source || ':' || metric AS 지표, COUNT(DISTINCT keyword) AS 키워드수, "
                            "MIN(date) AS 시작, MAX(date) AS 마지막 FROM daily_metrics GROUP BY 1 ORDER BY 1", c)
    st.subheader("저장된 데이터 범위")
    st.dataframe(cov, hide_index=True, width="stretch")
    c.close()
    if st.button("지금 수집 실행"):
        with st.spinner("수집 중… (수 분 걸릴 수 있습니다)"):
            res = pipeline.collect_all()
        st.dataframe(pd.DataFrame(res), hide_index=True)
        st.cache_data.clear()
    st.caption(f"Claude 원인 분석: {'사용' if llm.enabled() else '미사용'} · 추적 키워드 {len(load_keywords())}개 · "
               f"지표: {', '.join(m['label'] for m in metric_cfgs())}")
