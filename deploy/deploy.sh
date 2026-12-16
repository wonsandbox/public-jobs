#!/usr/bin/env bash
# public-jobs 자동 배포: 새 커밋이 있을 때만 pull + compose 반영
set -euo pipefail
cd "$HOME/public-jobs"
# 실행 권한 비트 차이로 pull이 막히지 않게 한다 (저장소 파일 모드와 무관하게 동작)
git config core.fileMode false
git fetch --quiet origin main
LOCAL=$(git rev-parse HEAD)
REMOTE=$(git rev-parse origin/main)
if [ "$LOCAL" = "$REMOTE" ]; then
  exit 0
fi
echo "$(date -Is) 새 커밋 $REMOTE 배포 시작"
git pull --ff-only --quiet origin main
chmod +x deploy/deploy.sh || true
# 서비스/타이머 파일이 바뀌었으면 설치본도 함께 갱신한다
mkdir -p "$HOME/.config/systemd/user"
cp deploy/public-jobs-deploy.service deploy/public-jobs-deploy.timer "$HOME/.config/systemd/user/"
systemctl --user daemon-reload || true
# 코드 변경이 실제로 반영되도록 이미지까지 다시 빌드한다
docker compose up -d --build
echo "$(date -Is) 배포 완료"
