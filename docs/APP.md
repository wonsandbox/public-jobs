# public-jobs 앱 골격

## 보는 방법 (won-server 설치 후)
- 같은 네트워크/Tailscale: `http://won-server:8080`
- 상태 확인: `http://won-server:8080/healthz`
- 아직 외부 공개 아님. 공개는 Cloudflare 연결 또는 구글 클라우드 이전 단계에서 한다.

## 화면
- `/` 주민: 일자리 카드 목록, 큰 신청 버튼
- `/jobs/new` 기관: 일자리 직접 입력/모아온 공고 등록
- `/admin` 기관: 신청 현황(안 한 사람 우선 순서), 취소·근무 완료·불참, 모집 마감/재개

## 규칙 구현 위치
- `app/app.py`의 `recompute_assignments`: 안 한 사람 우선 → 선착순, 정원만큼 확정, 나머지는 대기.
- 하루 하나: 신청 시 같은 날 다른 신청 차단 + DB 부분 유니크 인덱스(`db/schema.sql`).
- 취소·불참 시 `recompute_assignments` 재실행으로 다음 대기자 자동 승격.

## 배포
GitHub에 push하면 won-server 타이머가 1분 안에 pull 후 `docker compose up -d`로 반영한다.
앱 서비스는 compose의 `app`(호스트 8080 → 컨테이너 8000), DB는 기존 `db` 그대로다.
