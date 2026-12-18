"""Database connection and idempotent schema migration helpers."""
import os
import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://public_jobs:public_jobs@db:5432/public_jobs"
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS institutions (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'public',
    contact TEXT,
    address TEXT NOT NULL DEFAULT '',
    verified BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS address TEXT NOT NULL DEFAULT '';
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS verified BOOLEAN NOT NULL DEFAULT TRUE;

CREATE TABLE IF NOT EXISTS jobs (
    id BIGSERIAL PRIMARY KEY,
    institution_id BIGINT NOT NULL REFERENCES institutions(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    place TEXT NOT NULL DEFAULT '',
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    work_date DATE NOT NULL,
    start_time TIME NOT NULL,
    end_time TIME NOT NULL,
    capacity INT NOT NULL CHECK (capacity > 0),
    pay_krw INT NOT NULL DEFAULT 0,
    reward_points INT NOT NULL DEFAULT 1000 CHECK (reward_points >= 0),
    category TEXT NOT NULL DEFAULT 'general',
    urgent BOOLEAN NOT NULL DEFAULT FALSE,
    beginner_friendly BOOLEAN NOT NULL DEFAULT TRUE,
    requirements TEXT NOT NULL DEFAULT '',
    checkin_code TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'direct',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reward_points INT NOT NULL DEFAULT 1000 CHECK (reward_points >= 0);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT 'general';
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS urgent BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS beginner_friendly BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS requirements TEXT NOT NULL DEFAULT '';
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS checkin_code TEXT NOT NULL DEFAULT '';
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
UPDATE jobs SET checkin_code = LPAD(((id * 7919) % 9000 + 1000)::text, 4, '0') WHERE checkin_code = '';

CREATE TABLE IF NOT EXISTS job_attachments (
    id BIGSERIAL PRIMARY KEY,
    job_id BIGINT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    data BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS job_attachments_job_idx ON job_attachments(job_id);

CREATE TABLE IF NOT EXISTS residents (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE,
    village TEXT NOT NULL DEFAULT '',
    password_hash TEXT,
    bio TEXT NOT NULL DEFAULT '',
    skills TEXT NOT NULL DEFAULT '',
    preferred_categories TEXT NOT NULL DEFAULT '',
    emergency_contact TEXT NOT NULL DEFAULT '',
    sms_opt_in BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE residents ADD COLUMN IF NOT EXISTS password_hash TEXT;
ALTER TABLE residents ADD COLUMN IF NOT EXISTS bio TEXT NOT NULL DEFAULT '';
ALTER TABLE residents ADD COLUMN IF NOT EXISTS skills TEXT NOT NULL DEFAULT '';
ALTER TABLE residents ADD COLUMN IF NOT EXISTS preferred_categories TEXT NOT NULL DEFAULT '';
ALTER TABLE residents ADD COLUMN IF NOT EXISTS emergency_contact TEXT NOT NULL DEFAULT '';
ALTER TABLE residents ADD COLUMN IF NOT EXISTS sms_opt_in BOOLEAN NOT NULL DEFAULT TRUE;

CREATE TABLE IF NOT EXISTS applications (
    id BIGSERIAL PRIMARY KEY,
    job_id BIGINT NOT NULL REFERENCES jobs(id),
    resident_id BIGINT NOT NULL REFERENCES residents(id),
    work_date DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    checked_in_at TIMESTAMPTZ,
    checked_out_at TIMESTAMPTZ,
    checkin_lat DOUBLE PRECISION,
    checkin_lng DOUBLE PRECISION,
    cancel_reason TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, resident_id)
);
ALTER TABLE applications ADD COLUMN IF NOT EXISTS checked_in_at TIMESTAMPTZ;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS checked_out_at TIMESTAMPTZ;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS checkin_lat DOUBLE PRECISION;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS checkin_lng DOUBLE PRECISION;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS cancel_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE applications ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE UNIQUE INDEX IF NOT EXISTS one_confirmed_per_day
    ON applications (resident_id, work_date) WHERE status = 'confirmed';
CREATE INDEX IF NOT EXISTS applications_job_status
    ON applications (job_id, status, applied_at);
CREATE INDEX IF NOT EXISTS applications_resident_date
    ON applications (resident_id, work_date DESC);
CREATE INDEX IF NOT EXISTS jobs_date_status ON jobs (work_date, status);

CREATE TABLE IF NOT EXISTS donation_causes (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS merchants (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    place TEXT NOT NULL DEFAULT '',
    active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS redemptions (
    id BIGSERIAL PRIMARY KEY,
    resident_id BIGINT NOT NULL REFERENCES residents(id),
    merchant_id BIGINT NOT NULL REFERENCES merchants(id),
    points INT NOT NULL CHECK (points > 0),
    token_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS wallet_entries (
    id BIGSERIAL PRIMARY KEY,
    resident_id BIGINT NOT NULL REFERENCES residents(id),
    points_delta INT NOT NULL CHECK (points_delta <> 0),
    entry_type TEXT NOT NULL
        CHECK (entry_type IN ('work_reward', 'donation', 'merchant_redemption', 'refund')),
    description TEXT NOT NULL,
    application_id BIGINT REFERENCES applications(id),
    cause_id BIGINT REFERENCES donation_causes(id),
    redemption_id BIGINT REFERENCES redemptions(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS one_reward_per_application
    ON wallet_entries(application_id) WHERE entry_type = 'work_reward';
CREATE UNIQUE INDEX IF NOT EXISTS one_redemption_debit_per_redemption
    ON wallet_entries(redemption_id) WHERE entry_type = 'merchant_redemption';
CREATE UNIQUE INDEX IF NOT EXISTS one_refund_per_redemption
    ON wallet_entries(redemption_id) WHERE entry_type = 'refund';
CREATE INDEX IF NOT EXISTS wallet_entries_resident_created
    ON wallet_entries(resident_id, created_at DESC);
CREATE INDEX IF NOT EXISTS redemptions_status_created
    ON redemptions(status, created_at DESC);

CREATE TABLE IF NOT EXISTS saved_jobs (
    id BIGSERIAL PRIMARY KEY,
    resident_id BIGINT NOT NULL REFERENCES residents(id) ON DELETE CASCADE,
    job_id BIGINT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (resident_id, job_id)
);

CREATE TABLE IF NOT EXISTS notifications (
    id BIGSERIAL PRIMARY KEY,
    resident_id BIGINT NOT NULL REFERENCES residents(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    link_url TEXT NOT NULL DEFAULT '',
    is_read BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notifications_resident_created
    ON notifications (resident_id, is_read, created_at DESC);

CREATE TABLE IF NOT EXISTS job_reviews (
    id BIGSERIAL PRIMARY KEY,
    job_id BIGINT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    application_id BIGINT NOT NULL UNIQUE REFERENCES applications(id) ON DELETE CASCADE,
    resident_id BIGINT NOT NULL REFERENCES residents(id) ON DELETE CASCADE,
    institution_id BIGINT NOT NULL REFERENCES institutions(id) ON DELETE CASCADE,
    rating INT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    tags TEXT NOT NULL DEFAULT '',
    comment TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS job_reviews_inst_idx ON job_reviews (institution_id, created_at DESC);

CREATE TABLE IF NOT EXISTS resident_endorsements (
    id BIGSERIAL PRIMARY KEY,
    resident_id BIGINT NOT NULL REFERENCES residents(id) ON DELETE CASCADE,
    application_id BIGINT NOT NULL UNIQUE REFERENCES applications(id) ON DELETE CASCADE,
    badge TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS job_inquiries (
    id BIGSERIAL PRIMARY KEY,
    job_id BIGINT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    resident_id BIGINT NOT NULL REFERENCES residents(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    answered_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS job_inquiries_job_idx ON job_inquiries (job_id, created_at DESC);
"""

_schema_ready = False


def get_db():
    """Open a new PostgreSQL connection with dict rows."""
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def ensure_schema():
    """Apply idempotent schema updates once per worker using an advisory lock."""
    global _schema_ready
    if _schema_ready:
        return
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(88421001)")
        cur.execute(SCHEMA_SQL)
        conn.commit()
    _schema_ready = True
