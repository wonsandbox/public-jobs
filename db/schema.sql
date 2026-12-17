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
    reward_points   INT  NOT NULL DEFAULT 1000 CHECK (reward_points >= 0),
    source          TEXT NOT NULL DEFAULT 'direct', -- direct(기관 직접입력) / gathered(수집)
    status          TEXT NOT NULL DEFAULT 'open',   -- open / closed / done / cancelled
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE residents (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    phone       TEXT NOT NULL UNIQUE,
    village     TEXT NOT NULL DEFAULT '',
    password_hash TEXT,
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

CREATE TABLE donation_causes (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    active      BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE merchants (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    place       TEXT NOT NULL DEFAULT '',
    active      BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE redemptions (
    id          BIGSERIAL PRIMARY KEY,
    resident_id BIGINT NOT NULL REFERENCES residents(id),
    merchant_id BIGINT NOT NULL REFERENCES merchants(id),
    points      INT NOT NULL CHECK (points > 0),
    token_hash  TEXT NOT NULL UNIQUE,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'confirmed', 'cancelled')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at TIMESTAMPTZ
);

CREATE TABLE wallet_entries (
    id              BIGSERIAL PRIMARY KEY,
    resident_id     BIGINT NOT NULL REFERENCES residents(id),
    points_delta    INT NOT NULL CHECK (points_delta <> 0),
    entry_type      TEXT NOT NULL
                    CHECK (entry_type IN ('work_reward', 'donation',
                                          'merchant_redemption', 'refund')),
    description     TEXT NOT NULL,
    application_id BIGINT REFERENCES applications(id),
    cause_id        BIGINT REFERENCES donation_causes(id),
    redemption_id   BIGINT REFERENCES redemptions(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX one_reward_per_application
    ON wallet_entries (application_id) WHERE entry_type = 'work_reward';
CREATE UNIQUE INDEX one_redemption_debit_per_redemption
    ON wallet_entries (redemption_id) WHERE entry_type = 'merchant_redemption';
CREATE UNIQUE INDEX one_refund_per_redemption
    ON wallet_entries (redemption_id) WHERE entry_type = 'refund';
CREATE INDEX wallet_entries_resident_created
    ON wallet_entries (resident_id, created_at DESC);
CREATE INDEX redemptions_status_created
    ON redemptions (status, created_at DESC);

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
