#!/usr/bin/env bash
# DB storage for GitHub Actions. GitHub Pages only serves static files, so the SQLite DB, weekly reports and
# custom keywords are kept as one asset (state.tar.gz) on the release tagged "state".
#   scripts/state.sh pull   download + extract (first run: starts empty)
#   scripts/state.sh push   checkpoint SQLite, pack, upload (replaces the previous asset)
set -euo pipefail
TAG=state
ASSET=state.tar.gz
case "${1:-}" in
  pull)
    if gh release download "$TAG" -p "$ASSET" -O "$ASSET" --clobber 2>/dev/null; then
      tar xzf "$ASSET" && echo "state restored: $(du -h data/idft.sqlite3 | cut -f1)"
    elif gh release view "$TAG" >/dev/null 2>&1; then
      echo "release '$TAG' exists but download failed; refusing to continue with an empty DB" >&2
      exit 1
    else
      echo "no state yet, starting with an empty DB"
    fi
    touch .state_pulled ;;
  push)
    # never overwrite the stored DB unless this run started from it
    [ -f .state_pulled ] || { echo "state was not pulled in this run; not uploading" >&2; exit 1; }
    python - <<'PY'
import sqlite3
c = sqlite3.connect("data/idft.sqlite3")
c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
c.execute("PRAGMA journal_mode=DELETE")
c.close()
PY
    files=(data/idft.sqlite3)
    [ -d reports ] && files+=(reports)
    [ -f config/keywords_custom.yaml ] && files+=(config/keywords_custom.yaml)
    tar czf "$ASSET" "${files[@]}"
    gh release view "$TAG" >/dev/null 2>&1 || gh release create "$TAG" --title "DB 저장소 (자동 갱신)" \
      --notes "GitHub Actions가 수집할 때마다 state.tar.gz(SQLite DB·리포트·추가 키워드)를 교체합니다. 지우지 마세요." --prerelease
    gh release upload "$TAG" "$ASSET" --clobber
    echo "state saved: $(du -h "$ASSET" | cut -f1)" ;;
  *) echo "usage: $0 pull|push"; exit 2 ;;
esac
