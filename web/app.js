"use strict";
// Static dashboard: reads JSON exported by `python -m idft export-site` (GitHub Actions, 4x/day).

const REPO = (() => {
  const owner = location.hostname.endsWith(".github.io") ? location.hostname.split(".")[0] : null;
  const repo = location.pathname.split("/").filter(Boolean)[0];
  return owner && repo ? `${owner}/${repo}` : null;
})();
const SITE = location.origin + location.pathname.replace(/index\.html$/, "").replace(/\/$/, "");
const cache = {};
const view = document.getElementById("view");

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = x => x == null ? "–" : `${x > 0 ? "+" : ""}${Math.round(x * 100)}%`;
const pctCls = x => x == null ? "" : x > 0 ? "pos" : x < 0 ? "neg" : "";
const num = (x, d = 0) => x == null ? "–" : Number(x).toLocaleString("ko-KR", { maximumFractionDigits: d });
const md = s => DOMPurify.sanitize(marked.parse(s || ""));
const cssVar = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

async function getJSON(path) {
  if (!(path in cache)) {
    cache[path] = fetch(path, { cache: "no-cache" }).then(r => { if (!r.ok) throw new Error(`${path}: ${r.status}`); return r.json(); });
  }
  return cache[path];
}
const issueURL = (title, body = "") => REPO
  ? `https://github.com/${REPO}/issues/new?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}` : null;

function badge(signal, labels) {
  const cls = { strong_up: "b-up", weak_up: "b-up", spike: "b-spike", down: "b-down", strong_down: "b-down" }[signal] || "b-flat";
  return `<span class="badge ${cls}">${esc(labels[signal] || signal)}</span>`;
}

// ── charts (one source per chart: different scales never share an axis) ─────────────────
const charts = [];
function clearCharts() { while (charts.length) charts.pop().destroy(); }
function lineChart(canvas, points, { label, color, fmt = v => num(v, 1), stepped = false } = {}) {
  color = color || cssVar("--accent");
  const grid = cssVar("--grid"), text = cssVar("--text-2");
  const c = new Chart(canvas, {
    type: "line",
    data: { labels: points.map(p => p[0]), datasets: [{ label, data: points.map(p => p[1]), borderColor: color,
      backgroundColor: color + "22", fill: true, borderWidth: 2, pointRadius: 0, pointHoverRadius: 4, tension: 0.25, stepped }] },
    options: {
      maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { display: false },
        tooltip: { callbacks: { label: ctx => `${label}: ${fmt(ctx.parsed.y)}` } } },
      scales: {
        x: { ticks: { color: text, maxTicksLimit: 6, maxRotation: 0 }, grid: { display: false } },
        y: { beginAtZero: true, ticks: { color: text, maxTicksLimit: 5 }, grid: { color: grid }, border: { display: false } },
      },
    },
  });
  charts.push(c);
}
function chartCards(container, specs) {
  container.innerHTML = specs.map((s, i) => `<div class="card chart-card"><h3>${esc(s.title)}</h3>
    <div class="muted small">${esc(s.sub || "")}</div><div class="chart-box"><canvas id="c${i}"></canvas></div></div>`).join("");
  specs.forEach((s, i) => lineChart(document.getElementById(`c${i}`), s.points, s));
}

