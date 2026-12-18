"""Shared domain logic, constants, formatting, and assignment rules."""
import secrets
from datetime import datetime, time, timedelta

JINJU_CENTER = (35.1800, 128.1070)

CATEGORIES = [
    {"key": "general", "label": "일반·공공", "short": "일반"},
    {"key": "environment", "label": "환경·청소", "short": "환경"},
    {"key": "admin", "label": "행정·사무", "short": "행정"},
    {"key": "event", "label": "행사·안내", "short": "행사"},
    {"key": "care", "label": "돌봄·복지", "short": "돌봄"},
    {"key": "farm", "label": "농촌·현장", "short": "농촌"},
    {"key": "safety", "label": "안전·교통", "short": "안전"},
]
CATEGORY_MAP = {c["key"]: c for c in CATEGORIES}

ENDORSEMENT_BADGES = [
    "시간 엄수",
    "성실 근무",
    "친절한 소통",
    "빠른 적응",
    "책임감 최고",
]

STATUS_LABELS = {
    "confirmed": "배정 확정",
    "waiting": "대기 중",
    "done": "근무 완료",
    "absent": "불참",
    "cancelled": "취소됨",
    "open": "모집 중",
    "closed": "모집 마감",
}


def category_label(key):
    return CATEGORY_MAP.get(key or "general", CATEGORY_MAP["general"])["label"]


def generate_checkin_code():
    return f"{secrets.randbelow(9000) + 1000}"


def job_latlng(job):
    """Return map marker coordinates, scattering around Jinju center if omitted."""
    lat, lng = job.get("latitude"), job.get("longitude")
    if lat is not None and lng is not None:
        return float(lat), float(lng)
    jid = int(job["id"])
    return (
        JINJU_CENTER[0] + ((jid * 37) % 41 - 20) / 1000.0,
        JINJU_CENTER[1] + ((jid * 53) % 61 - 30) / 1000.0,
    )


def calc_duration_hours(start_time, end_time):
    """Compute shift length in hours between start_time and end_time."""
    if isinstance(start_time, str):
        start_time = time.fromisoformat(start_time[:5])
    if isinstance(end_time, str):
        end_time = time.fromisoformat(end_time[:5])
    base = datetime(2026, 1, 1)
    dt_start = datetime.combine(base.date(), start_time)
    dt_end = datetime.combine(base.date(), end_time)
    if dt_end <= dt_start:
        dt_end += timedelta(days=1)
    hours = (dt_end - dt_start).total_seconds() / 3600.0
    return round(max(0.5, hours), 1)


def calc_hourly_wage(pay_krw, start_time, end_time):
    hours = calc_duration_hours(start_time, end_time)
    if not pay_krw or hours <= 0:
        return 0
    return int(round(pay_krw / hours))


def format_pay_pin(pay_krw):
    if not pay_krw:
        return "봉사·P"
    if pay_krw >= 10000:
        man = pay_krw / 10000.0
        if man.is_integer():
            return f"{int(man)}만원"
        return f"{man:.1f}만"
    return f"{pay_krw:,}원"


def rank_key(applicant):
    """Priority: fewest past shifts first, then earlier application time."""
    return (applicant["worked_count"], applicant["applied_at"], applicant["id"])


def create_notification(cur, resident_id, kind, title, body="", link_url=""):
    cur.execute(
        """INSERT INTO notifications (resident_id, kind, title, body, link_url)
           VALUES (%s, %s, %s, %s, %s)""",
        (resident_id, kind, title, body, link_url),
    )


def recompute_assignments(cur, job_id):
    """Re-evaluate confirmed vs waiting applicants for a job inside a transaction."""
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (job_id,))
    cur.execute(
        "SELECT id, title, capacity, work_date, status FROM jobs WHERE id=%s FOR UPDATE",
        (job_id,),
    )
    job = cur.fetchone()
    if not job:
        return []

    cur.execute(
        """
        SELECT a.id, a.resident_id, a.status AS old_status, a.applied_at,
               (SELECT COUNT(*) FROM applications h
                 WHERE h.resident_id = a.resident_id
                   AND h.job_id <> a.job_id
                   AND h.status IN ('confirmed', 'done')) AS worked_count,
               EXISTS (SELECT 1 FROM applications o
                        WHERE o.resident_id = a.resident_id
                          AND o.job_id <> a.job_id
                          AND o.work_date = a.work_date
                          AND o.status = 'confirmed') AS confirmed_elsewhere
          FROM applications a
         WHERE a.job_id = %s AND a.status IN ('confirmed', 'waiting')
        """,
        (job_id,),
    )
    applicants = sorted(cur.fetchall(), key=rank_key)
    seats = job["capacity"] if job["status"] == "open" else 0
    promoted_residents = []
    for a in applicants:
        if seats > 0 and not a["confirmed_elsewhere"]:
            new_status, seats = "confirmed", seats - 1
        else:
            new_status = "waiting"
        if new_status != a["old_status"]:
            cur.execute(
                "UPDATE applications SET status=%s, updated_at=now() WHERE id=%s",
                (new_status, a["id"]),
            )
            if a["old_status"] == "waiting" and new_status == "confirmed":
                promoted_residents.append(a["resident_id"])
                create_notification(
                    cur,
                    a["resident_id"],
                    "promoted",
                    f"배정 확정: {job['title']}",
                    f"{job['work_date']} 근무 대기에서 확정으로 자동 승격되었습니다. 당일 출근 체크인을 진행해 주세요.",
                    "/my-jobs",
                )
    return promoted_residents


