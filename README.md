# 인도네시아 음식 트렌드 분석 (idft)

인도네시아 사용자가 많이 쓰는 검색·뉴스·영상·SNS에서 음식 관련 데이터를 **하루 4회** 수집합니다. 수집한 데이터는 **일별로 정리**하고, **매주 트렌드 순위와 상승·하락 원인 리포트**를 만듭니다. 대시보드에서 **아무 키워드나 입력해 실시간으로 분석**할 수도 있습니다.

전체 분석 흐름과 판단 기준은 [docs/PROCESS.md](docs/PROCESS.md)에 정리했습니다. 첨부 PDF의 프로세스를 이 목적에 맞게 고친 버전입니다.

## 빠른 시작

```bash
cd ~/indonesia-food-trends
uv venv && uv pip install -e .        # 또는: python -m venv .venv && .venv/bin/pip install -e .
cp .env.example .env                  # API 키 입력 (아래 표 참고, 없어도 동작)

.venv/bin/python -m idft backfill           # 처음 1회: 과거 데이터 채우기 (10~20분)
.venv/bin/python -m idft schedule install   # 하루 4회 수집 + 매주 월요일 리포트 자동 실행 (macOS)
.venv/bin/python -m idft dashboard          # 대시보드 → http://localhost:8501
```

## 데이터 소스

| 소스 | 필요한 것 | 없을 때 |
|---|---|---|
| Google Trends 검색 관심도·급상승 검색어 | 없음 | – |
| Google 실시간 인기 검색어 (인도네시아) | 없음 | – |
| Google News (인도네시아어 기사) | 없음 | – |
| 위키백과 조회수 | 없음 | – |
| YouTube 키워드별 영상·인기 동영상 | `YOUTUBE_API_KEY` (무료) | 건너뜀 |
| Instagram 해시태그 24시간 게시물 | `IG_USER_ID`, `IG_ACCESS_TOKEN` + 설정에서 enabled | 건너뜀 |
| TikTok, GoFood/GrabFood 등 | CSV 수동 입력 (`idft import-csv`) | – |
| Claude (원인 분석·음식 판별·AI 리포트) | `ANTHROPIC_API_KEY` 또는 `ant auth login` | 규칙 기반 요약 |

**API가 없어서 자동 수집하지 않는 것**
- TikTok: Research API는 연구기관만 쓸 수 있습니다.
- X(Twitter): API가 유료입니다.
- Facebook: 검색 API가 없습니다.
- 약관 위반이 되는 크롤링은 넣지 않았습니다.

TikTok은 Creative Center(인도네시아, 최근 7일 인기 해시태그)에서 확인한 숫자를 [scripts/manual_template.csv](scripts/manual_template.csv) 형식으로 넣으면 분석에 포함됩니다. 누적값(`views_cum`)을 넣으면 하루 증가량으로 자동 변환합니다.

### YouTube API 키 받기
1. https://console.cloud.google.com 에서 프로젝트를 만듭니다.
2. "YouTube Data API v3"를 사용 설정합니다.
3. 사용자 인증 정보에서 API 키를 만듭니다.
4. 받은 키를 `.env`의 `YOUTUBE_API_KEY`에 넣습니다.

## 명령어

| 명령 | 설명 |
|---|---|
| `python -m idft collect` | 지금 수집. 하루 1회 소스는 이미 수집했으면 건너뜀 (`--force`, `--source news`) |
| `python -m idft report [--week-end 2026-12-20] [--no-llm]` | 주간 리포트 → `reports/2026-W51.md` |
| `python -m idft keywords [--add "Mie Pedas" --terms "mie pedas,mi pedas"]` | 키워드 사전 보기/추가 |
| `python -m idft candidates` | 추적 목록 밖에서 발견된 신규 음식 후보 |
| `python -m idft import-csv file.csv` | 수동 데이터 입력 |
| `python -m idft status` | 최근 수집 로그 |
| `python -m idft schedule install \| uninstall \| status` | 자동 실행 관리 |

## 설정 파일