// ── overview ─────────────────────────────────────────────────────────────────────────────
let overviewMode = "weekly";
async function renderOverview() {
  const [S, T] = await Promise.all([getJSON("data/summary.json"), getJSON("data/trending.json")]);
  const L = S.signal_labels, tb = S[overviewMode];
  const rows = tb.rows || [];
  const ranked = rows.filter(r => r.index != null).sort((a, b) => a.rank - b.rank);
  const up = rows.filter(r => ["strong_up", "weak_up"].includes(r.signal)).sort((a, b) => b.momentum - a.momentum);
  const down = rows.filter(r => ["strong_down", "down"].includes(r.signal)).sort((a, b) => a.momentum - b.momentum);
  const spikes = rows.filter(r => r.signal === "spike");
  const rep = S.report;
  const repBlock = rep && overviewMode === "weekly" && (rep.overview_ko || (rep.actions_ko || []).length) ? `
    <div class="card"><div class="muted small">주간 리포트 ${esc(rep.name)} · 원인 분석: ${rep.analysis_by === "claude" ? "Claude" : "규칙 기반"}</div>
    ${rep.overview_ko ? `<p>${esc(rep.overview_ko)}</p>` : ""}
    ${(rep.actions_ko || []).length ? `<b>권장 액션</b><ol>${rep.actions_ko.map(a => `<li>${esc(a)}</li>`).join("")}</ol>` : ""}</div>` : "";
  const food = T.filter(t => t.source !== "youtube_search").slice(0, 15);
  view.innerHTML = `
    <div class="row" style="justify-content:space-between">
      <h1>${tb.week_start ? `${tb.week_start} ~ ${tb.week_end}` : "데이터 없음"}</h1>
      <div class="seg" id="mode"><button data-m="weekly">지난주(확정)</button><button data-m="rolling">최근 7일</button></div>
    </div>
    <p class="muted small">각 음식의 이번 기간 하루 평균을 이전 8주와 비교합니다. 두 개 이상 소스에서 확인돼야 '강한 상승'입니다.</p>
    <div class="grid tiles">
      ${[["상승 신호", up.length], ["강한 상승", up.filter(r => r.signal === "strong_up").length],
         ["하락", down.length], ["일시적 급등", spikes.length], ["추적 음식", rows.length]]
        .map(([l, n]) => `<div class="card tile"><div class="num">${n}</div><div class="lbl">${l}</div></div>`).join("")}
    </div>
    ${repBlock ? `<h2>요약</h2>${repBlock}` : ""}
    <h2>상승·하락 신호</h2>
    <div class="grid two">
      <div class="tbl-wrap">${moverTable(up.slice(0, 12), L, "상승 신호가 없습니다.")}</div>
      <div class="tbl-wrap">${moverTable([...down.slice(0, 8), ...spikes.slice(0, 4)], L, "하락·급등 신호가 없습니다.")}</div>
    </div>
    <h2>관심도 순위</h2>
    <p class="muted small">관심도 지수 100 = 추적 음식 평균. 음식 이름을 누르면 추이를 봅니다.</p>
    <div class="tbl-wrap"><table><thead><tr><th class="n">순위</th><th>음식</th><th class="n">지수</th><th class="n">순위 변화</th>
      <th class="n">8주 대비</th><th>신호</th><th class="n">소스 수</th><th>참고</th></tr></thead><tbody>
      ${ranked.slice(0, 30).map(r => `<tr><td class="n">${r.rank}</td><td><a href="#keyword/${esc(r.keyword)}">${esc(r.name)}</a></td>
        <td class="n">${num(r.index)}</td><td class="n">${rankChange(r.rank_change)}</td>
        <td class="n ${pctCls(r.momentum)}">${pct(r.momentum)}</td><td>${badge(r.signal, L)}</td><td class="n">${r.n_sources}</td>
        <td class="small muted">${flags(r).join(" · ")}</td></tr>`).join("")}
    </tbody></table></div>
    <h2>지금 뜨는 음식 관련 검색·기사 (최근 7일)</h2>
    <div class="tbl-wrap"><table><thead><tr><th>날짜</th><th>출처</th><th>제목</th></tr></thead><tbody>
      ${food.map(t => `<tr><td class="small">${esc(t.date)}</td><td class="small muted">${esc(srcName(t.source))}</td>
        <td>${t.url ? `<a href="${esc(t.url)}" target="_blank" rel="noopener">${esc(t.title)}</a>` : esc(t.title)}</td></tr>`).join("")
        || `<tr><td colspan="3" class="muted">없음</td></tr>`}
    </tbody></table></div>`;
  document.querySelectorAll("#mode button").forEach(b => {
    b.classList.toggle("on", b.dataset.m === overviewMode);
    b.onclick = () => { overviewMode = b.dataset.m; renderOverview(); };
  });
}
const rankChange = x => x == null ? "new" : x > 0 ? `<span class="pos">▲${x}</span>` : x < 0 ? `<span class="neg">▼${-x}</span>` : "–";
const srcName = s => ({ google_trending: "Google 인기검색", google_rising: "Google 급상승 연관", news_discovery: "뉴스",
  youtube_popular: "YouTube 인기", youtube_search: "YouTube" }[s] || s);
