# public-jobs 연동 구조

작성: 2026-12-16, wonsandbox

## 역할 분담
- **GitHub (이 저장소)**: 코드의 중심. 앱 수정과 버전 관리는 여기서 한다.
- **Google Drive `wonsandbox-ideas`**: 문서·자료·사진 보관.
- **VS Code + Antigravity/Copilot**: 의장님의 개발 자리.
- **Muse**: 설계·검토·자동화 지휘, 일정과 기록.
- **won-server (라즈베리파이 5) · n8n**: 공고 수집, 알림 같은 자동화 실행. 프린터도 여기.
- **wideastore (노트북 서버) · Dify**: 주민 문의 응대 에이전트, 에이전트 검증.
- **Cloudflare**: 공개 경로 (n8n.wonsandbox.com, dify.wonsandbox.com).
- **Tailscale**: 비공개 관리 경로 (SSH, 원격 인쇄).

## 서비스 순서
1. 로컬/개인 서버에서 개발과 실증 (지금 단계)
2. won-server 또는 wideastore 중 서비스 서버 결정, push하면 자동 배포
3. n8n 공고 수집·알림, Dify 문의 에이전트 연동
4. 안정화 후 구글 클라우드로 이전해 주민에게 공개

## 핵심 규칙 (프로토타입에서 검증 완료)
- 공공기관이 일자리를 모으거나 직접 입력한다.
- 주민은 하루 하나만 신청한다.
- 선착순이되, 아직 일하지 않은 사람에게 우선순위를 준다.
- 취소·불참 시 다음 대기자가 자동 승격한다.

## DB
`db/schema.sql` 참고. PostgreSQL 기준이며, 하루 하나 제약은
부분 유니크 인덱스로 DB가 직접 강제한다.
