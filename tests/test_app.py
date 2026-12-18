"""Unit and route/template rendering tests for public-jobs."""
import io
import os
import sys
import unittest
from datetime import date, datetime, time, timezone
from unittest.mock import patch

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

os.environ.setdefault("ADMIN_PASSWORD", "test-admin-pw")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-unit-tests")

import app as app_module  # noqa: E402
import services  # noqa: E402


class FakeCursor:
    """In-memory mock cursor tailored for route smoke tests and assignment logic."""

    def __init__(self, script=None):
        self.script = list(script or [])
        self.executed = []
        self._current_result = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.executed.append((" ".join(query.split()), params))
        if self.script:
            self._current_result = self.script.pop(0)
        else:
            self._current_result = None

    def fetchone(self):
        if isinstance(self._current_result, list):
            return self._current_result[0] if self._current_result else None
        return self._current_result

    def fetchall(self):
        if isinstance(self._current_result, list):
            return self._current_result
        return [] if self._current_result is None else [self._current_result]


class FakeConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True


class ServiceUnitTests(unittest.TestCase):
    def test_duration_and_hourly_wage(self):
        self.assertEqual(services.calc_duration_hours(time(9, 0), time(13, 0)), 4.0)
        self.assertEqual(services.calc_duration_hours("09:00", "13:30"), 4.5)
        self.assertEqual(services.calc_duration_hours(time(22, 0), time(2, 0)), 4.0)
        self.assertEqual(services.calc_hourly_wage(60000, time(9, 0), time(13, 0)), 15000)

    def test_format_pay_pin(self):
        self.assertEqual(services.format_pay_pin(60000), "6만원")
        self.assertEqual(services.format_pay_pin(65000), "6.5만")
        self.assertEqual(services.format_pay_pin(9500), "9,500원")
        self.assertEqual(services.format_pay_pin(0), "봉사·P")

    def test_rank_key_prioritizes_fewer_worked_then_earlier(self):
        t1 = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 17, 9, 5, tzinfo=timezone.utc)
        a = {"id": 1, "worked_count": 1, "applied_at": t1}
        b = {"id": 2, "worked_count": 0, "applied_at": t2}
        ordered = sorted([a, b], key=services.rank_key)
        self.assertEqual(ordered[0]["id"], 2)

    def test_recompute_assignments_promotes_and_notifies(self):
        t1 = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 17, 9, 5, tzinfo=timezone.utc)
        cur = FakeCursor([
            None,  # pg_advisory_xact_lock
            {"id": 10, "title": "공원 정비", "capacity": 1, "work_date": date(2026, 12, 20), "status": "open"},
            [
                {"id": 101, "resident_id": 50, "old_status": "waiting", "applied_at": t1, "worked_count": 0, "confirmed_elsewhere": False},
                {"id": 102, "resident_id": 51, "old_status": "waiting", "applied_at": t2, "worked_count": 1, "confirmed_elsewhere": False},
            ],
            None,  # UPDATE 101
            None,  # INSERT notification
        ])
        promoted = services.recompute_assignments(cur, 10)
        self.assertEqual(promoted, [50])
        self.assertTrue(any("INSERT INTO notifications" in q for q, _ in cur.executed))


class RouteAndTemplateTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def test_pwa_and_static_routes(self):
        r1 = self.client.get("/manifest.webmanifest")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_json()["short_name"], "공공알바")

        r2 = self.client.get("/sw.js")
        self.assertEqual(r2.status_code, 200)
        self.assertIn("CACHE_NAME", r2.get_data(as_text=True))

        r3 = self.client.get("/static/style.css")
        self.assertEqual(r3.status_code, 200)
        r3.close()

    def test_public_home_renders_uber_ui(self):
        today = date.today()
        cur = FakeCursor([
            [
                {
                    "id": 1,
                    "institution_id": 1,
                    "institution_name": "진주시청",
                    "institution_verified": True,
                    "title": "공원 환경 정비",
                    "description": "산책로 낙엽 정리",
                    "place": "진양호공원",
                    "latitude": 35.16,
                    "longitude": 128.05,
                    "work_date": today,
                    "start_time": time(9, 0),
                    "end_time": time(13, 0),
                    "capacity": 3,
                    "pay_krw": 60000,
                    "reward_points": 1000,
                    "category": "environment",
                    "urgent": True,
                    "beginner_friendly": True,
                    "requirements": "운동화 착용",
                    "source": "direct",
                    "status": "open",
                    "confirmed_count": 1,
                    "waiting_count": 0,
                    "avg_rating": 4.8,
                    "review_count": 5,
                }
            ],
            [{"id": 8, "job_id": 1, "file_name": "근무 안내.pdf"}],  # job attachments
        ])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur)):
            resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html_text = resp.get_data(as_text=True)
        self.assertIn("어디서 일하시겠어요?", html_text)
        self.assertIn("공원 환경 정비", html_text)
        self.assertIn("60,000원", html_text)
        self.assertIn("일당 · 1,000P", html_text)
        self.assertIn("근무 안내.pdf", html_text)
        self.assertIn("/jobs/1/attachments/8", html_text)

    def test_job_attachments_upload_and_public_download(self):
        with self.client.session_transaction() as sess:
            sess["admin"] = True

        cur_upload = FakeCursor([None, {"id": 4}, {"id": 12}, None])
        form_data = {
            "institution": "진주시청",
            "title": "공원 환경 정비",
            "work_date": date.today().isoformat(),
            "start_time": "09:00",
            "end_time": "13:00",
            "capacity": "1",
            "pay_krw": "60000",
            "reward_points": "1000",
            "attachments": (io.BytesIO(b"job details"), "근무 안내.pdf"),
        }
        with patch.object(app_module, "init_db_schema"), patch.object(
            app_module, "get_db", return_value=FakeConn(cur_upload)
        ):
            response = self.client.post("/jobs", data=form_data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.startswith("/?msg="))
        job_insert = next(query for query, _ in cur_upload.executed if "INSERT INTO jobs" in query)
        self.assertIn("'open'", job_insert)
        insert = next(
            (params for query, params in cur_upload.executed if "INSERT INTO job_attachments" in query),
            None,
        )
        self.assertEqual(insert, (12, "근무 안내.pdf", b"job details"))

        cur_download = FakeCursor([{"file_name": "근무 안내.pdf", "data": b"job details"}])
        with patch.object(app_module, "init_db_schema"), patch.object(
            app_module, "get_db", return_value=FakeConn(cur_download)
        ):
            response = self.client.get("/jobs/12/attachments/3")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"job details")
        self.assertEqual(response.mimetype, "application/octet-stream")
        self.assertIn("attachment", response.headers["Content-Disposition"])

    def test_job_attachment_rejects_unsupported_file_type(self):
        with self.client.session_transaction() as sess:
            sess["admin"] = True

        with patch.object(app_module, "init_db_schema"):
            response = self.client.post(
                "/jobs",
                data={"attachments": (io.BytesIO(b"not allowed"), "script.exe")},
            )
        self.assertEqual(response.status_code, 400)

    def test_institution_routes_require_login_and_keep_login_session(self):
        with patch.object(app_module, "ADMIN_PASSWORD", "test-admin-pw"), patch.object(
            app_module, "init_db_schema"
        ):
            self.assertEqual(self.client.get("/jobs/new").status_code, 302)
            self.assertEqual(self.client.post("/jobs").status_code, 302)
            login_response = self.client.post("/login", data={"password": "test-admin-pw"})
            self.assertEqual(login_response.status_code, 302)
            with self.client.session_transaction() as sess:
                self.assertTrue(sess.get("admin"))
                self.assertTrue(sess.permanent)

            cur = FakeCursor([[]])
            with patch.object(app_module, "init_db_schema"), patch.object(
                app_module, "get_db", return_value=FakeConn(cur)
            ):
                response = self.client.get("/jobs/new")
            self.assertEqual(response.status_code, 200)

    def test_auth_pages_render(self):
        with patch.object(app_module, "init_db_schema"):
            self.assertEqual(self.client.get("/account/login").status_code, 200)
            self.assertEqual(self.client.get("/account/register").status_code, 200)
            self.assertEqual(self.client.get("/login").status_code, 200)

    def test_resident_pages_render(self):
        today = date.today()
        now = datetime.now(timezone.utc)

        # Sequence for before_request + /my-jobs
        cur = FakeCursor([
            {"name": "홍길동"},  # before_request resident name
            {"cnt": 2},          # before_request unread count
            {                    # get_resident_summary stats
                "active_or_done": 1,
                "done_count": 1,
                "absent_count": 0,
                "total_pay_krw": 60000,
                "month_pay_krw": 60000,
                "total_hours": 4.0,
                "month_hours": 4.0,
            },
            {"cnt": 2},          # get_resident_summary unread
            [{"badge": "시간 엄수", "cnt": 1}],  # endorsements
            [                    # all applications
                {
                    "id": 7,
                    "job_id": 1,
                    "resident_id": 1,
                    "work_date": today,
                    "status": "confirmed",
                    "applied_at": now,
                    "checked_in_at": None,
                    "checked_out_at": None,
                    "title": "도서관 도서 정리",
                    "description": "",
                    "place": "시립도서관",
                    "start_time": time(9, 0),
                    "end_time": time(13, 0),
                    "pay_krw": 60000,
                    "reward_points": 1000,
                    "category": "admin",
                    "requirements": "",
                    "job_status": "open",
                    "institution_name": "진주시립도서관",
                    "my_rating": None,
                    "my_review": None,
                }
            ],
            [],                  # saved_jobs
        ])
        with self.client.session_transaction() as sess:
            sess["resident_id"] = 1
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur)):
            resp = self.client.get("/my-jobs")
        self.assertEqual(resp.status_code, 200)
        text = resp.get_data(as_text=True)
        self.assertIn("도서관 도서 정리", text)
        self.assertIn("출근 체크인", text)

    def test_notifications_wallet_account_render(self):
        now = datetime.now(timezone.utc)
        with self.client.session_transaction() as sess:
            sess["resident_id"] = 1

        # /notifications
        cur_notif = FakeCursor([
            {"name": "홍길동"},
            {"cnt": 1},
            [{"id": 1, "kind": "promoted", "title": "확정 승격", "body": "승격되었습니다", "link_url": "/my-jobs", "is_read": False, "created_at": now}],
        ])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur_notif)):
            r = self.client.get("/notifications")
            self.assertEqual(r.status_code, 200)
            self.assertIn("확정 승격", r.get_data(as_text=True))

        # /wallet
        cur_wallet = FakeCursor([
            {"name": "홍길동"},
            {"cnt": 0},
            {"name": "홍길동"},
            {"balance": 3500},
            {"active_or_done": 1, "done_count": 1, "absent_count": 0, "total_pay_krw": 60000, "month_pay_krw": 60000, "total_hours": 4.0, "month_hours": 4.0},
            {"cnt": 0},
            [],
            [{"id": 1, "name": "진주아동센터", "description": "급식지원"}],
            [{"id": 2, "name": "중앙시장빵집", "place": "대안동"}],
            [{"points_delta": 1000, "entry_type": "work_reward", "description": "근무 보상", "created_at": now, "redemption_id": None, "redemption_status": None}],
        ])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur_wallet)):
            r = self.client.get("/wallet")
            self.assertEqual(r.status_code, 200)
            self.assertIn("3,500", r.get_data(as_text=True))

        # /account
        cur_acct = FakeCursor([
            {"name": "홍길동"},
            {"cnt": 0},
            {"id": 1, "name": "홍길동", "phone": "010-1111-2222", "village": "가호동", "bio": "", "skills": "운전면허", "preferred_categories": "admin", "emergency_contact": "", "sms_opt_in": True},
            {"active_or_done": 1, "done_count": 1, "absent_count": 0, "total_pay_krw": 60000, "month_pay_krw": 60000, "total_hours": 4.0, "month_hours": 4.0},
            {"cnt": 0},
            [{"badge": "성실 근무", "cnt": 2}],
            {"balance": 3500},
        ])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur_acct)):
            r = self.client.get("/account")
            self.assertEqual(r.status_code, 200)
            self.assertIn("성실 근무", r.get_data(as_text=True))

    def test_admin_pages_render(self):
        today = date.today()
        now = datetime.now(timezone.utc)
        with self.client.session_transaction() as sess:
            sess["admin"] = True

        # /admin
        cur_admin = FakeCursor([
            {"open_jobs": 1, "today_confirmed": 2, "today_checked_in": 1, "pending_qr": 0},
            [{
                "id": 1, "title": "공원정비", "institution_name": "진주시청", "work_date": today,
                "start_time": time(9, 0), "end_time": time(13, 0), "capacity": 2, "pay_krw": 60000,
                "reward_points": 1000, "status": "open", "category": "environment", "urgent": False,
                "checkin_code": "4821",
            }],
            [{
                "id": 11, "status": "confirmed", "applied_at": now, "checked_in_at": now, "checked_out_at": None,
                "cancel_reason": "", "resident_id": 1, "name": "홍길동", "phone": "010-1234-5678",
                "village": "가호동", "skills": "", "worked_count": 0, "endorsed_badge": None,
            }],
            [],
        ])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur_admin)):
            r = self.client.get("/admin")
            self.assertEqual(r.status_code, 200)
            self.assertIn("출근코드: 4821", r.get_data(as_text=True))

        # /jobs/new
        cur_new = FakeCursor([[]])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur_new)):
            r = self.client.get("/jobs/new")
            self.assertEqual(r.status_code, 200)
            self.assertIn("새 일자리 등록", r.get_data(as_text=True))

        # /admin/wallet
        cur_aw = FakeCursor([[], [], [], []])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur_aw)):
            r = self.client.get("/admin/wallet")
            self.assertEqual(r.status_code, 200)
            self.assertIn("QR 승인 대기", r.get_data(as_text=True))

    def test_certificate_and_csv_export(self):
        today = date.today()
        now = datetime.now(timezone.utc)
        with self.client.session_transaction() as sess:
            sess["resident_id"] = 1
            sess["admin"] = True

        cur_cert = FakeCursor([
            {"name": "홍길동"},
            {"cnt": 0},
            {
                "id": 9, "resident_name": "홍길동", "resident_phone": "010-1111-2222",
                "resident_village": "가호동", "institution_name": "진주시청", "title": "행사 안내",
                "place": "진주성", "work_date": today, "start_time": time(9, 0), "end_time": time(13, 0),
                "pay_krw": 60000, "reward_points": 1000, "checked_in_at": now, "checked_out_at": now,
            },
        ])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur_cert)):
            r = self.client.get("/my-jobs/9/certificate")
            self.assertEqual(r.status_code, 200)
            self.assertIn("근무 완료 확인서", r.get_data(as_text=True))

        cur_csv = FakeCursor([
            {"name": "홍길동"},
            {"cnt": 0},
            {"title": "행사 안내", "work_date": today},
            [{"status": "done", "name": "홍길동", "phone": "010-1111-2222", "village": "가호동",
              "worked_count": 0, "applied_at": now, "checked_in_at": now, "checked_out_at": now}],
        ])
        with patch.object(app_module, "init_db_schema"), patch.object(app_module, "get_db", return_value=FakeConn(cur_csv)):
            r = self.client.get("/admin/jobs/1/export.csv")
            self.assertEqual(r.status_code, 200)
            self.assertIn("홍길동", r.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
