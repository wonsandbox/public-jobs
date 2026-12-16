"""public-jobs 공공아르바이트 앱 골격.

규칙 (프로토타입에서 검증 완료):
- 공공기관이 일자리를 직접 입력하거나 모아 등록한다.
- 주민은 하루 하나만 신청한다.
- 선착순이되, 아직 일하지 않은 사람(근무 이력 적은 사람) 우선 배정한다.
- 취소·불참 시 다음 대기자가 자동 승격한다.

실행: docker compose up -d  →  http://<서버>:8080
환경변수: DATABASE_URL (기본값은 compose의 db 서비스 기준)
"""
import hashlib
import hmac
import html
import os
from datetime import date
from functools import wraps

import psycopg
from flask import Flask, abort, redirect, render_template_string, request, session, url_for
from psycopg.rows import dict_row

app = Flask(__name__)
# 기관 화면 인증: .env의 ADMIN_PASSWORD로 로그인한다. 미설정이면 기관 화면을 닫는다(기본 거부).
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
app.secret_key = os.environ.get("SECRET_KEY") or hashlib.sha256(
    ("public-jobs:" + ADMIN_PASSWORD).encode()).hexdigest()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


def e(value):
    return html.escape(str(value if value is not None else ""))


def require_admin(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not ADMIN_PASSWORD:
            return page('<div class="card"><h2>기관 로그인 미설정</h2>'
                        '<p>서버 .env에 ADMIN_PASSWORD를 넣고 '
                        '<code>docker compose up -d</code> 로 다시 띄워 주세요.</p></div>'), 503
        if not session.get("admin"):
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://public_jobs:public_jobs@db:5432/public_jobs"
)


def db():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)



