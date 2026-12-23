"""Command line: python -m idft <command>"""
from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
from datetime import date

from . import db, pipeline
from .config import ROOT, add_custom_keyword, last_completed_week_end, load_keywords


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="idft", description="인도네시아 음식 트렌드 수집·분석")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="모든 소스 수집 (스케줄러가 하루 2~5회 실행)")
    c.add_argument("--source", action="append", help="특정 소스만 (여러 번 지정 가능)")
    c.add_argument("--force", action="store_true", help="하루 1회 소스도 다시 수집")
    sub.add_parser("backfill", help="처음 설치 시 과거 데이터 채우기 (위키 400일, 뉴스 8주, Google 90일)")
    r = sub.add_parser("report", help="주간 리포트 생성")
    r.add_argument("--week-end", help="주 마지막 날(일요일) YYYY-MM-DD. 기본: 지난 일요일")
    r.add_argument("--no-llm", action="store_true")
    i = sub.add_parser("import-csv", help="TikTok·배달앱 등 수동 데이터 CSV 가져오기")
    i.add_argument("path")
    k = sub.add_parser("keywords", help="키워드 목록 / 추가")
    k.add_argument("--add", help="추가할 음식 이름")
    k.add_argument("--terms", help="검색어(쉼표 구분)")
    k.add_argument("--wiki")
    sub.add_parser("candidates", help="신규 음식 후보 보기")
    sub.add_parser("status", help="최근 수집 현황")
    sub.add_parser("dashboard", help="대시보드 실행")
    sub.add_parser("check-llm", help="Claude API 키 확인")
    sub.add_parser("export-site", help="GitHub Pages용 정적 사이트(site/) 생성")
    e = sub.add_parser("explore", help="임의 키워드 즉석 분석 후 저장 (사이트에 게시)")
    e.add_argument("term")
    e.add_argument("--no-llm", action="store_true")
    q = sub.add_parser("request", help="GitHub Issue 제목 처리: '분석: 키워드' 또는 '추적: 키워드'")
    q.add_argument("title")
    q.add_argument("--comment-file", help="결과 코멘트(Markdown)를 쓸 파일")
    q.add_argument("--site-url", default="")
    s = sub.add_parser("schedule", help="macOS 자동 실행 설치/제거")
    s.add_argument("action", choices=["install", "uninstall", "status"])
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if a.cmd == "collect":
        res = pipeline.collect_all(only=a.source, force=a.force)
        for r_ in res:
            print(json.dumps(r_, ensure_ascii=False))
        return 1 if all(r_["status"] == "error" for r_ in res[:-1]) else 0

    if a.cmd == "backfill":
        from .collectors import news, wikipedia
        kws = load_keywords()
        with db.session() as conn:
            print("wikipedia:", wikipedia.collect(conn, kws, days=400))
            conn.commit()
            print("news (56d, Google News returns at most ~100 items per keyword):", news.collect(conn, kws, window="56d"))
            conn.commit()
        from .collectors import COLLECTORS
        from .config import settings
        rest = [s for s in COLLECTORS if s != "wikipedia" and settings()["sources"].get(s, {}).get("enabled")]
        print(json.dumps(pipeline.collect_all(only=rest, force=True), ensure_ascii=False, indent=1))
        return 0

    if a.cmd == "report":
        from . import report
        we = date.fromisoformat(a.week_end) if a.week_end else last_completed_week_end()
        with db.session() as conn:
            pipeline.process(conn)
            out = report.build(conn, we, use_llm=not a.no_llm)
        print(f"saved {out['path']}")
        return 0

    if a.cmd == "import-csv":
        from .collectors.manual import import_csv
        with db.session() as conn:
            print("imported rows:", import_csv(conn, a.path))
        return 0

    if a.cmd == "keywords":
        if a.add:
            terms = [t.strip().lower() for t in a.terms.split(",")] if a.terms else None
            print(add_custom_keyword(a.add, terms=terms, wiki=a.wiki))
        else:
            for kw in load_keywords():
                print(f"{kw['id']:<16} {kw['name']:<16} {kw['category']:<8} {', '.join(kw['terms'])}")
        return 0

    if a.cmd == "candidates":
        with db.session() as conn:
            for row in conn.execute("SELECT * FROM candidates WHERE status='new' ORDER BY hits DESC LIMIT 50"):
                print(dict(row))
        return 0

    if a.cmd == "status":
        with db.session() as conn:
            for row in conn.execute("SELECT source, status, n_items, started_at, substr(message,1,120) m FROM runs "
                                    "ORDER BY id DESC LIMIT 30"):
                print(dict(row))
        return 0

    if a.cmd == "dashboard":
        return subprocess.call([sys.executable, "-m", "streamlit", "run", str(ROOT / "dashboard" / "app.py")])

    if a.cmd == "check-llm":
        from . import llm
        try:
            print(llm.check())
            return 0
        except llm.LLMUnavailable as e:
            print(f"Claude API 사용 불가: {e}")
            return 1

    if a.cmd == "export-site":
        from . import export
        print("site:", export.build())
        return 0

    if a.cmd == "explore":
        slug, by = _explore(a.term, use_llm=not a.no_llm)
        print(f"saved explore:{slug} ({by})")
        return 0

    if a.cmd == "request":
        return _request(a.title, a.comment_file, a.site_url.rstrip("/"))

    if a.cmd == "schedule":
        from . import scheduler
        out = getattr(scheduler, a.action)()
        print(out if isinstance(out, str) else "\n".join(out))
        return 0
    return 0


def _explore(term: str, use_llm: bool = True) -> tuple[str, str]:
    from . import explorer, export, llm
    data = explorer.fetch(term)
    stats = explorer.summarize(data)
    by = "rule"
    md = None
    if use_llm and llm.enabled():
        try:
            md, by = explorer.llm_report(data, stats), "claude"
        except llm.LLMUnavailable as e:
            logging.warning("LLM report skipped: %s", e)
    md = md or explorer.rule_report(data, stats)
    with db.session() as conn:
        slug = export.save_exploration(conn, data, stats, md, by)
    return slug, by


def _request(title: str, comment_file: str | None, site_url: str) -> int:
    """Handle '분석: <키워드>' (one-off analysis) or '추적: <키워드>' (add to the tracked list)."""
    import re
    m = re.match(r"\s*(분석|추적|analyze|track)\s*[:：]\s*(.+?)\s*$", title, re.I)
    if not m or len(m.group(2)) > 60:
        msg = "제목 형식을 인식하지 못했습니다. `분석: 키워드` 또는 `추적: 키워드` 형식으로 작성해주세요."
        code = 2
    else:
        action, term = m.group(1).lower(), m.group(2)
        if action in ("분석", "analyze"):
            slug, by = _explore(term)
            msg = (f"**{term}** 분석을 완료했습니다 ({'Claude' if by == 'claude' else '규칙 기반'} 리포트).\n\n"
                   f"{site_url}/#explore/{slug}")
        else:
            kw = add_custom_keyword(term)
            res = pipeline.collect_all(only=["google_trends", "wikipedia", "news"], force=True)
            st = ", ".join(f"{r_['source']}={r_['status']}" for r_ in res)
            msg = (f"**{kw['name']}** (`{kw['id']}`)를 추적 목록에 추가하고 수집했습니다 ({st}).\n"
                   f"다음 주간 리포트부터 순위·원인 분석에 포함됩니다.\n\n{site_url}/#keyword/{kw['id']}")
        code = 0
    print(msg)
    if comment_file:
        with open(comment_file, "w", encoding="utf-8") as f:
            f.write(msg + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