- [config/settings.yaml](config/settings.yaml)
  - 수집 시각(2~5개, WIB)
  - 소스 켜기/끄기
  - 지표 가중치와 최소 볼륨
  - 상승·하락 기준
  - Claude 모델
- [config/keywords.yaml](config/keywords.yaml): 키워드 사전. 검색어 변형, 위키 문서, 해시태그, 동음이의어 제외어를 둡니다.
- [config/events.yaml](config/events.yaml): 라마단·르바란·성탄절 등 시즌 달력. **매년 공식 일정으로 갱신하세요.**

## 자동 실행

- 수집 시각은 WIB 기준으로 설정하고, Mac의 현지 시각으로 바꿔 launchd에 등록합니다. 한국(KST)이면 09·14·19·24시입니다.
- Mac이 잠자기 중이면 깨어날 때 한 번 실행합니다. 꺼져 있던 시간대의 실시간 목록(인기 검색어 등)은 빠집니다.
- 일별 데이터(검색량·조회수)는 다음 수집 때 기간 전체를 다시 받으므로 빠지지 않습니다.
- 24시간 빠짐없이 돌리려면 항상 켜진 서버나 클라우드에서 `python -m idft collect`를 cron에 등록하세요.
- 로그는 `data/logs/`에 쌓입니다.

## 폴더 구조

```
idft/                 수집·분석 코드
  collectors/         소스별 수집기 (google_trends, news, wikipedia, youtube, instagram, manual)
  pipeline.py         수집 실행 → 음식 판별 → 신규 후보 → 일별 지표
  analysis.py         주간 신호 판별 (강한/약한/급등/하락), 관심도 지수
  causes.py           원인 분석 (근거 수집 + Claude)
  report.py           주간 리포트
  explorer.py         대시보드 키워드 실시간 분석
dashboard/app.py      Streamlit 대시보드
data/                 SQLite(idft.sqlite3), 원천 데이터(raw/), 로그
reports/              주간 리포트 (.md, .json)
```

## 비용과 한계

- **Claude 비용**: 수집 1회당 음식 판별 1번, 주간 리포트 1번, 대시보드 AI 리포트는 누를 때마다 1번 호출합니다. 모델은 `settings.yaml`의 `llm.model`에서 바꿀 수 있습니다.
- **Google Trends**: 비공식 접근이라 요청이 많으면 일시 차단(429)될 수 있습니다. 실패하면 그날은 다른 소스로 분석하고, 다음 수집 때 90일치를 다시 받습니다.
- **해석 범위**: 결과는 관심(검색·기사·영상)의 변화이며 판매량이 아닙니다. 리포트의 "한계" 섹션을 함께 보세요.

## GitHub Pages 배포 (Mac이 꺼져 있어도 동작)

GitHub Actions가 수집과 분석을 맡고, 결과는 GitHub Pages 정적 사이트로 게시됩니다.

| 구성 | 역할 |
|---|---|
| `.github/workflows/collect.yml` | 하루 4회 수집 (WIB 07·12·17·22시), 월요일 08:00 WIB 주간 리포트, 실행할 때마다 사이트 갱신 |
| `.github/workflows/request.yml` | 사이트의 "분석 요청" / "추적 요청" 버튼으로 만든 이슈(`분석: 키워드`, `추적: 키워드`)를 처리. 저장소 소유자가 만든 이슈만 실행 |
| `scripts/state.sh` | DB 저장소. Pages는 파일만 서비스하므로 SQLite DB, 리포트, 추가 키워드를 Release `state`의 `state.tar.gz`로 보관 (실행할 때마다 교체, 14일치 백업은 Actions 아티팩트) |
| `idft/export.py`, `web/` | DB → JSON 내보내기 + 정적 대시보드 (`python -m idft export-site` → `site/`) |

API 키는 저장소 **Settings → Secrets and variables → Actions**에 등록합니다: `ANTHROPIC_API_KEY`, `YOUTUBE_API_KEY` (선택: `IG_USER_ID`, `IG_ACCESS_TOKEN`).
수동 실행: **Actions → collect → Run workflow** (collect / report / export 선택).