function flags(r) {
  const f = [];
  if (r.sustained) f.push("2주 연속");
  if (r.emerging) f.push("작은 규모·빠른 성장");
  if ((r.events || []).length) f.push("시즌: " + r.events.join(", "));
  if (r.yoy != null) f.push(`전년 ${pct(r.yoy)}`);
  return f;
}
function moverTable(rows, L, empty) {
  if (!rows.length) return `<p class="muted" style="padding:0 12px">${empty}</p>`;
  return `<table><thead><tr><th>음식</th><th>신호</th><th class="n">8주 대비</th><th>참고</th></tr></thead><tbody>
    ${rows.map(r => `<tr><td><a href="#keyword/${esc(r.keyword)}">${esc(r.name)}</a></td><td>${badge(r.signal, L)}</td>
      <td class="n ${pctCls(r.momentum)}">${pct(r.momentum)}</td><td class="small muted">${[...flags(r), r.peak_day && r.signal === "spike" ? `최고점 ${r.peak_day}` : ""].filter(Boolean).join(" · ")}</td></tr>`).join("")}
  </tbody></table>`;
}

// ── keyword search & analysis ────────────────────────────────────────────────────────────
async function findKeyword(q) {
  const [K, E] = await Promise.all([getJSON("data/keywords.json"), getJSON("data/explore/index.json")]);
  const s = q.trim().toLowerCase();
  const k = K.find(k => k.id === s || k.name.toLowerCase() === s || k.terms.includes(s));
  if (k) return { type: "keyword", id: k.id };
  const e = E.find(e => e.term.toLowerCase() === s || e.slug === s);
  if (e) return { type: "explore", id: e.slug };
  return { type: "live", id: q.trim() };
}

async function searchBox(value = "") {
  const [K, E] = await Promise.all([getJSON("data/keywords.json"), getJSON("data/explore/index.json")]);
  return `<form class="search" id="sform"><input id="q" list="kwlist" placeholder="음식 키워드 (예: cromboloni, es kopi susu, bakso)" value="${esc(value)}" autocomplete="off">
    <datalist id="kwlist">${K.map(k => `<option value="${esc(k.name)}">`).join("")}${E.map(e => `<option value="${esc(e.term)}">`).join("")}</datalist>
    <button class="btn">분석</button></form>`;
}
function bindSearch() {
  document.getElementById("sform").onsubmit = async ev => {
    ev.preventDefault();
    const q = document.getElementById("q").value;
    if (!q.trim()) return;
    const r = await findKeyword(q);
    location.hash = r.type === "live" ? `#live/${encodeURIComponent(r.id)}` : `#${r.type}/${r.id}`;
  };
}

