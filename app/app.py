"""public-jobs 공공아르바이트 앱 (우버 디자인 시스템 UI).

폰·PC 모두 구동: 지도 중심 + 카드 목록 + 하단 시트, 큰 버튼, 큰 글씨.


규칙 (프로토타입에서 검증 완료):
- 공공기관이 일자리를 직접 입력하거나 모아 등록한다.
- 주민은 하루 하나만 신청한다.
- 선착순이되, 아직 일하지 않은 사람(근무 이력 적은 사람) 우선 배정한다.
- 취소·불참 시 다음 대기자가 자동 승격한다.

실행: docker compose up -d  →  http://<서버>:8080
환경변수: DATABASE_URL (기본값은 compose의 db 서비스 기준), VWORLD_API_KEY (.env, 브이월드 배경지도용; 없으면 OpenStreetMap)
"""
import hashlib
import hmac
import json
import html
import os
import secrets
from datetime import date
from functools import wraps

import psycopg
import qrcode
from qrcode.image.svg import SvgPathImage
from flask import Flask, Response, abort, redirect, render_template_string, request, session, url_for
from psycopg.rows import dict_row
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
# 기관 화면 인증: .env의 ADMIN_PASSWORD로 로그인한다. 미설정이면 기관 화면을 닫는다(기본 거부).
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
# 브이월드 배경지도: .env의 VWORLD_API_KEY를 읽는다. 키를 코드/저장소에 넣지 않는다.
VWORLD_API_KEY = os.environ.get("VWORLD_API_KEY", "").strip()
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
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


