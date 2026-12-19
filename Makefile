# public-jobs 자주 쓰는 명령어 사전
# 사용법: make help

.PHONY: help deploy up down restart logs ps jobs check head

help: ## 명령어 목록 보기
	@grep -E '^[a-z]+:.*##' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*## "}{printf "  make %-8s %s\n", $$1, $$2}'

deploy: ## 최신 코드 받아서 재빌드 (won-server)
	git pull && docker compose up -d --build

up: ## 컨테이너 시작
	docker compose up -d

down: ## 컨테이너 중지
	docker compose down

restart: ## 앱만 재시작
	docker compose restart app

logs: ## 앱 로그 보기 (Ctrl+C로 종료)
	docker compose logs -f app

ps: ## 컨테이너 상태 확인
	docker compose ps

jobs: ## DB 일자리 목록 확인
	docker compose exec db psql -U public_jobs -d public_jobs -c "SELECT id, title, work_date, status FROM jobs ORDER BY id DESC LIMIT 10;"

check: ## 홈 화면 응답 확인
	curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8080/

head: ## 현재 커밋 확인
	git log --oneline -3