async function renderKeywordHome() {
  const [K, E] = await Promise.all([getJSON("data/keywords.json"), getJSON("data/explore/index.json")]);
  view.innerHTML = `<h1>키워드 분석</h1>${await searchBox()}
    <p class="muted small">추적 중인 음식은 저장된 추이·원인 분석을 바로 보여줍니다. 그 밖의 키워드는 위키백과 조회수를 즉시 보여주고,
    Google 검색·뉴스·YouTube를 포함한 전체 분석은 요청 시 GitHub Actions가 몇 분 안에 실행합니다.</p>
    ${E.length ? `<h2>요청으로 분석한 키워드</h2><div class="chips">${E.map(e => `<a class="chip" href="#explore/${esc(e.slug)}">${esc(e.term)} <span class="muted">${esc(e.fetched_at.slice(0, 10))}</span></a>`).join("")}</div>` : ""}
    <h2>추적 중인 음식 (${K.length})</h2>
    ${["main", "snack", "drink", "foreign"].map(c => `<h3>${{ main: "식사", snack: "간식·디저트", drink: "음료", foreign: "해외 음식" }[c]}</h3>
      <div class="chips">${K.filter(k => k.category === c).map(k => `<a class="chip" href="#keyword/${esc(k.id)}">${esc(k.name)}</a>`).join("")}</div>`).join("")}`;
  bindSearch();
}

async function renderKeyword(id) {
  const [S, D] = await Promise.all([getJSON("data/summary.json"), getJSON(`data/series/${id}.json`)]);
  const L = S.signal_labels, ML = S.metric_labels, k = D.keyword;
  const wk = (S.weekly.rows || []).find(r => r.keyword === id), rl = (S.rolling.rows || []).find(r => r.keyword === id);
  const days = Number(sessionStorage.getItem("days") || 120);
  const cut = new Date(Date.now() - days * 864e5).toISOString().slice(0, 10);
  const order = ["google_trends:interest", "wikipedia:views", "news:articles", "youtube_search:views",
    "youtube_search:new_videos", "instagram:recent_media", "manual:tiktok_views_new", "trending:appearances"];
  const specs = order.filter(key => D.series[key]).map(key => ({
    title: ML[key] || key, points: D.series[key].filter(p => p[0] >= cut), label: ML[key] || key,
    sub: key === "google_trends:interest" ? "nasi goreng 평균 = 100 기준 상대값" : key === "news:articles" ? "하루 기사 수" : "하루 값",
    stepped: key === "news:articles" || key === "trending:appearances",
  }));
  const thin = specs.filter(s => s.points.length < 7).map(s => s.title);
  specs.splice(0, specs.length, ...specs.filter(s => s.points.length >= 7));
  const stat = (r, t) => r ? `<div class="card"><div class="muted small">${t} (${r === wk ? S.weekly.week_end : S.rolling.week_end}까지 7일)</div>
      <div class="row" style="margin-top:6px">${badge(r.signal, L)} <b class="${pctCls(r.momentum)}">${pct(r.momentum)}</b>
      <span class="muted small">순위 ${r.rank ?? "–"} · 지수 ${num(r.index)} · 확인 소스 ${r.n_sources}</span></div>
      <div class="small muted">${flags(r).join(" · ")}</div></div>` : "";
  const c = D.cause;
  view.innerHTML = `${await searchBox(k.name)}
    <h1>${esc(k.name)} <span class="muted small">${esc(k.terms.join(", "))}</span></h1>
    <div class="grid two">${stat(wk, "지난주")}${stat(rl, "최근 7일")}</div>
    ${c ? `<h2>원인 분석 (${esc(c.report)})</h2><div class="note"><b>${esc(c.cause_label)}</b> · 신뢰도 ${esc(c.conf_label)}<br>${esc(c.summary_ko)}</div>` : ""}
    <div class="row" style="justify-content:space-between;margin-top:20px"><h2 style="margin:0">추이</h2>
      <div class="seg" id="days">${[90, 120, 180, 365].map(d => `<button data-d="${d}">${d}일</button>`).join("")}</div></div>
    <p class="muted small">소스마다 단위가 달라 차트를 따로 그립니다.${thin.length ? ` 아직 쌓인 날이 적어 생략: ${esc(thin.join(", "))}` : ""}</p>
    <div class="grid charts" id="charts"></div>
    <h2>최근 관련 기사</h2>
    ${D.articles.length ? `<ul class="list">${D.articles.map(a => `<li><span class="muted small">${esc(a.pub_date)}</span>
      <a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a> <span class="muted small">${esc(a.publisher || "")}</span></li>`).join("")}</ul>`
      : `<p class="muted">수집된 기사가 없습니다.</p>`}`;
  chartCards(document.getElementById("charts"), specs);
  document.querySelectorAll("#days button").forEach(b => {
    b.classList.toggle("on", Number(b.dataset.d) === days);
    b.onclick = () => { sessionStorage.setItem("days", b.dataset.d); renderKeyword(id); };
  });
  bindSearch();
}

