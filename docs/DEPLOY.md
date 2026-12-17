# public-jobs 배포 (3단계)

작성: 2026-12-16, wonsandbox

## 서비스 서버 추천: won-server (라즈베리파이 5)
- wideastore(노트북 서버)는 아직 24시간 가동이 아니므로 주민 서비스 서버로는 부적합하다. Dify 에이전트 전용으로 둔다.
- won-server는 n8n과 프린터가 이미 상시 가동 중이고 전력 소모가 낮다.
- 공개 경로는 Cloudflare, 관리 경로는 Tailscale로 기존 구조를 그대로 쓴다.

## 배포 방식: 서버가 스스로 당겨오기 (인바운드 포트 없음)
GitHub에 push하면 won-server의 타이머가 1분마다 저장소를 확인해 새 커밋이 있을 때만
`git pull` 후 `docker compose up -d`를 실행한다.
- 웹훅처럼 외부에서 서버로 들어오는 포트를 열지 않는다 (제로트러스트 원칙과 일치).
- 실패하면 로그에 남기고 다음 주기에 다시 시도한다. 기존 컨테이너는 건드리지 않는다.

## 설치 (won-server에서 1회)
```bash
git clone https://github.com/wonsandbox/public-jobs.git ~/public-jobs
cd ~/public-jobs
cp deploy/public-jobs-deploy.service deploy/public-jobs-deploy.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now public-jobs-deploy.timer
```
DB 비밀번호는 저장소에 넣지 않는다. `~/public-jobs/.env`에 따로 둔다 (gitignore 대상).

## 현재 구성과 한계
- Flask 앱과 PostgreSQL을 함께 배포한다. 앱은 `8080`, DB는 앱 컨테이너 내부에서만 접근한다.
- 새 DB는 `db/schema.sql`로 초기화한다. 앱 시작 후 첫 요청 시 기존 DB에 누락된 포인트 테이블/컬럼을 보완한다.
- 포인트는 시범용 원장이다. SMS 본인 확인, 가맹점별 인증 계정, 결제/정산 연동은 아직 없다.
- `ADMIN_PASSWORD`와 장기 `SECRET_KEY`를 `.env`에 설정하고, 공개 운영 전에는 HTTPS와 SMS 인증·가맹점 승인 절차를 검토한다.
