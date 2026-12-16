-- public-jobs 초기 DB 구조 (PostgreSQL)
-- 규칙: 주민은 하루 하나만 신청, 선착순이되 일한 적 없는 사람 우선,
--       취소·불참 시 다음 대기자 자동 승격

CREATE TABLE institutions (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'public',   -- public / village / etc
    contact     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE jobs (
    id              BIGSERIAL PRIMARY KEY,
    institution_id  BIGINT NOT NULL REFERENCES institutions(id),
    title           TEXT NOT NULL,
    description     TEXT NOT NULL DEFAULT '',
    place           TEXT NOT NULL DEFAULT '',
    latitude        DOUBLE PRECISION,
    longitude       DOUBLE PRECISION,
    work_date       DATE NOT NULL,
    start_time      TIME NOT NULL,
    end_time        TIME NOT NULL,
    capacity        INT  NOT NULL CHECK (capacity > 0),
    pay_krw         INT  NOT NULL DEFAULT 0,
    source          TEXT NOT NULL DEFAULT 'direct', -- direct(기관 직접입력) / gathered(수집)
    status          TEXT NOT NULL DEFAULT 'open',   -- open / closed / done / cancelled
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE residents (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    phone       TEXT NOT NULL UNIQUE,
    village     TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE applications (
    id           BIGSERIAL PRIMARY KEY,
    job_id       BIGINT NOT NULL REFERENCES jobs(id),
    resident_id  BIGINT NOT NULL REFERENCES residents(id),
    work_date    DATE NOT NULL,  -- jobs.work_date 복사본 (하루 하나 제약용)
    status       TEXT NOT NULL DEFAULT 'waiting',
                 -- confirmed / waiting / cancelled / absent / done
    applied_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, resident_id)
);

-- 주민 한 명은 같은 날 확정 1건만 가질 수 있다
CREATE UNIQUE INDEX one_confirmed_per_day
    ON applications (resident_id, work_date)
    WHERE status = 'confirmed';

CREATE INDEX applications_job_status ON applications (job_id, status, applied_at);
CREATE INDEX jobs_date_status ON jobs (work_date, status);

-- 배정 순서: 일한 횟수 적은 사람 먼저, 그다음 신청 시각 순
-- (확정·완료 이력이 없는 주민이 최우선)
CREATE VIEW assignment_queue AS
SELECT a.*,
       (SELECT COUNT(*) FROM applications h
         WHERE h.resident_id = a.resident_id
           AND h.status IN ('confirmed', 'done')) AS worked_count
FROM applications a
WHERE a.status = 'waiting';
-- 사용: SELECT * FROM assignment_queue WHERE job_id = $1
--       ORDER BY worked_count ASC, applied_at ASC;