def require_resident(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("resident_id"):
            return redirect(url_for("resident_login", next=request.full_path))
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
    password_hash TEXT,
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
ALTER TABLE residents ADD COLUMN IF NOT EXISTS password_hash TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reward_points INT NOT NULL DEFAULT 1000
    CHECK (reward_points >= 0);
CREATE TABLE IF NOT EXISTS donation_causes (
    id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '', active BOOLEAN NOT NULL DEFAULT TRUE);
CREATE TABLE IF NOT EXISTS merchants (
    id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    place TEXT NOT NULL DEFAULT '', active BOOLEAN NOT NULL DEFAULT TRUE);
CREATE TABLE IF NOT EXISTS redemptions (
    id BIGSERIAL PRIMARY KEY,
    resident_id BIGINT NOT NULL REFERENCES residents(id),
    merchant_id BIGINT NOT NULL REFERENCES merchants(id),
    points INT NOT NULL CHECK (points > 0),
    token_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at TIMESTAMPTZ);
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
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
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
# 우버 디자인 시스템(Base): 지도 60~80% + 하단 시트(16px 모서리, 그랩 핸들),
# 검정/흰색 단색, 회색 입력칸, 차량 옵션 같은 일자리 행, 하단 전체 너비 검정 버튼.
# 폰에서는 지도 전체 화면 위에 시트가 올라오고, PC에서는 왼쪽 시트 + 오른쪽 지도.
BASE = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#000000">
<title>공공아르바이트</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css">
<style>
/* 우버 디자인 시스템(Base) 토큰: 검정/흰색 단색, 회색 램프, 기능색만 최소 사용 */
:root{--black:#000;--white:#fff;--gray50:#F6F6F6;--gray100:#EEEEEE;--gray200:#E5E5E5;
 --gray300:#CBCBCB;--gray600:#5E5E5E;--blue:#276EF1}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{font-family:"Uber Move","Uber Move Text",-apple-system,"Segoe UI","Malgun Gothic",sans-serif;
 margin:0;background:var(--white);color:var(--black);font-size:17px;line-height:1.45}
a{color:inherit}
/* 지도 위에 떠 있는 둥근 버튼 (우버 앱 방식) */
header.top{position:fixed;top:0;left:0;right:0;z-index:50;display:flex;align-items:center;
 gap:8px;padding:14px 16px;pointer-events:none}
header.top>*{pointer-events:auto}
.logo{font-weight:700;font-size:19px;letter-spacing:-.4px;text-decoration:none;white-space:nowrap;
 background:var(--white);border-radius:999px;padding:11px 18px;box-shadow:0 2px 10px #00000026}
.logo span{font-weight:500;color:var(--gray600);font-size:14px;margin-left:6px}
nav.topnav{margin-left:auto;display:flex;gap:8px}
nav.topnav a{background:var(--white);color:var(--black);text-decoration:none;font-weight:500;
 font-size:15px;min-height:44px;padding:10px 16px;border-radius:999px;
 box-shadow:0 2px 10px #00000026;display:inline-flex;align-items:center}
nav.topnav a:active{background:var(--gray100)}
main.plain{max-width:640px;margin:0 auto;padding:92px 24px 48px}
.card{background:var(--white);padding:8px 0;margin:0}
.card h2{margin:8px 0 20px;font-size:30px;font-weight:700;letter-spacing:-.8px}
/* 하단 전체 너비 검정 버튼 */
.big{display:flex;align-items:center;justify-content:center;width:100%;min-height:56px;
 padding:14px 20px;font-size:18px;font-weight:700;border:0;border-radius:8px;
 background:var(--black);color:var(--white);cursor:pointer;text-align:center;text-decoration:none}
.big:active{background:#333}
.big.gray{background:var(--gray100);color:var(--black)}
.big.gray:active{background:var(--gray200)}
.big.red{background:#C81E1E}
/* 회색 입력칸 (테두리 없는 회색 웰) */
input,select,textarea{width:100%;min-height:56px;padding:14px 16px;font-size:17px;font-family:inherit;
 margin:6px 0 18px;border:0;border-radius:8px;background:#F3F3F3;color:var(--black)}
textarea{min-height:96px;resize:vertical}
input:focus,select:focus,textarea:focus{outline:2px solid var(--black);outline-offset:-2px}
label{font-weight:500;font-size:15px;color:var(--gray600)}
.muted{color:var(--gray600);font-size:15px}
.pay{font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.3px}
.msg,.err{position:fixed;top:74px;left:16px;right:16px;z-index:60;border-radius:8px;
 padding:14px 16px;font-weight:500;font-size:16px;background:var(--black);color:var(--white)}
.err{background:#C81E1E}
button.small{min-height:40px;padding:8px 14px;border:0;border-radius:999px;
 background:var(--gray100);font-size:15px;font-weight:500;cursor:pointer;margin:2px;font-family:inherit}
button.small:active{background:var(--gray200)}
/* ---- 주민 화면: 지도(60~80%) + 하단 시트 ---- */
.shell{position:relative;height:100dvh;overflow:hidden}
.mapwrap{position:absolute;inset:0;background:#EDEDED}
.mapwrap svg.bg{position:absolute;inset:0;width:100%;height:100%}
.pin{position:absolute;transform:translate(-50%,-100%);z-index:3;border:0;cursor:pointer;
 background:var(--black);color:var(--white);font-weight:700;font-size:15px;font-family:inherit;
 border-radius:999px;padding:9px 14px;min-height:44px;box-shadow:0 4px 12px #00000040;
 white-space:nowrap;font-variant-numeric:tabular-nums}
.pin::after{content:"";position:absolute;left:50%;bottom:-7px;transform:translateX(-50%);
 border:5px solid transparent;border-top:8px solid var(--black);border-bottom:0}
.pin.sel{background:var(--white);color:var(--black);box-shadow:0 0 0 2px var(--black),0 4px 12px #00000040}
.pin.sel::after{border-top-color:var(--black)}
.me{position:absolute;left:50%;top:34%;width:20px;height:20px;border-radius:50%;
 background:var(--blue);border:4px solid var(--white);box-shadow:0 0 0 12px #276EF126;z-index:2}
.maplabel{position:absolute;z-index:2;color:#8A8A8A;font-weight:500;font-size:14px}
/* 실제 지도(Leaflet + 밝은 회색 타일): 우버처럼 단색에 가깝게 */
#map{position:absolute;inset:0;z-index:1;background:#EDEDED;font-family:inherit}
.leaflet-tile-pane{filter:grayscale(1) contrast(.94) brightness(1.04)}
.leaflet-container{outline:none}
.leaflet-control-attribution{font-size:10px;background:#ffffffCC;color:#5E5E5E}
body.map-ready .mapwrap>.pin,body.map-ready .mapwrap>.me,body.map-ready .mapwrap>.maplabel{display:none}
.mappin{background:var(--black);color:var(--white);font-weight:700;font-size:15px;
 border-radius:999px;padding:9px 14px;min-height:44px;box-shadow:0 4px 12px #00000040;
 white-space:nowrap;font-variant-numeric:tabular-nums;display:flex;align-items:center;justify-content:center;position:relative}
.mappin::after{content:"";position:absolute;left:50%;bottom:-7px;transform:translateX(-50%);
 border:5px solid transparent;border-top:8px solid var(--black);border-bottom:0}
.mappin.sel{background:var(--white);color:var(--black);box-shadow:0 0 0 2px var(--black),0 4px 12px #00000040}
@media (max-width:860px){.leaflet-bottom{margin-bottom:42dvh}}
/* 하단 시트: 16px 둥근 모서리 + 그랩 핸들 */
.panel{position:absolute;left:0;right:0;bottom:0;z-index:5;background:var(--white);
 border-radius:16px 16px 0 0;box-shadow:0 -2px 16px #0000001F;
 height:42dvh;display:flex;flex-direction:column;padding:0 20px}
.grab{flex:none;width:36px;height:4px;border-radius:999px;background:#E2E2E2;margin:10px auto 14px}
.panel h1{flex:none;font-size:28px;font-weight:700;line-height:1.2;letter-spacing:-.8px;margin:0 0 14px}
.searchbar{flex:none;display:flex;align-items:center;gap:14px;background:#F3F3F3;
 border-radius:8px;padding:0 16px;min-height:56px;margin-bottom:12px}
.searchbar .glyph{display:flex;flex-direction:column;align-items:center;gap:3px;flex:none}
.searchbar .glyph .dot{width:9px;height:9px;border-radius:50%;background:var(--black)}
.searchbar .glyph .line{width:2px;height:12px;background:var(--gray300)}
.searchbar .glyph .sq{width:9px;height:9px;background:var(--black)}
.searchbar input{border:0;background:transparent;margin:0;padding:0;min-height:56px;font-size:18px}
.searchbar input:focus{outline:none}
.chips{flex:none;display:flex;gap:8px;overflow-x:auto;padding:0 0 12px;scrollbar-width:none}
.chips::-webkit-scrollbar{display:none}
.chip{flex:none;min-height:40px;padding:8px 16px;border-radius:999px;border:0;
 background:var(--gray100);font-size:15px;font-weight:500;cursor:pointer;font-family:inherit}
.chip.on{background:var(--black);color:var(--white)}
#list{flex:1;overflow-y:auto;padding-bottom:calc(16px + env(safe-area-inset-bottom))}
/* 차량 옵션 같은 일자리 행 */
.job{display:flex;align-items:center;gap:16px;width:100%;min-height:84px;text-align:left;
 background:var(--white);cursor:pointer;border:2px solid transparent;border-radius:12px;
 padding:12px 10px;margin:0;font:inherit;color:var(--black)}
.job+.job{box-shadow:inset 0 1px 0 var(--gray100)}
.job.sel{border-color:var(--black);box-shadow:none}
.job .thumb{flex:none;width:68px;height:52px;border-radius:8px;background:var(--gray50);
 display:flex;align-items:center;justify-content:center}
.job .mid{flex:1;min-width:0}
.job .t{display:block;font-size:18px;font-weight:700;letter-spacing:-.4px;
 white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.job .s{display:block;color:var(--gray600);font-size:15px;margin-top:2px;
 white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.job .right{text-align:right;flex:none}
.job .right .pay{display:block;font-size:18px}
.job .right .per{display:block;color:var(--gray600);font-size:14px;margin-top:2px}
.job .seat{color:var(--black);font-weight:500}
.job .seat.full{color:var(--gray600)}
/* 상세 하단 시트 */
.sheet{position:absolute;left:0;right:0;bottom:0;z-index:6;background:var(--white);
 border-radius:16px 16px 0 0;box-shadow:0 -2px 16px #0000001F;padding:0 20px;
 max-height:88dvh;overflow-y:auto;display:none}
.sheet.open{display:block}
.sheet h2{margin:0 48px 4px 0;font-size:26px;font-weight:700;letter-spacing:-.7px}
.sheet .close{position:absolute;top:16px;right:16px;width:44px;height:44px;border:0;
 border-radius:50%;background:var(--gray100);font-size:20px;cursor:pointer;color:var(--black)}
.sheet .close:active{background:var(--gray200)}
.sheet .meta{color:var(--gray600);margin:4px 0;font-size:16px}
.sheet .payrow{display:flex;justify-content:space-between;align-items:center;
 border-top:1px solid var(--gray100);border-bottom:1px solid var(--gray100);
 padding:14px 0;margin:16px 0}
.sheet .payrow .pay{font-size:20px}
.sheet form .big{position:sticky;bottom:0;margin:8px 0 calc(16px + env(safe-area-inset-bottom));
 box-shadow:0 -8px 16px var(--white)}
.empty{padding:28px 8px;text-align:center;color:var(--gray600)}
.empty b{color:var(--black);font-size:18px}
.plain .card{padding:18px 0;border-bottom:1px solid var(--gray100)}
.eyebrow{margin:0 0 6px;color:var(--gray600);font-size:13px;font-weight:700;
 text-transform:uppercase;letter-spacing:.08em}
.wallet-head{background:var(--gray50);padding:22px!important;border:0!important;border-radius:12px}
.wallet-head h2{margin-bottom:4px}
.balance{font-size:42px;font-weight:700;letter-spacing:-1.5px;margin:6px 0}
.balance small{font-size:21px;letter-spacing:0}
.wallet-row{display:flex;align-items:center;justify-content:space-between;gap:14px;
 padding:14px 0;border-bottom:1px solid var(--gray100)}
.wallet-row:last-child{border-bottom:0}
.wallet-row small{display:block;color:var(--gray600);font-size:13px;margin-top:3px}
.wallet-row strong{font-size:17px;white-space:nowrap;font-variant-numeric:tabular-nums}
.positive{color:#147D48}.negative{color:#5E5E5E}
.voucher{background:var(--gray50);border-radius:12px;padding:20px!important}
.voucher img{display:block;width:220px;height:220px;margin:16px auto;background:#fff;padding:10px}
.small-link{display:inline-block;padding:10px 14px;border-radius:999px;background:var(--gray100);
 text-decoration:none;font-weight:600}
.merchant-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px;margin-top:16px}
.merchant-grid a{display:flex;flex-direction:column;align-items:center;gap:5px;padding:12px;
 background:var(--gray50);border-radius:10px;text-decoration:none;text-align:center}
.merchant-grid img{width:88px;height:88px;background:white}
.merchant-grid small{color:var(--gray600)}
.mini-qr{width:72px;height:72px;background:#fff}
/* PC: 왼쪽 시트 패널 + 오른쪽 지도 (지도 약 70%) */
@media (min-width:861px){
 .panel{left:16px;right:auto;bottom:16px;top:84px;width:400px;height:auto;
  border-radius:16px;box-shadow:0 4px 24px #00000026}
 .sheet{left:16px;right:auto;bottom:16px;width:400px;border-radius:16px;
  max-height:calc(100dvh - 100px);box-shadow:0 4px 24px #00000026}
 .msg,.err{left:auto;right:16px;width:400px}
}
@media (max-width:860px){
 .logo{font-size:17px;padding:10px 14px}.logo span{display:none}
 nav.topnav{gap:5px;max-width:66vw;overflow-x:auto;scrollbar-width:none}
 nav.topnav::-webkit-scrollbar{display:none}
 nav.topnav a{font-size:13px;padding:9px 10px;white-space:nowrap}
 .panel h1{font-size:25px}
}
</style></head><body>
<header class="top"><a class="logo" href="/">공공아르바이트<span>wonsandbox</span></a>
<nav class="topnav">
  {% if session.get('resident_id') %}<a href="/wallet">내 지갑</a>
  <a href="/account/logout">나가기</a>
  {% else %}<a href="/account/login">구직자 로그인</a>{% endif %}
  {% if session.get('admin') %}<a href="/jobs/new">일자리 등록</a><a href="/admin">기관 관리</a><a href="/admin/wallet">포인트 관리</a>
  {% else %}<a href="/login">기관 로그인</a>{% endif %}
</nav></header>
{% if msg %}<div class="msg">{{msg}}</div>{% endif %}
{% if err %}<div class="err">{{err}}</div>{% endif %}
{{ body|safe }}
{{ script|safe }}
</body></html>"""


def page(body, msg=None, err=None, script=""):
    if not body.lstrip().startswith('<div class="shell"'):
        body = '<main class="plain">' + body + "</main>"
    return render_template_string(BASE, body=body, msg=msg, err=err, script=script)



# ---------------------------------------------------------------- 기관 로그인
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        given = request.form.get("password", "")
        if ADMIN_PASSWORD and hmac.compare_digest(given, ADMIN_PASSWORD):
            session.clear()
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


@app.route("/account/register", methods=["GET", "POST"])
def resident_register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        village = request.form.get("village", "").strip()
        password = request.form.get("password", "")
        if not name or not phone or len(password) < 8:
            return page(
                '<div class="card"><h2>구직자 계정 만들기</h2>'
                '<p class="err">이름과 휴대폰 번호를 입력하고, 비밀번호는 8자 이상으로 설정해 주세요.</p>'
                + resident_register_form(name, phone, village) + '</div>'
            ), 400
        with db() as conn, conn.cursor() as cur:
            cur.execute("SELECT id, name, password_hash FROM residents WHERE phone=%s FOR UPDATE",
                        (phone,))
            resident = cur.fetchone()
            if resident and resident["password_hash"]:
                return page(
                    '<div class="card"><h2>구직자 계정 만들기</h2>'
                    '<p class="err">이미 등록된 번호입니다. 로그인해 주세요.</p>'
                    + resident_register_form(name, phone, village) + '</div>'
                ), 409
            if resident and resident["name"] != name:
                return page(
                    '<div class="card"><h2>계정 확인</h2>'
                    '<p class="err">기존 신청 기록과 이름이 일치하지 않습니다. 기관에 문의해 주세요.</p></div>'
                ), 409
            if resident:
                resident_id = resident["id"]
                cur.execute(
                    "UPDATE residents SET village=%s, password_hash=%s WHERE id=%s",
                    (village, generate_password_hash(password), resident_id),
                )
            else:
                cur.execute(
                    """INSERT INTO residents(name, phone, village, password_hash)
                       VALUES(%s,%s,%s,%s) RETURNING id""",
                    (name, phone, village, generate_password_hash(password)),
                )
                resident_id = cur.fetchone()["id"]
            conn.commit()
        session.clear()
        session["resident_id"] = resident_id
        return redirect(url_for("wallet"))
    return page('<div class="card"><h2>구직자 계정 만들기</h2>' +
                resident_register_form() + '</div>')


def resident_register_form(name="", phone="", village=""):
    return f"""<form method="post">
      <label>이름</label><input name="name" value="{e(name)}" required autocomplete="name">
      <label>휴대폰 번호</label><input name="phone" value="{e(phone)}" required inputmode="tel"
        autocomplete="tel" placeholder="010-0000-0000">
      <label>거주 읍면동 (선택)</label><input name="village" value="{e(village)}" autocomplete="address-level3">
      <label>비밀번호 (8자 이상)</label><input type="password" name="password" minlength="8" required
        autocomplete="new-password">
      <button class="big">계정 만들기</button>
    </form><p class="muted">시범 운영용 계정입니다. 공개 서비스 전 휴대폰 본인 확인 연동이 필요합니다.</p>
    <p><a href="/account/login">이미 계정이 있나요? 로그인</a></p>"""


@app.route("/account/login", methods=["GET", "POST"])
def resident_login():
    if request.method == "POST":
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        with db() as conn, conn.cursor() as cur:
            cur.execute("SELECT id, password_hash FROM residents WHERE phone=%s", (phone,))
            resident = cur.fetchone()
        if resident and resident["password_hash"] and check_password_hash(
                resident["password_hash"], password):
            session.clear()
            session["resident_id"] = resident["id"]
            nxt = request.args.get("next") or url_for("wallet")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("wallet"))
        return page(
            '<div class="card"><h2>구직자 로그인</h2>'
            '<p class="err">휴대폰 번호 또는 비밀번호를 확인해 주세요.</p>'
            + resident_login_form(phone) + '</div>'
        ), 401
    return page('<div class="card"><h2>구직자 로그인</h2>' +
                resident_login_form() + '</div>')


def resident_login_form(phone=""):
    return f"""<form method="post">
      <label>휴대폰 번호</label><input name="phone" value="{e(phone)}" required inputmode="tel"
        autocomplete="tel">
      <label>비밀번호</label><input type="password" name="password" required autocomplete="current-password">
      <button class="big">로그인</button>
    </form><p><a href="/account/register">처음 이용하시나요? 계정 만들기</a></p>"""


@app.get("/account/logout")
def resident_logout():
    session.pop("resident_id", None)
    return redirect(url_for("index"))


# ---------------------------------------------------------------- 주민 화면
MAP_BG = """
<svg class="bg" viewBox="0 0 800 600" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
<rect width="800" height="600" fill="#EDEDED"/>
<path d="M-40 470 C180 400 260 520 470 450 C640 395 720 470 850 420 L850 640 L-40 640 Z" fill="#D8E4EC"/>
<g fill="#E2E8DD"><rect x="90" y="40" width="120" height="80" rx="10"/>
<rect x="560" y="130" width="150" height="95" rx="10"/>
<rect x="150" y="360" width="130" height="75" rx="10"/>
<rect x="600" y="350" width="120" height="70" rx="10"/></g>
<g stroke="#FFFFFF" stroke-width="20" stroke-linecap="round">
<path d="M60 -20 L240 620"/><path d="M-20 170 L820 90"/><path d="M-20 330 L820 300"/>
<path d="M430 -20 L520 620"/><path d="M680 -20 L610 620"/><path d="M120 620 L760 -20"/></g>
<g stroke="#F2E3B3" stroke-width="8" stroke-linecap="round">
<path d="M-20 255 L820 205"/><path d="M330 -20 L300 620"/></g>
</svg>
<div class="maplabel" style="left:6%;bottom:9%">진양호</div>
<div class="maplabel" style="right:8%;top:12%">진주시</div>
<div class="me" title="내 위치"></div>
"""


def pin_pos(job):
    """지도 핀 위치(%). 좌표가 있으면 진주 일대 기준으로, 없으면 id로 흩뿌린다."""
    lat, lng = job.get("latitude"), job.get("longitude")
    if lat and lng:
        x = min(92, max(8, (lng - 128.02) / 0.12 * 100))
        y = min(82, max(10, (35.24 - lat) / 0.14 * 100))
        return round(x), round(y)
    return 14 + (job["id"] * 37) % 72, 14 + (job["id"] * 53) % 52


JINJU_CENTER = (35.1800, 128.1070)


def job_latlng(job):
    """실제 지도 핀 좌표. 기관이 넣은 좌표가 있으면 그대로, 없으면 진주 중심 부근에 흩뿌린다."""
    lat, lng = job.get("latitude"), job.get("longitude")
    if lat and lng:
        return float(lat), float(lng)
    return (JINJU_CENTER[0] + ((job["id"] * 37) % 41 - 20) / 1000,
            JINJU_CENTER[1] + ((job["id"] * 53) % 61 - 30) / 1000)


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
    today = date.today().isoformat()
    cards, pins, sheets, map_jobs = [], [], [], []
    for j in jobs:
        left = j["capacity"] - j["confirmed_count"]
        when = f"{j['work_date']} {str(j['start_time'])[:5]}~{str(j['end_time'])[:5]}"
        seat = (f'<span class="seat">{left}자리 남음</span>' if left > 0
                else '<span class="seat full">대기 신청 가능</span>')
        icon = ('<svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="#000" '
                'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                '<rect x="3" y="7.5" width="18" height="12" rx="2"/>'
                '<path d="M9 7.5V6a3 3 0 0 1 3-3v0a3 3 0 0 1 3 3v1.5"/>'
                '<path d="M3 13h18"/></svg>')
        cards.append(
            f"""<button type="button" class="job" data-job="{j['id']}"
              data-date="{j['work_date']}" data-text="{e(j['title'])} {e(j['place'])} {e(j['institution_name'])}">
              <span class="thumb">{icon}</span>
              <span class="mid"><span class="t">{e(j['title'])}</span>
              <span class="s">{e(j['institution_name'])} · {e(j['place'])}</span>
              <span class="s">{when} · {seat}</span></span>
              <span class="right"><span class="pay">{j['pay_krw']:,}원</span>
              <span class="per">일당 · {j['reward_points']:,}P</span></span></button>"""
        )
        x, y = pin_pos(j)
        mlat, mlng = job_latlng(j)
        map_jobs.append({"id": j["id"], "lat": mlat, "lng": mlng,
                         "label": f'{j["pay_krw"] // 10000}만원'})
        pins.append(
            f'<button type="button" class="pin" data-job="{j["id"]}" '
            f'style="left:{x}%;top:{y}%">{j["pay_krw"] // 10000}만원</button>'
        )
        sheets.append(
            f"""<section class="sheet" id="sheet-{j['id']}" aria-label="일자리 상세">
              <div class="grab"></div>
              <button type="button" class="close" data-close aria-label="닫기">×</button>
              <h2>{e(j['title'])}</h2>
              <p class="meta">{e(j['institution_name'])} · {e(j['place'])}</p>
              <p class="meta">{when} · 모집 {j['capacity']}명 (확정 {j['confirmed_count']}명)</p>
              <p class="meta">{e(j['description'])}</p>
              <div class="payrow"><span>일당 · 사이버머니</span>
                <span class="pay">{j['pay_krw']:,}원 · {j['reward_points']:,}P</span></div>
              <p class="muted">하루 하나만 신청할 수 있고, 아직 일하지 않은 분이 먼저 배정됩니다.</p>
              {f'<form method="post" action="/jobs/{j["id"]}/apply"><button class="big">이 일자리 신청하기</button></form>' if session.get("resident_id") else '<a class="big" href="/account/login">로그인 후 신청하기</a>'}
              </section>"""
        )
    listing = "".join(cards) or (
        '<div class="empty"><b>아직 등록된 일자리가 없습니다.</b><br>'
        '기관에서 첫 일자리를 등록해 주세요.</div>'
    )
    body = f"""<div class="shell">
      <section class="mapwrap" aria-label="일자리 지도">{MAP_BG}<div id="map"></div>{"".join(pins)}</section>
      <section class="panel">
        <div class="grab"></div>
        <h1>오늘, 어디서 일하시겠어요?</h1>
        <div class="searchbar"><span class="glyph"><span class="dot"></span>
          <span class="line"></span><span class="sq"></span></span>
          <input id="q" type="search" placeholder="일자리·장소 검색" aria-label="일자리 검색"></div>
        <div class="chips">
          <button type="button" class="chip on" data-filter="all">전체</button>
          <button type="button" class="chip" data-filter="today">오늘</button>
          <button type="button" class="chip" data-filter="later">내일 이후</button>
        </div>
        <div id="list">{listing}
        <p class="muted">일자리를 누르면 상세와 신청이 열립니다.
        하루 하나, 안 한 사람 우선으로 배정됩니다.</p></div>
      </section>
      {"".join(sheets)}
    </div>"""
    script = """<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"></script>
<script>
const today = "%s";
const MAP_JOBS = %s;
let map = null; const markers = {};
if (window.L) {
  map = L.map('map', {zoomControl:false, attributionControl:true})
         .setView([35.1800, 128.1070], 13);
  const TILE = %s;
  L.tileLayer(TILE.url, {maxZoom: 19, attribution: TILE.attribution}).addTo(map);
  const bounds = [];
  MAP_JOBS.forEach(j => {
    const icon = L.divIcon({className:'', html:'<div class="mappin" data-pin="' + j.id + '">' + j.label + '</div>',
                            iconSize:[76,44], iconAnchor:[38,51]});
    markers[j.id] = L.marker([j.lat, j.lng], {icon}).addTo(map)
                      .on('click', () => selectJob(j.id));
    bounds.push([j.lat, j.lng]);
  });
  if (bounds.length > 1) map.fitBounds(bounds, {padding:[60,60], maxZoom:14});
  else if (bounds.length === 1) map.setView(bounds[0], 14);
  document.body.classList.add('map-ready');
  if (navigator.geolocation) navigator.geolocation.getCurrentPosition(pos => {
    const p = [pos.coords.latitude, pos.coords.longitude];
    L.circleMarker(p, {radius:9, color:'#fff', weight:4, fillColor:'#276EF1', fillOpacity:1}).addTo(map);
    if (Math.abs(p[0]-35.18) < 0.35 && Math.abs(p[1]-128.107) < 0.45) map.panTo(p);
  }, () => {}, {timeout:5000});
}
function selectJob(id){
  document.querySelectorAll('.job,.pin').forEach(el =>
    el.classList.toggle('sel', el.dataset.job === String(id)));
  document.querySelectorAll('.sheet').forEach(el =>
    el.classList.toggle('open', el.id === 'sheet-' + id));
  document.querySelectorAll('.mappin').forEach(el =>
    el.classList.toggle('sel', el.dataset.pin === String(id)));
  if (map && markers[id]) map.panTo(markers[id].getLatLng());
}
document.querySelectorAll('[data-job]').forEach(el =>
  el.addEventListener('click', () => selectJob(el.dataset.job)));
document.querySelectorAll('[data-close]').forEach(el =>
  el.addEventListener('click', () => {
    document.querySelectorAll('.sheet.open,.job.sel,.pin.sel,.mappin.sel')
      .forEach(x => x.classList.remove('open','sel'));
  }));
const q = document.getElementById('q');
let filter = 'all';
function applyFilter(){
  const word = q.value.trim();
  document.querySelectorAll('.job').forEach(el => {
    const d = el.dataset.date;
    const byDate = filter === 'all' || (filter === 'today' ? d === today : d > today);
    const byWord = !word || el.dataset.text.includes(word);
    el.style.display = (byDate && byWord) ? '' : 'none';
  });
}
q.addEventListener('input', applyFilter);
document.querySelectorAll('.chip').forEach(chip =>
  chip.addEventListener('click', () => {
    document.querySelectorAll('.chip').forEach(c => c.classList.remove('on'));
    chip.classList.add('on'); filter = chip.dataset.filter; applyFilter();
  }));
</script>""" % (today, json.dumps(map_jobs, ensure_ascii=False),
        json.dumps({
            "url": (f"https://api.vworld.kr/req/wmts/1.0.0/{VWORLD_API_KEY}/Base/{{z}}/{{y}}/{{x}}.png"
                    if VWORLD_API_KEY else "https://tile.openstreetmap.org/{z}/{x}/{y}.png"),
            "attribution": ("공간정보 오픈플랫폼(브이월드)" if VWORLD_API_KEY
                            else '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'),
        }, ensure_ascii=False))
    return page(body, msg=request.args.get("msg"), err=request.args.get("err"), script=script)


@app.post("/jobs/<int:job_id>/apply")
@require_resident
def apply_job(job_id):
    resident_id = session.get("resident_id")
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT work_date, status FROM jobs WHERE id=%s", (job_id,))
        job = cur.fetchone()
        if not job or job["status"] != "open" or job["work_date"] < date.today():
            return redirect(url_for("index", err="모집이 마감된 일자리입니다."))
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


def wallet_balance(cur, resident_id):
    cur.execute("SELECT COALESCE(SUM(points_delta), 0) AS balance FROM wallet_entries WHERE resident_id=%s",
                (resident_id,))
    return cur.fetchone()["balance"]


@app.get("/wallet")
@require_resident
def wallet():
    resident_id = session["resident_id"]
    merchant_id = request.args.get("merchant_id", type=int)
    redemption_token = request.args.get("code", "")
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT name FROM residents WHERE id=%s", (resident_id,))
        resident = cur.fetchone()
        if not resident:
            session.pop("resident_id", None)
            return redirect(url_for("resident_login"))
        balance = wallet_balance(cur, resident_id)
        cur.execute("SELECT id, name, description FROM donation_causes WHERE active ORDER BY name")
        causes = cur.fetchall()
        cur.execute("SELECT id, name, place FROM merchants WHERE active ORDER BY name")
        merchants = cur.fetchall()
        cur.execute(
            """SELECT w.points_delta, w.entry_type, w.description, w.created_at,
                      r.id AS redemption_id,
                      r.status AS redemption_status
                 FROM wallet_entries w LEFT JOIN redemptions r ON r.id=w.redemption_id
                WHERE w.resident_id=%s ORDER BY w.created_at DESC LIMIT 30""",
            (resident_id,),
        )
        entries = cur.fetchall()
        redemption = None
        if redemption_token:
            cur.execute(
                """SELECT r.id, r.points, r.status, m.name AS merchant_name
                     FROM redemptions r JOIN merchants m ON m.id=r.merchant_id
                    WHERE r.resident_id=%s AND r.token_hash=%s""",
                (resident_id, hashlib.sha256(redemption_token.encode()).hexdigest()),
            )
            redemption = cur.fetchone()
    cause_options = "".join(
        f'<option value="{c["id"]}">{e(c["name"])} — {e(c["description"])}</option>'
        for c in causes
    ) or '<option value="">등록된 기부처가 없습니다</option>'
    merchant_options = "".join(
        f'<option value="{m["id"]}" {"selected" if m["id"] == merchant_id else ""}>'
        f'{e(m["name"])}{(" · " + e(m["place"])) if m["place"] else ""}</option>'
        for m in merchants
    ) or '<option value="">등록된 가맹점이 없습니다</option>'
    history = "".join(
        f"""<div class="wallet-row"><span><b>{e(w["description"])}</b>
        <small>{w["created_at"].strftime("%Y-%m-%d %H:%M")} · {e(w["entry_type"])}
        {(" · " + e(w["redemption_status"])) if w["redemption_status"] else ""}</small></span>
        <strong class="{"positive" if w["points_delta"] > 0 else "negative"}">
        {"+" if w["points_delta"] > 0 else ""}{w["points_delta"]:,}P</strong></div>"""
        + (f"""<form method="post" action="/wallet/redemptions/{w["redemption_id"]}/refresh">
        <button class="small">사용 QR 다시 열기</button></form>
        <form method="post" action="/wallet/redemptions/{w["redemption_id"]}/cancel">
        <button class="small">예약 취소</button></form>""" if w["redemption_status"] == "pending" else "")
        for w in entries
    ) or '<p class="muted">아직 적립·사용 내역이 없습니다.</p>'
    voucher = ""
    if redemption:
        claim_url = url_for("merchant_claim", token=redemption_token, _external=True)
        voucher_qr = (f'<img src="{url_for("redemption_qr", token=redemption_token)}" '
                      'alt="가맹점 확인용 QR 코드">') if redemption["status"] == "pending" else ""
        voucher_cancel = (
            "<form method='post' action='/wallet/redemptions/" + str(redemption["id"]) +
            "/cancel'><button class='small'>예약 취소 및 포인트 반환</button></form>"
            if redemption["status"] == "pending" else ""
        )
        voucher = f"""<section class="card voucher"><h2>가맹점 사용 QR</h2>
        <p>{e(redemption["merchant_name"])} · {redemption["points"]:,}P · {e(redemption["status"])}</p>
        {voucher_qr}
        <p class="muted">가맹점 담당자가 QR을 확인하면 사용이 완료됩니다. 아직 현금 결제 기능은 연결되지 않았습니다.</p>
        {voucher_cancel}
        <a class="small-link" href="{e(claim_url)}">확인 페이지 열기</a></section>"""
    body = f"""<section class="card wallet-head">
      <p class="eyebrow">구직자 지갑</p><h2>{e(resident["name"])}님</h2>
      <p class="balance">{balance:,}<small> P</small></p><p class="muted">근무 완료 후 지급되는 포인트입니다. 임금과 별도이며 현금이 아닙니다.</p>
    </section>
    {voucher}
    <section class="card"><h2>지역 가맹점에서 사용</h2>
      <p class="muted">포인트를 먼저 예약하고 QR을 발급합니다. 가맹점 확인 후 사용 완료됩니다.</p>
      <form method="post" action="/wallet/redeem">
        <label>가맹점</label><select name="merchant_id" required>{merchant_options}</select>
        <label>사용할 포인트</label><input type="number" name="points" min="1" max="{max(0, balance)}" required>
        <button class="big">사용 QR 만들기</button>
      </form>
      <div class="merchant-grid">{"".join(f'<a href="/wallet?merchant_id={m["id"]}"><img src="/merchants/{m["id"]}/qr.svg" alt=""><b>{e(m["name"])}</b><small>{e(m["place"])}</small></a>' for m in merchants)}</div>
    </section>
    <section class="card"><h2>지역에 기부하기</h2>
      <form method="post" action="/wallet/donate">
        <label>기부처</label><select name="cause_id" required>{cause_options}</select>
        <label>기부 포인트</label><input type="number" name="points" min="1" max="{max(0, balance)}" required>
        <button class="big gray">포인트 기부하기</button>
      </form>
    </section>
    <section class="card"><h2>포인트 내역</h2>{history}</section>"""
    return page(body, msg=request.args.get("msg"), err=request.args.get("err"))


@app.post("/wallet/donate")
@require_resident
def donate_points():
    cause_id = request.form.get("cause_id", type=int)
    points = request.form.get("points", type=int)
    resident_id = session["resident_id"]
    if not cause_id or not points or points < 1:
        return redirect(url_for("wallet", err="기부처와 1포인트 이상의 금액을 선택해 주세요."))
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM residents WHERE id=%s FOR UPDATE", (resident_id,))
        if not cur.fetchone():
            return redirect(url_for("resident_login"))
        balance = wallet_balance(cur, resident_id)
        cur.execute("SELECT name FROM donation_causes WHERE id=%s AND active", (cause_id,))
        cause = cur.fetchone()
        if not cause or points > balance:
            return redirect(url_for("wallet", err="기부처 또는 포인트 잔액을 확인해 주세요."))
        cur.execute(
            """INSERT INTO wallet_entries(resident_id, points_delta, entry_type, description, cause_id)
               VALUES(%s,%s,'donation',%s,%s)""",
            (resident_id, -points, f"{cause['name']} 기부", cause_id),
        )
        conn.commit()
    return redirect(url_for("wallet", msg=f"{points:,}P를 기부했습니다."))


@app.post("/wallet/redeem")
@require_resident
def redeem_points():
    merchant_id = request.form.get("merchant_id", type=int)
    points = request.form.get("points", type=int)
    resident_id = session["resident_id"]
    if not merchant_id or not points or points < 1:
        return redirect(url_for("wallet", err="가맹점과 1포인트 이상의 금액을 선택해 주세요."))
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM residents WHERE id=%s FOR UPDATE", (resident_id,))
        if not cur.fetchone():
            return redirect(url_for("resident_login"))
        balance = wallet_balance(cur, resident_id)
        cur.execute("SELECT name FROM merchants WHERE id=%s AND active", (merchant_id,))
        merchant = cur.fetchone()
        if not merchant or points > balance:
            return redirect(url_for("wallet", err="가맹점 또는 포인트 잔액을 확인해 주세요."))
        cur.execute(
            """INSERT INTO redemptions(resident_id, merchant_id, points, token_hash)
               VALUES(%s,%s,%s,%s) RETURNING id""",
            (resident_id, merchant_id, points, token_hash),
        )
        redemption_id = cur.fetchone()["id"]
        cur.execute(
            """INSERT INTO wallet_entries(resident_id, points_delta, entry_type, description, redemption_id)
               VALUES(%s,%s,'merchant_redemption',%s,%s)""",
            (resident_id, -points, f"{merchant['name']} 가맹점 사용 예약", redemption_id),
        )
        conn.commit()
    return redirect(url_for("wallet", code=token, msg="사용 QR을 발급했습니다."))


@app.post("/wallet/redemptions/<int:redemption_id>/cancel")
@require_resident
def cancel_redemption(redemption_id):
    resident_id = session["resident_id"]
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM residents WHERE id=%s FOR UPDATE", (resident_id,))
        if not cur.fetchone():
            return redirect(url_for("resident_login"))
        cur.execute(
            """UPDATE redemptions SET status='cancelled'
                WHERE id=%s AND resident_id=%s AND status='pending'
                RETURNING points, merchant_id""",
            (redemption_id, resident_id),
        )
        redemption = cur.fetchone()
        if not redemption:
            return redirect(url_for("wallet", err="이미 처리됐거나 찾을 수 없는 예약입니다."))
        cur.execute("SELECT name FROM merchants WHERE id=%s", (redemption["merchant_id"],))
        merchant_name = cur.fetchone()["name"]
        cur.execute(
            """INSERT INTO wallet_entries(
                   resident_id, points_delta, entry_type, description, redemption_id)
               VALUES(%s,%s,'refund',%s,%s)
               ON CONFLICT(redemption_id) WHERE entry_type='refund' DO NOTHING""",
            (resident_id, redemption["points"], f"{merchant_name} 사용 예약 취소 반환", redemption_id),
        )
        conn.commit()
    return redirect(url_for("wallet", msg="예약을 취소하고 포인트를 반환했습니다."))


@app.post("/wallet/redemptions/<int:redemption_id>/refresh")
@require_resident
def refresh_redemption_qr(redemption_id):
    resident_id = session["resident_id"]
    token = secrets.token_urlsafe(32)
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE redemptions SET token_hash=%s
                WHERE id=%s AND resident_id=%s AND status='pending'
                RETURNING id""",
            (hashlib.sha256(token.encode()).hexdigest(), redemption_id, resident_id),
        )
        if not cur.fetchone():
            return redirect(url_for("wallet", err="다시 발급할 수 없는 QR입니다."))
        conn.commit()
    return redirect(url_for("wallet", code=token, msg="새 사용 QR을 발급했습니다. 이전 QR은 무효화됐습니다."))


def qr_response(data):
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=6, border=2)
    code.add_data(data)
    code.make(fit=True)
    image = code.make_image(image_factory=SvgPathImage)
    return Response(image.to_string(), mimetype="image/svg+xml")


@app.get("/merchants/<int:merchant_id>/qr.svg")
def merchant_qr(merchant_id):
    with db() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM merchants WHERE id=%s AND active", (merchant_id,))
        if not cur.fetchone():
            abort(404)
    return qr_response(url_for("wallet", merchant_id=merchant_id, _external=True))


@app.get("/wallet/redemption/<token>.svg")
@require_resident
def redemption_qr(token):
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT id FROM redemptions
                WHERE resident_id=%s AND token_hash=%s AND status='pending'""",
            (session["resident_id"], token_hash),
        )
        if not cur.fetchone():
            abort(404)
    return qr_response(url_for("merchant_claim", token=token, _external=True))


@app.get("/admin/wallet")
@require_admin
def admin_wallet():
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT r.id, r.points, r.created_at, m.name AS merchant_name,
                      u.name AS resident_name, r.status
                 FROM redemptions r JOIN merchants m ON m.id=r.merchant_id
                 JOIN residents u ON u.id=r.resident_id
                WHERE r.status='pending' ORDER BY r.created_at"""
        )
        pending = cur.fetchall()
        cur.execute("SELECT id, name, place FROM merchants ORDER BY name")
        merchants = cur.fetchall()
        cur.execute("SELECT id, name, description FROM donation_causes ORDER BY name")
        causes = cur.fetchall()
    redemption_rows = "".join(
        f"""<div class="wallet-row"><span><b>{e(r["merchant_name"])}</b>
        <small>{e(r["resident_name"])} · {r["points"]:,}P · {r["created_at"].strftime("%Y-%m-%d %H:%M")}</small></span>
        <form method="post" action="{url_for("admin_confirm_redemption", redemption_id=r["id"])}">
          <button class="small">가맹점 확인 완료</button></form></div>"""
        for r in pending
    ) or '<p class="muted">확인 대기 중인 사용 요청이 없습니다.</p>'
    merchant_rows = "".join(
        f"""<div class="wallet-row"><span><b>{e(m["name"])}</b><small>{e(m["place"])}</small></span>
        <img class="mini-qr" src="{url_for("merchant_qr", merchant_id=m["id"])}" alt="가맹점 QR"></div>"""
        for m in merchants
    ) or '<p class="muted">등록된 가맹점이 없습니다.</p>'
    cause_rows = "".join(
        f'<p>{e(c["name"])} <span class="muted">— {e(c["description"])}</span></p>'
        for c in causes
    ) or '<p class="muted">등록된 기부처가 없습니다.</p>'
    body = f"""<section class="card"><p class="eyebrow">관리자 전용</p><h2>포인트 사용 관리</h2>
      <p class="muted">QR 확인은 시범 운영 단계의 수동 승인입니다. 실제 정산·현금 결제와 연결되어 있지 않습니다.</p>
      {redemption_rows}</section>
    <section class="card"><h2>가맹점 등록</h2>{merchant_rows}
      <form method="post" action="/admin/merchants">
        <label>가맹점 이름</label><input name="name" required>
        <label>주소 또는 지역</label><input name="place">
        <button class="big">가맹점 추가</button>
      </form></section>
    <section class="card"><h2>기부처 등록</h2>{cause_rows}
      <form method="post" action="/admin/donation-causes">
        <label>기부처 이름</label><input name="name" required>
        <label>설명</label><input name="description">
        <button class="big gray">기부처 추가</button>
      </form></section>"""
    return page(body, msg=request.args.get("msg"), err=request.args.get("err"))


@app.post("/admin/merchants")
@require_admin
def create_merchant():
    name = request.form.get("name", "").strip()
    place = request.form.get("place", "").strip()
    if not name:
        return redirect(url_for("admin_wallet", err="가맹점 이름을 입력해 주세요."))
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO merchants(name, place) VALUES(%s,%s)
               ON CONFLICT(name) DO UPDATE SET place=EXCLUDED.place, active=TRUE""",
            (name, place),
        )
        conn.commit()
    return redirect(url_for("admin_wallet", msg="가맹점을 등록했습니다."))


@app.post("/admin/donation-causes")
@require_admin
def create_donation_cause():
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    if not name:
        return redirect(url_for("admin_wallet", err="기부처 이름을 입력해 주세요."))
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO donation_causes(name, description) VALUES(%s,%s)
               ON CONFLICT(name) DO UPDATE SET description=EXCLUDED.description, active=TRUE""",
            (name, description),
        )
        conn.commit()
    return redirect(url_for("admin_wallet", msg="기부처를 등록했습니다."))


@app.post("/admin/redemptions/<int:redemption_id>/confirm")
@require_admin
def admin_confirm_redemption(redemption_id):
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE redemptions SET status='confirmed', confirmed_at=now()
                WHERE id=%s AND status='pending' RETURNING id""",
            (redemption_id,),
        )
        if not cur.fetchone():
            return redirect(url_for("admin_wallet", err="이미 처리됐거나 찾을 수 없는 사용 요청입니다."))
        conn.commit()
    return redirect(url_for("admin_wallet", msg="가맹점 사용을 확인했습니다."))


@app.get("/merchant/claim/<token>")
@require_admin
def merchant_claim(token):
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT r.id, r.points, r.status, m.name AS merchant_name,
                      u.name AS resident_name
                 FROM redemptions r JOIN merchants m ON m.id=r.merchant_id
                 JOIN residents u ON u.id=r.resident_id
                WHERE r.token_hash=%s""",
            (token_hash,),
        )
        redemption = cur.fetchone()
    if not redemption:
        abort(404)
    body = f"""<section class="card"><p class="eyebrow">가맹점 QR 확인</p>
      <h2>{e(redemption["merchant_name"])}</h2>
      <p>{e(redemption["resident_name"])} · {redemption["points"]:,}P</p>
      <p>상태: <b>{e(redemption["status"])}</b></p>
      {"<form method='post'><button class='big'>사용 완료 확인</button></form>" if redemption["status"] == "pending" else ""}
    </section>"""
    return page(body)


@app.post("/merchant/claim/<token>")
@require_admin
def confirm_merchant_claim(token):
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE redemptions SET status='confirmed', confirmed_at=now()
                WHERE token_hash=%s AND status='pending' RETURNING id""",
            (token_hash,),
        )
        redemption = cur.fetchone()
        if not redemption:
            return redirect(url_for("admin_wallet", err="이미 처리됐거나 유효하지 않은 QR입니다."))
        conn.commit()
    return redirect(url_for("admin_wallet", msg="가맹점 사용을 확인했습니다."))


@app.post("/applications/<int:application_id>/cancel")
@require_admin
def cancel_application(application_id):
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE applications SET status='cancelled' WHERE id=%s
                 AND status IN ('confirmed','waiting') RETURNING job_id""",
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
    <label>지도 위도 (선택)</label><input name="latitude" inputmode="decimal" placeholder="예: 35.16">
    <label>지도 경도 (선택)</label><input name="longitude" inputmode="decimal" placeholder="예: 128.05">
    <label>근무 날짜</label><input type="date" name="work_date" value="{date.today()}" required>
    <label>시작 시간</label><input type="time" name="start_time" value="09:00" required>
    <label>종료 시간</label><input type="time" name="end_time" value="13:00" required>
    <label>모집 인원</label><input type="number" name="capacity" value="1" min="1" required>
    <label>일당 (원)</label><input type="number" name="pay_krw" value="60000" min="0">
    <label>근무 완료 포인트</label><input type="number" name="reward_points" value="1000" min="0">
    <p class="muted">현금 임금과 별도인 사이버머니이며, 근무 완료 확인 후 1회 지급됩니다.</p>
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
            """INSERT INTO jobs(institution_id,title,description,place,latitude,longitude,
                   work_date,start_time,end_time,capacity,pay_krw,reward_points,source)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                institution_id, f["title"].strip(), f.get("description", ""),
                f.get("place", ""),
                float(f["latitude"]) if f.get("latitude") else None,
                float(f["longitude"]) if f.get("longitude") else None,
                f["work_date"], f["start_time"], f["end_time"],
                int(f["capacity"]), int(f.get("pay_krw") or 0),
                int(f.get("reward_points") or 0), f.get("source", "direct"),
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
                f"""<p>{'확정' if a['status']=='confirmed' else a['status']}
                {e(a['name'])} ({e(a['village'])}) · 근무 이력 {a['worked_count']}회
                <form method="post" action="/applications/{a['id']}/cancel" style="display:inline">
                <button class="small">취소</button></form>
                <form method="post" action="/applications/{a['id']}/done" style="display:inline">
                <button class="small">근무 완료</button></form>
                <form method="post" action="/applications/{a['id']}/absent" style="display:inline">
                <button class="small">불참</button></form></p>"""
                for a in cur.fetchall()
            ) or '<p class="muted">신청자가 없습니다.</p>'
            sections.append(
                f"""<div class="card"><p class="eyebrow">기관 관리</p><h2>{e(j['title'])}</h2>
                <p>{e(j['institution_name'])} · {j['work_date']} · 모집 {j['capacity']}명 · {j['status']}</p>
                <p class="muted">일당 {j['pay_krw']:,}원 · 완료 보상 {j['reward_points']:,}P</p>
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
            """UPDATE applications SET status=%s WHERE id=%s AND status='confirmed'
               RETURNING job_id, resident_id""",
            (action, application_id),
        )
        row = cur.fetchone()
        if not row:
            return redirect(url_for("admin", err="확정 상태인 신청만 변경할 수 있습니다."))
        completed_points = 0
        if action == "absent":
            recompute_assignments(cur, row["job_id"])
        else:
            cur.execute("SELECT title, reward_points FROM jobs WHERE id=%s", (row["job_id"],))
            job = cur.fetchone()
            completed_points = job["reward_points"]
            if job["reward_points"] > 0:
                cur.execute(
                    """INSERT INTO wallet_entries(
                           resident_id, points_delta, entry_type, description, application_id)
                       VALUES(%s,%s,'work_reward',%s,%s)
                       ON CONFLICT(application_id) WHERE entry_type='work_reward' DO NOTHING""",
                    (row["resident_id"], job["reward_points"],
                     f"{job['title']} 근무 완료 보상", application_id),
                )
        conn.commit()
    message = (f"근무 완료로 기록하고 {completed_points:,}P를 지급했습니다."
               if action == "done" else "불참으로 기록했습니다.")
    return redirect(url_for("admin", msg=message))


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