# ---------------------------------------------------------------- DB 자가 복구
# DB 볼륨이 스키마 없이 먼저 만들어졌어도 앱이 스스로 테이블을 갖춘다.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS institutions (
    id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'public', contact TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS jobs (
    id BIGSERIAL PRIMARY KEY,
    institution_id BIGINT NOT NULL REFERENCES institutions(id),
    title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
    place TEXT NOT NULL DEFAULT '', latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION, work_date DATE NOT NULL,
    start_time TIME NOT NULL, end_time TIME NOT NULL,
    capacity INT NOT NULL CHECK (capacity > 0),
    pay_krw INT NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'direct',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS residents (
    id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE, village TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS applications (
    id BIGSERIAL PRIMARY KEY,
    job_id BIGINT NOT NULL REFERENCES jobs(id),
    resident_id BIGINT NOT NULL REFERENCES residents(id),
    work_date DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, resident_id));
CREATE UNIQUE INDEX IF NOT EXISTS one_confirmed_per_day
    ON applications (resident_id, work_date) WHERE status = 'confirmed';
CREATE INDEX IF NOT EXISTS applications_job_status
    ON applications (job_id, status, applied_at);
CREATE INDEX IF NOT EXISTS jobs_date_status ON jobs (work_date, status);
"""

_schema_ready = False


@app.before_request
def ensure_schema():
    global _schema_ready
    if _schema_ready or request.path == "/healthz":
        return None
    with db() as conn, conn.cursor() as cur:
        cur.execute(SCHEMA_SQL)
        conn.commit()
    _schema_ready = True
    return None


@app.errorhandler(psycopg.Error)
def db_error(err):
    # 비밀번호 등 접속 정보는 노출하지 않고 오류 종류만 보여준다.
    return (
        "<h1>데이터베이스 연결 오류</h1>"
        f"<p>오류 종류: {type(err).__name__}</p>"
        "<p>서버에서 <code>docker compose logs app --tail=30</code> 으로 "
        "자세한 원인을 확인해 주세요.</p>",
        503,
    )


# ---------------------------------------------------------------- 배정 규칙
def rank_key(applicant):
    """안 한 사람 우선, 그다음 선착순."""
    return (applicant["worked_count"], applicant["applied_at"], applicant["id"])


def recompute_assignments(cur, job_id):
    """일자 하나의 확정/대기를 규칙대로 다시 정한다. (트랜잭션 안에서 호출)"""
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (job_id,))
    cur.execute("SELECT capacity, work_date, status FROM jobs WHERE id=%s FOR UPDATE", (job_id,))
    job = cur.fetchone()
    if not job:
        return
    cur.execute(
        """
        SELECT a.id, a.resident_id, a.applied_at,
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
    for a in applicants:
        if seats > 0 and not a["confirmed_elsewhere"]:
            new_status, seats = "confirmed", seats - 1
        else:
            new_status = "waiting"
        cur.execute("UPDATE applications SET status=%s WHERE id=%s", (new_status, a["id"]))


# ---------------------------------------------------------------- 화면 공통
BASE = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>공공아르바이트</title><style>
body{font-family:sans-serif;margin:0;background:#f4f6f8;color:#111;font-size:18px}
header{background:#14532d;color:#fff;padding:16px}header a{color:#fff;text-decoration:none}
main{max-width:760px;margin:0 auto;padding:16px}
.card{background:#fff;border-radius:14px;padding:18px;margin:14px 0;box-shadow:0 1px 4px #0002}
.big{display:block;width:100%;padding:18px;font-size:20px;font-weight:700;border:0;
 border-radius:12px;background:#16a34a;color:#fff;cursor:pointer;text-align:center}
.big.gray{background:#e5e7eb;color:#111}.big.red{background:#dc2626}
input,select,textarea{width:100%;padding:14px;font-size:18px;margin:6px 0 14px;
 border:1px solid #bbb;border-radius:10px;box-sizing:border-box}
label{font-weight:700}.muted{color:#555}.pay{font-size:22px;font-weight:800;color:#14532d}
.msg{background:#dcfce7;border-radius:10px;padding:14px;margin:14px 0}
.err{background:#fee2e2;border-radius:10px;padding:14px;margin:14px 0}
nav a{margin-right:16px;font-weight:700}
</style></head><body>
<header><a href="/"><b>공공아르바이트</b></a>
<nav><a href="/">일자리 보기</a><a href="/jobs/new">기관: 일자리 등록</a><a href="/admin">기관: 신청 현황</a></nav></header>
<main>{% if msg %}<div class="msg">{{msg}}</div>{% endif %}
{% if err %}<div class="err">{{err}}</div>{% endif %}{{ body|safe }}</main></body></html>"""


def page(body, msg=None, err=None):
    return render_template_string(BASE, body=body, msg=msg, err=err)


# ---------------------------------------------------------------- 기관 로그인
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        given = request.form.get("password", "")
        if ADMIN_PASSWORD and hmac.compare_digest(given, ADMIN_PASSWORD):
            session["admin"] = True
            nxt = request.args.get("next") or "/admin"
            return redirect(nxt if nxt.startswith("/") else "/admin")
        return page('<div class="card"><h2>기관 로그인</h2>'
                    '<p class="err">비밀번호가 맞지 않습니다.</p>'
                    '<form method="post"><label>기관 비밀번호</label>'
                    '<input type="password" name="password" required autofocus>'
                    '<button class="big">로그인</button></form></div>'), 401
    return page('<div class="card"><h2>기관 로그인</h2>'
                '<form method="post"><label>기관 비밀번호</label>'
                '<input type="password" name="password" required autofocus>'
                '<button class="big">로그인</button></form></div>')


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


# ---------------------------------------------------------------- 주민 화면
@app.get("/")
def index():
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT j.*, i.name AS institution_name,
                      (SELECT COUNT(*) FROM applications a
                        WHERE a.job_id=j.id AND a.status='confirmed') AS confirmed_count
                 FROM jobs j JOIN institutions i ON i.id=j.institution_id
                WHERE j.status='open' AND j.work_date >= CURRENT_DATE
                ORDER BY j.work_date, j.start_time"""
        )
        jobs = cur.fetchall()
    if not jobs:
        body = '<div class="card">아직 등록된 일자리가 없습니다.<br>기관에서 첫 일자리를 등록해 주세요.</div>'
    else:
        body = "".join(
            f"""<div class="card"><h2>{e(j['title'])}</h2>
            <p>{e(j['institution_name'])} · {e(j['place'])}</p>
            <p>{j['work_date']} {str(j['start_time'])[:5]}~{str(j['end_time'])[:5]}
               · 모집 {j['capacity']}명 (확정 {j['confirmed_count']}명)</p>
            <p class="pay">{j['pay_krw']:,}원</p><p class="muted">{e(j['description'])}</p>
            <form method="post" action="/jobs/{j['id']}/apply">
              <label>이름</label><input name="name" required>
              <label>휴대폰 번호</label><input name="phone" required inputmode="tel">
              <label>거주 읍면동</label><input name="village">
              <button class="big">이 일자리 신청하기</button></form></div>"""
            for j in jobs
        )
    return page(body, msg=request.args.get("msg"), err=request.args.get("err"))


@app.post("/jobs/<int:job_id>/apply")
def apply_job(job_id):
    name = request.form.get("name", "").strip()
    phone = request.form.get("phone", "").strip()
    village = request.form.get("village", "").strip()
    if not name or not phone:
        return redirect(url_for("index", err="이름과 휴대폰 번호를 입력해 주세요."))
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT work_date, status FROM jobs WHERE id=%s", (job_id,))
        job = cur.fetchone()
        if not job or job["status"] != "open":
            return redirect(url_for("index", err="모집이 마감된 일자리입니다."))
        cur.execute(
            """INSERT INTO residents(name, phone, village) VALUES(%s,%s,%s)
               ON CONFLICT(phone) DO UPDATE SET name=EXCLUDED.name, village=EXCLUDED.village
               RETURNING id""",
            (name, phone, village),
        )
        resident_id = cur.fetchone()["id"]
        # 하루 하나: 같은 날 다른 일자리에 이미 신청했으면 막는다
        cur.execute(
            """SELECT 1 FROM applications WHERE resident_id=%s AND work_date=%s
                 AND status IN ('confirmed','waiting') AND job_id<>%s""",
            (resident_id, job["work_date"], job_id),
        )
        if cur.fetchone():
            return redirect(url_for("index", err="그날은 이미 다른 일자리를 신청하셨습니다. 하루 하나만 가능합니다."))
        cur.execute(
            """INSERT INTO applications(job_id, resident_id, work_date)
               VALUES(%s,%s,%s)
               ON CONFLICT(job_id, resident_id)
               DO UPDATE SET status='waiting', applied_at=now()
               RETURNING id""",
            (job_id, resident_id, job["work_date"]),
        )
        application_id = cur.fetchone()["id"]
        recompute_assignments(cur, job_id)
        cur.execute("SELECT status FROM applications WHERE id=%s", (application_id,))
        status = cur.fetchone()["status"]
        conn.commit()
    msg = "신청이 확정됐습니다." if status == "confirmed" else "대기 신청됐습니다. 자리가 나면 자동으로 확정됩니다."
    return redirect(url_for("index", msg=msg))


@app.post("/applications/<int:application_id>/cancel")
@require_admin
def cancel_application(application_id):
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE applications SET status='cancelled' WHERE id=%s RETURNING job_id",
            (application_id,),
        )
        row = cur.fetchone()
        if row:
            recompute_assignments(cur, row["job_id"])  # 다음 대기자 자동 승격
        conn.commit()
    return redirect(url_for("admin", msg="취소했고, 다음 대기자가 있으면 자동 승격했습니다."))


# ---------------------------------------------------------------- 기관 화면
@app.get("/jobs/new")
@require_admin
def new_job():
    body = f"""<div class="card"><h2>일자리 등록 (기관)</h2>
    <form method="post" action="/jobs">
    <label>기관 이름</label><input name="institution" required>
    <label>일자리 제목</label><input name="title" required>
    <label>설명</label><textarea name="description"></textarea>
    <label>장소</label><input name="place">
    <label>근무 날짜</label><input type="date" name="work_date" value="{date.today()}" required>
    <label>시작 시간</label><input type="time" name="start_time" value="09:00" required>
    <label>종료 시간</label><input type="time" name="end_time" value="13:00" required>
    <label>모집 인원</label><input type="number" name="capacity" value="1" min="1" required>
    <label>일당 (원)</label><input type="number" name="pay_krw" value="60000" min="0">
    <label>등록 방식</label><select name="source">
      <option value="direct">기관 직접 입력</option>
      <option value="gathered">모아온 공고 등록</option></select>
    <button class="big">일자리 등록하기</button></form></div>"""
    return page(body)


@app.post("/jobs")
@require_admin
def create_job():
    f = request.form
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO institutions(name) VALUES(%s) RETURNING id",
            (f["institution"].strip(),),
        )
        institution_id = cur.fetchone()["id"]
        cur.execute(
            """INSERT INTO jobs(institution_id,title,description,place,work_date,
                   start_time,end_time,capacity,pay_krw,source)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                institution_id, f["title"].strip(), f.get("description", ""),
                f.get("place", ""), f["work_date"], f["start_time"], f["end_time"],
                int(f["capacity"]), int(f.get("pay_krw") or 0), f.get("source", "direct"),
            ),
        )
        conn.commit()
    return redirect(url_for("index", msg="일자리가 등록됐습니다."))


@app.get("/admin")
@require_admin
def admin():
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT j.*, i.name AS institution_name FROM jobs j
                 JOIN institutions i ON i.id=j.institution_id
                ORDER BY j.work_date DESC, j.id DESC LIMIT 50"""
        )
        jobs = cur.fetchall()
        sections = []
        for j in jobs:
            cur.execute(
                """SELECT a.id, a.status, a.applied_at, r.name, r.phone, r.village,
                          (SELECT COUNT(*) FROM applications h
                            WHERE h.resident_id=r.id AND h.job_id<>a.job_id
                              AND h.status IN ('confirmed','done')) AS worked_count
                     FROM applications a JOIN residents r ON r.id=a.resident_id
                    WHERE a.job_id=%s AND a.status IN ('confirmed','waiting','done','absent')
                    ORDER BY worked_count, a.applied_at""",
                (j["id"],),
            )
            rows = "".join(
                f"""<p>{'✅ 확정' if a['status']=='confirmed' else a['status']}
                {e(a['name'])} ({e(a['village'])}) · 근무 이력 {a['worked_count']}회
                <form method="post" action="/applications/{a['id']}/cancel" style="display:inline">
                <button>취소</button></form>
                <form method="post" action="/applications/{a['id']}/done" style="display:inline">
                <button>근무 완료</button></form>
                <form method="post" action="/applications/{a['id']}/absent" style="display:inline">
                <button>불참</button></form></p>"""
                for a in cur.fetchall()
            ) or '<p class="muted">신청자가 없습니다.</p>'
            sections.append(
                f"""<div class="card"><h2>{e(j['title'])}</h2>
                <p>{e(j['institution_name'])} · {j['work_date']} · 모집 {j['capacity']}명 · {j['status']}</p>
                {rows}
                <form method="post" action="/jobs/{j['id']}/toggle">
                <button class="big gray">{'모집 다시 열기' if j['status']!='open' else '모집 마감하기'}</button>
                </form></div>"""
            )
    return page("".join(sections) or '<div class="card">등록된 일자리가 없습니다.</div>',
                msg=request.args.get("msg"))


@app.post("/applications/<int:application_id>/<action>")
@require_admin
def application_action(application_id, action):
    if action not in ("done", "absent"):
        abort(404)
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE applications SET status=%s WHERE id=%s RETURNING job_id",
            (action, application_id),
        )
        row = cur.fetchone()
        if row and action == "absent":
            recompute_assignments(cur, row["job_id"])  # 불참 시 다음 대기자 승격
        conn.commit()
    return redirect(url_for("admin", msg="기록했습니다."))


@app.post("/jobs/<int:job_id>/toggle")
@require_admin
def toggle_job(job_id):
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE jobs SET status=CASE WHEN status='open' THEN 'closed' ELSE 'open' END
                WHERE id=%s""",
            (job_id,),
        )
        recompute_assignments(cur, job_id)
        conn.commit()
    return redirect(url_for("admin"))


@app.get("/healthz")
def healthz():
    try:
        with db() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.execute(
                "SELECT COUNT(*) AS n FROM information_schema.tables "
                "WHERE table_schema='public' AND table_name IN "
                "('institutions','jobs','residents','applications')"
            )
            tables = cur.fetchone()["n"]
    except psycopg.Error as err:
        return {"ok": False, "db": "error", "error": type(err).__name__}, 503
    return {"ok": tables == 4, "db": "connected", "tables": tables}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