async function renderExplore(slug) {
  const D = await getJSON(`data/explore/${slug}.json`);
  const S = D.series;
  const specs = [
    { title: "Google 검색 (90일, 일별)", sub: "기간 평균 = 100", points: S.gt_daily, label: "검색 관심도" },
    { title: "Google 검색 (12개월, 주별)", sub: "기간 평균 = 100", points: S.gt_weekly, label: "검색 관심도" },
    { title: `위키백과 조회수${D.wiki_title ? ` · ${D.wiki_title}` : ""}`, sub: "하루 조회수", points: S.wiki, label: "조회수", fmt: v => num(v) },
    { title: "뉴스 기사 (30일)", sub: "하루 기사 수", points: S.news_daily, label: "기사", stepped: true, fmt: v => num(v) },
  ].filter(s => s.points && s.points.length);
  const req = issueURL(`분석: ${D.term}`);
  view.innerHTML = `${await searchBox(D.term)}
    <h1>${esc(D.term)} <span class="muted small">분석 시각 ${esc(D.fetched_at)} · ${D.report_by === "claude" ? "Claude 리포트" : "규칙 기반 리포트"}</span></h1>
    <div class="row">${req ? `<a class="btn ghost" href="${req}" target="_blank" rel="noopener">다시 분석 요청</a>` : ""}
      ${REPO ? `<a class="btn ghost" href="${issueURL(`추적: ${D.term}`)}" target="_blank" rel="noopener">추적 목록에 추가 요청</a>` : ""}</div>
    <h2>분석 리포트</h2><div class="md">${md(D.report_markdown)}</div>
    <h2>추이</h2><div class="grid charts" id="charts"></div>
    <div class="grid two" style="margin-top:12px">
      <div class="card"><h3>급상승 연관 검색어</h3>${chipList(D.related_rising.map(r => `${r.query} (${r.value === 0 ? "급상승" : "+" + r.value + "%"})`))}
        <h3>인기 연관 검색어</h3>${chipList(D.related_top.map(r => r.query))}</div>
      <div class="card"><h3>관심이 높은 지역</h3>${Object.keys(D.regions).length ? `<table>${Object.entries(D.regions).map(([k, v]) =>
        `<tr><td>${esc(k)}</td><td class="n">${num(v)}</td></tr>`).join("")}</table>` : `<p class="muted">데이터 없음</p>`}</div>
    </div>
    <h2>관련 기사</h2>${D.articles.length ? `<ul class="list">${D.articles.map(a => `<li><span class="muted small">${esc(a.pub_date)}</span>
      <a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.title)}</a></li>`).join("")}</ul>` : `<p class="muted">없음</p>`}
    ${D.youtube.length ? `<h2>YouTube 최근 7일</h2><ul class="list">${D.youtube.map(v => `<li><a href="${esc(v.url)}" target="_blank" rel="noopener">${esc(v.title)}</a>
      <span class="muted small">${esc(v.channel)} · 조회 ${num(v.views)}</span></li>`).join("")}</ul>` : ""}
    ${Object.keys(D.errors).length ? `<p class="muted small">수집 실패: ${esc(Object.entries(D.errors).map(([k, v]) => `${k} (${String(v).slice(0, 80)})`).join(", "))}</p>` : ""}`;
  chartCards(document.getElementById("charts"), specs);
  bindSearch();
}
const chipList = xs => xs.length ? `<div class="chips">${xs.map(x => `<span class="chip">${esc(x)}</span>`).join("")}</div>` : `<p class="muted">없음</p>`;