def wallet_balance(cur, resident_id):
    cur.execute(
        "SELECT COALESCE(SUM(points_delta), 0) AS balance FROM wallet_entries WHERE resident_id=%s",
        (resident_id,),
    )
    return cur.fetchone()["balance"]


def complete_application_and_reward(cur, application_id):
    """Mark a confirmed application done and grant work_reward once."""
    cur.execute(
        """UPDATE applications
              SET status='done',
                  checked_out_at=COALESCE(checked_out_at, now()),
                  updated_at=now()
            WHERE id=%s AND status='confirmed'
            RETURNING job_id, resident_id""",
        (application_id,),
    )
    row = cur.fetchone()
    if not row:
        return None
    cur.execute("SELECT title, reward_points, pay_krw FROM jobs WHERE id=%s", (row["job_id"],))
    job = cur.fetchone()
    points = job["reward_points"] if job else 0
    if points > 0:
        cur.execute(
            """INSERT INTO wallet_entries(
                   resident_id, points_delta, entry_type, description, application_id)
               VALUES(%s,%s,'work_reward',%s,%s)
               ON CONFLICT(application_id) WHERE entry_type='work_reward' DO NOTHING""",
            (row["resident_id"], points, f"{job['title']} 근무 완료 보상", application_id),
        )
    create_notification(
        cur,
        row["resident_id"],
        "reward",
        f"근무 완료 정산: {job['title']}",
        f"일당 {job['pay_krw']:,}원 확인 및 {points:,}P가 지갑에 지급되었습니다. 근무 후기도 남겨보세요!",
        "/my-jobs?tab=history",
    )
    return {"job_id": row["job_id"], "resident_id": row["resident_id"], "points": points}


def get_resident_summary(cur, resident_id):
    """Aggregate worker profile stats, attendance rate, monthly earnings, and unread notifications."""
    cur.execute(
        """SELECT
               COUNT(*) FILTER (WHERE a.status IN ('confirmed', 'done')) AS active_or_done,
               COUNT(*) FILTER (WHERE a.status = 'done') AS done_count,
               COUNT(*) FILTER (WHERE a.status = 'absent') AS absent_count,
               COALESCE(SUM(j.pay_krw) FILTER (WHERE a.status = 'done'), 0) AS total_pay_krw,
               COALESCE(SUM(j.pay_krw) FILTER (
                   WHERE a.status = 'done'
                     AND date_trunc('month', a.work_date) = date_trunc('month', CURRENT_DATE)
               ), 0) AS month_pay_krw,
               COALESCE(SUM(
                   EXTRACT(EPOCH FROM (
                       CASE WHEN j.end_time <= j.start_time
                            THEN (j.end_time - j.start_time) + interval '24 hours'
                            ELSE (j.end_time - j.start_time) END
                   )) / 3600.0
               ) FILTER (WHERE a.status = 'done'), 0) AS total_hours,
               COALESCE(SUM(
                   EXTRACT(EPOCH FROM (
                       CASE WHEN j.end_time <= j.start_time
                            THEN (j.end_time - j.start_time) + interval '24 hours'
                            ELSE (j.end_time - j.start_time) END
                   )) / 3600.0
               ) FILTER (
                   WHERE a.status = 'done'
                     AND date_trunc('month', a.work_date) = date_trunc('month', CURRENT_DATE)
               ), 0) AS month_hours
             FROM applications a
             JOIN jobs j ON j.id = a.job_id
            WHERE a.resident_id = %s""",
        (resident_id,),
    )
    stats = cur.fetchone()
    done_cnt = stats["done_count"] or 0
    absent_cnt = stats["absent_count"] or 0
    total_finished = done_cnt + absent_cnt
    attendance_rate = int(round((done_cnt / total_finished) * 100)) if total_finished > 0 else 100

    cur.execute(
        "SELECT COUNT(*) AS cnt FROM notifications WHERE resident_id=%s AND is_read=FALSE",
        (resident_id,),
    )
    unread_count = cur.fetchone()["cnt"]

    cur.execute(
        """SELECT badge, COUNT(*) AS cnt
             FROM resident_endorsements
            WHERE resident_id=%s
            GROUP BY badge
            ORDER BY cnt DESC, badge""",
        (resident_id,),
    )
    endorsements = cur.fetchall()

    return {
        "worked_count": stats["active_or_done"] or 0,
        "done_count": done_cnt,
        "absent_count": absent_cnt,
        "attendance_rate": attendance_rate,
        "total_pay_krw": int(stats["total_pay_krw"] or 0),
        "month_pay_krw": int(stats["month_pay_krw"] or 0),
        "total_hours": round(float(stats["total_hours"] or 0), 1),
        "month_hours": round(float(stats["month_hours"] or 0), 1),
        "unread_notifications": unread_count,
        "endorsements": endorsements,
    }
