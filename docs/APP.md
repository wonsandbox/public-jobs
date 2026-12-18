# public-jobs 앱 구조 및 화면 안내

## 보는 방법 (won-server 설치 후)
- 같은 네트워크/Tailscale: `http://won-server:8080`
- 상태 확인: `http://won-server:8080/healthz`
- PWA 매니페스트: `http://won-server:8080/manifest.webmanifest`

## 화면
- `/` 구직자 홈: 우버 스타일 전체 지도 + 3단계 드래그 하단 시트, 직종별 카테고리, 거리·시급·일당 필터/정렬, 찜하기, 일자리별 문의(Q&A), 원터치 신청
- `/my-jobs` 내 근무(활동): 당일 출근 4자리 코드 체크인·퇴근 체크아웃, 대기 순번 확인 및 자진 신청 취소(대기자 자동 승격), 찜한 일자리, 완료 근무 후기/별점, 전자 근무 확인서 인쇄
- `/notifications` 알림 센터: 배정 확정, 대기 자동 승격, 출근 체크인, 포인트 정산, 칭찬 배지, 문의 답변 실시간 알림
- `/wallet` 구직자 지갑: 누적 일당·사이버 포인트 카드, 가맹점 QR 사용, 지역 기부, 포인트 원장
- `/account` 내 계정: 출근 신뢰도 점수, 기관 칭찬 배지, 보유 자격·선호 직종·자기소개 관리
- `/account/register`, `/account/login` 구직자 계정 관리
- `/jobs/new`, `/jobs/<id>/edit`, `/admin` 기관 파트너 허브: KPI 현황, 지도 클릭 좌표 지정, PDF·한글·오피스 문서·이미지·CSV·TXT 첨부(파일당 10MB, 최대 5개), 공고 복사 등록, 현장 출근코드 확인, 신청자 우선순위 관리, 일괄 근무 완료·포인트 지급, 칭찬 배지 부여, 문의 답변, CSV 명단 다운로드
- 구직자는 일자리 상세에서 기관이 등록한 첨부파일을 로그인 없이 내려받을 수 있으며, 파일은 공고와 함께 PostgreSQL에 저장된다.
- `/admin/wallet` 기관: 기부처/가맹점 등록 및 활성 토글, QR 사용 승인

## 규칙 구현 위치
- `app/services.py`의 `recompute_assignments`: 안 한 사람 우선 → 선착순, 정원만큼 확정, 나머지는 대기. 승격 시 자동 알림 생성.
- 하루 하나: 신청 시 같은 날 다른 신청 차단 + DB 부분 유니크 인덱스(`db/schema.sql`).
- 취소·불참 시 `recompute_assignments` 재실행으로 다음 대기자 자동 승격.
- 근무 완료 시 일자리별 설정 포인트를 지갑 원장에 한 번만 적립.
- 다중 워커 환경(gunicorn)에서도 `pg_advisory_xact_lock`을 통해 첫 요청 시 안전하게 스키마 마이그레이션 수행.

## 배포
GitHub에 push하면 `deploy/deploy.sh`가 pull 후 `docker compose up -d --build`로 자동 반영합니다.
앱은 컨테이너 내부 `8000` 포트에서 `gunicorn`으로 실행되며 호스트 `8080` 포트로 연결됩니다.
