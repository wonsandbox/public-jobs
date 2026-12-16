#!/usr/bin/env bash
# public-jobs 자동 배포: 새 커밋이 있을 때만 pull + compose 반영
set -euo pipefail
cd "$HOME/public-jobs"
git fetch --quiet origin main
LOCAL=$(git rev-parse HEAD)
REMOTE=$(git rev-parse origin/main)
if [ "$LOCAL" = "$REMOTE" ]; then
  exit 0
fi
echo "$(date -Is) 새 커밋 $REMOTE 배포 시작"
git pull --ff-only --quiet origin main
docker compose up -d
echo "$(date -Is) 배포 완료"