async function renderLive(term) {
  const req = issueURL(`분석: ${term}`, "이 이슈를 만들면 GitHub Actions가 Google 검색·뉴스·위키백과·YouTube를 수집해 분석 리포트를 사이트에 올리고 여기에 링크를 답니다.");
  view.innerHTML = `${await searchBox(term)}<h1>${esc(term)}</h1>
    <div class="note">아직 분석하지 않은 키워드입니다. 아래는 브라우저에서 바로 가져온 위키백과(인도네시아어) 조회수입니다.
    Google 검색·뉴스·YouTube·원인 분석까지 포함한 전체 분석은 요청하면 몇 분 뒤 이 사이트에 올라옵니다.
    <div class="row" style="margin-top:10px">${req ? `<a class="btn" href="${req}" target="_blank" rel="noopener">전체 분석 요청 (GitHub 이슈)</a>
      <a class="btn ghost" href="${issueURL(`추적: ${term}`)}" target="_blank" rel="noopener">추적 목록에 추가 요청</a>` : `<span class="muted small">GitHub Pages에서 열면 요청 버튼이 나타납니다.</span>`}</div></div>
    <h2>위키백과 조회수 (최근 1년)</h2><div class="grid charts" id="charts"><p class="muted">불러오는 중…</p></div>`;
  bindSearch();
  try {
    const os = await fetch(`https://id.wikipedia.org/w/api.php?action=opensearch&format=json&origin=*&limit=1&namespace=0&search=${encodeURIComponent(term)}`).then(r => r.json());
    const title = os[1] && os[1][0];
    if (!title) throw new Error("일치하는 위키백과 문서가 없습니다.");
    const f = d => d.toISOString().slice(0, 10).replace(/-/g, "");
    const end = new Date(Date.now() - 864e5), start = new Date(Date.now() - 366 * 864e5);
    const pv = await fetch(`https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/id.wikipedia/all-access/user/${encodeURIComponent(title.replace(/ /g, "_"))}/daily/${f(start)}/${f(end)}`).then(r => r.json());
    const pts = (pv.items || []).map(i => [`${i.timestamp.slice(0, 4)}-${i.timestamp.slice(4, 6)}-${i.timestamp.slice(6, 8)}`, i.views]);
    const avg = a => a.reduce((s, p) => s + p[1], 0) / (a.length || 1);
    const last = avg(pts.slice(-7)), base = avg(pts.slice(-63, -7));
    chartCards(document.getElementById("charts"), [{ title: `위키백과 · ${title}`, sub: `최근 7일 평균 ${num(last, 1)} · 이전 8주 평균 ${num(base, 1)} (${pct(base ? last / base - 1 : null)})`,
      points: pts, label: "조회수", fmt: v => num(v) }]);
    if (avg(pts) < 20) document.getElementById("charts").insertAdjacentHTML("beforeend", `<p class="muted small">하루 평균 조회수가 20 미만이라 변화율은 참고용입니다.</p>`);
  } catch (e) {
    document.getElementById("charts").innerHTML = `<p class="muted">${esc(e.message)}</p>`;
  }
}

// ── reports, candidates, status ──────────────────────────────────────────────────────────
async function renderReports(name) {
  const names = await getJSON("reports/index.json");
  name = name || names[0];
  const text = name ? await fetch(`reports/${name}.md`, { cache: "no-cache" }).then(r => r.text()) : "";
  view.innerHTML = `<div class="row" style="justify-content:space-between"><h1>주간 리포트</h1>
    <select id="rsel" class="btn ghost">${names.map(n => `<option ${n === name ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></div>
    <p class="muted small">매주 월요일 08:00 (자카르타 시간)에 지난주(월~일) 리포트가 생성됩니다.</p>
    ${name ? `<div class="md">${md(text)}</div>` : `<p class="muted">아직 리포트가 없습니다.</p>`}`;
  const sel = document.getElementById("rsel");
  if (sel) sel.onchange = () => { location.hash = `#reports/${sel.value}`; };
}

async function renderCandidates() {
  const C = await getJSON("data/candidates.json");
  view.innerHTML = `<h1>급상승·신규 음식 후보</h1>
    <p class="muted small">Google 급상승 연관 검색어·인기 검색어·뉴스에서 발견됐지만 아직 추적 목록에 없는 음식입니다. 여러 번, 여러 곳에서 보일수록 의미 있는 신호입니다.</p>
    <div class="tbl-wrap"><table><thead><tr><th>후보</th><th class="n">등장</th><th>발견 위치</th><th>처음·마지막</th><th>예시</th><th></th></tr></thead><tbody>
    ${C.map(c => `<tr><td><a href="#live/${encodeURIComponent(c.term)}">${esc(c.term)}</a></td><td class="n">${c.hits}</td>
      <td class="small">${esc(c.sources.map(srcName).join(", "))}</td><td class="small muted">${esc(c.first_seen)} · ${esc(c.last_seen)}</td>
      <td class="small">${esc(c.sample.slice(0, 80))}</td>
      <td>${REPO ? `<a class="small" href="${issueURL(`추적: ${c.term}`)}" target="_blank" rel="noopener">추적 요청</a>` : ""}</td></tr>`).join("")
      || `<tr><td colspan="6" class="muted">없음</td></tr>`}
    </tbody></table></div>`;
}

async function renderStatus() {
  const [S, St] = await Promise.all([getJSON("data/summary.json"), getJSON("data/status.json")]);
  const cls = s => s === "ok" ? "b-up" : s === "error" || s === "aborted" ? "b-down" : "b-flat";
  view.innerHTML = `<h1>수집 현황</h1>
    <p class="muted small">사이트 갱신: ${esc(S.generated_at)} WIB. 수집은 07·12·17·22시(WIB)에 실행되고, 하루 1회 소스(Google Trends, 위키백과, YouTube 검색)는 그날 첫 실행에서만 가져옵니다.</p>
    <div class="tbl-wrap"><table><thead><tr><th>시작 (WIB)</th><th>소스</th><th>상태</th><th class="n">항목</th><th>메시지</th></tr></thead><tbody>
    ${St.runs.map(r => `<tr><td class="small">${esc((r.started_at || "").replace("T", " ").slice(0, 16))}</td><td>${esc(r.source)}</td>
      <td><span class="badge ${cls(r.status)}">${esc(r.status)}</span></td><td class="n">${num(r.n_items)}</td>
      <td class="small muted">${esc((r.message || "").split("\n")[0])}</td></tr>`).join("")}
    </tbody></table></div>`;
}

// ── router ───────────────────────────────────────────────────────────────────────────────
async function route() {
  clearCharts();
  const [tab, ...rest] = (location.hash.slice(1) || "overview").split("/");
  const arg = decodeURIComponent(rest.join("/"));
  const navTab = { keyword: "keyword", explore: "keyword", live: "keyword" }[tab] || tab;
  document.querySelectorAll("#tabs a").forEach(a => a.classList.toggle("on", a.dataset.tab === navTab));
  try {
    if (tab === "keyword" && arg) await renderKeyword(arg);
    else if (tab === "keyword") await renderKeywordHome();
    else if (tab === "explore") await renderExplore(arg);
    else if (tab === "live") await renderLive(arg);
    else if (tab === "reports") await renderReports(arg);
    else if (tab === "candidates") await renderCandidates();
    else if (tab === "status") await renderStatus();
    else await renderOverview();
  } catch (e) {
    view.innerHTML = `<p class="muted">불러오지 못했습니다: ${esc(e.message)}</p>`;
  }
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);
getJSON("data/summary.json").then(S => { document.getElementById("updated").textContent = `갱신 ${S.generated_at.replace("T", " ").slice(0, 16)} WIB`; }).catch(() => {});
route();
