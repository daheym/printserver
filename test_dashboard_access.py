"""Offline dashboard tests. No plugs, live CUPS jobs or secrets needed."""

import os
import gzip
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from werkzeug.security import generate_password_hash

HTTPS = "https://raspberrypi.local:5443"
HTTP = "http://127.0.0.1:5000"


class DashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "session").write_bytes(os.urandom(48))
            (path / "password-hash").write_text(generate_password_hash("test-only"))
            (path / "tapo").write_text("")
            with patch.dict(os.environ, CREDENTIALS_DIRECTORY=temp, DASHBOARD_HOST="raspberrypi",
                            DASHBOARD_INTERFACE="192.168.10.2/24"):
                from scripts import web_dashboard as dashboard
                cls.dashboard = dashboard
        cls.app = dashboard.app
        cls.app.config.update(TESTING=True)

    def setUp(self):
        self.client = self.app.test_client()

    def login(self):
        form = self.client.get("/login", base_url=HTTPS)
        token = re.search(rb'name="csrf" value="([^"]+)"', form.data).group(1).decode()
        data = {"csrf": token, "password": "test-only"}
        self.assertEqual(self.client.post("/login", data=data, base_url=HTTPS).status_code, 403)
        auth = self.client.post("/login", data=data, base_url=HTTPS, headers={"Origin": HTTPS})
        self.assertEqual(auth.status_code, 303)
        cookie = auth.headers["Set-Cookie"]
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "__Host-printdash"):
            self.assertIn(flag, cookie)
        page = self.client.get("/", base_url=HTTPS)
        self.assertEqual(page.headers["X-Frame-Options"], "DENY")
        return re.search(rb'name="csrf-token" content="([^"]+)"', page.data).group(1).decode()

    def test_https_access(self):
        self.assertEqual(self.client.get("/", base_url=HTTPS).status_code, 303)
        for endpoint in ("status", "config", "jobs", "recent-jobs", "duplex"):
            self.assertEqual(self.client.get("/api/" + endpoint, base_url=HTTPS).status_code, 401)
        self.assertEqual(self.client.get("/", base_url="https://invalid.invalid:5443").status_code, 400)
        self.assertEqual(self.client.get("/", base_url=HTTPS, environ_base={"REMOTE_ADDR": "10.0.0.1"}).status_code, 403)
        self.assertEqual(self.client.get("/static/dashboard.js", base_url=HTTPS).status_code, 401)

    def test_http_is_read_only(self):
        landing = self.client.get("/", base_url=HTTP)
        self.assertEqual(landing.status_code, 200)
        policy = landing.headers["Content-Security-Policy"]
        self.assertIn("frame-ancestors http://192.168.10.2:8123 ", policy)
        self.assertIn("form-action 'none'", policy)
        self.assertNotIn("Set-Cookie", landing.headers)
        self.assertIn(b'https://192.168.10.2:5443/', landing.data)
        self.assertIn(b'http-equiv="refresh" content="30"', landing.data)
        for asset in ("dashboard.css", "cp1525.svg", "optra.svg", "laser.svg"):
            result = self.client.get("/static/" + asset, base_url=HTTP)
            self.assertEqual(result.status_code, 200)
            result.close()
        for path in ("/login", "/api/config", "/api/status", "/api/jobs", "/api/duplex",
                     "/api/recent-jobs", "/static/dashboard.js", "/static/../web_dashboard.py"):
            self.assertEqual(self.client.get(path, base_url=HTTP).status_code, 403)
        for path in ("/", "/login", "/logout", "/api/enable_auto_off", "/api/disable_auto_off",
                     "/api/config", "/api/plug/test/on", "/api/jobs/test/1/cancel",
                     "/api/jobs/test/1/continue"):
            self.assertEqual(self.client.post(path, base_url=HTTP).status_code, 403)
        self.assertEqual(self.client.get("/", base_url=HTTP,
                         environ_base={"REMOTE_ADDR": "10.0.0.1"}).status_code, 403)

    def test_public_readings_omit_job_details_and_handle_stale_data(self):
        import power_snapshot
        first, second = list(self.dashboard.PRINTERS)[:2]
        jobs = [{"printer": first, "user": "private-user", "job_id": "98765"}] * 2
        config = {"turn_off_delay": 120, "auto_off_disabled_until": 0,
                  "auto_off_disable_users": ["private-user"]}
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(power_snapshot, "STATUS", Path(temp, "status.json")),
            patch.object(power_snapshot, "page_counts", return_value={first + "-98765": 42}),
            patch.object(self.dashboard, "load_runtime_config", return_value=config),
            patch.object(self.dashboard, "read_plugs", new_callable=AsyncMock) as read,
            patch.object(self.dashboard, "get_pending_jobs") as pending,
            patch("time.time", return_value=1000) as clock,
        ):
            power_snapshot.publish({first: 995, second: 950}, {first: True, second: True}, set(), jobs)
            self.assertNotIn("private-user", power_snapshot.STATUS.read_text())
            page = self.client.get("/", base_url=HTTP).data
            self.assertIn(b"2 jobs queued", page)
            self.assertIn(b"Off in 1:10", page)
            for value in (b"private-user", b"98765", b"<form", b"<script", b"csrf",
                          *[ip.encode() for ip in self.dashboard.PRINTERS.values()]):
                self.assertNotIn(value, page)
            power_snapshot.publish({first: 995}, {first: True}, {first}, [])
            self.assertIsNone(power_snapshot.snapshot()["power"][first])
            clock.return_value = 1200
            stale = self.client.get("/", base_url=HTTP).data
            self.assertIn(b"No recent printer readings", stale)
            self.assertIn(b"Queue unavailable", stale)
            self.assertNotIn(b"No jobs queued", stale)
            read.assert_not_awaited()
            pending.assert_not_called()

    def test_backend(self):
        name = next(iter(self.dashboard.PRINTERS))
        path = "/api/plug/" + name + "/status"
        with patch.object(self.dashboard, "get_plug_power_details", new_callable=AsyncMock) as read:
            read.return_value = {"plug_status": False, "on_seconds": None}
            self.assertIn("warmup_seconds", self.client.get(path, base_url=HTTP).get_json())
            self.assertEqual(self.client.get(path, base_url=HTTP, environ_base={"REMOTE_ADDR": "192.168.10.4"}).status_code, 403)
            self.assertEqual(self.client.get(path, base_url=HTTP, headers={"X-Forwarded-For": "127.0.0.1"}).status_code, 403)
            self.assertEqual(self.client.get(path, base_url=HTTPS).status_code, 401)
            self.assertEqual(read.await_count, 1)

    def test_session_and_csrf(self):
        token = self.login()
        headers = {"Origin": HTTPS, "X-CSRF-Token": token}
        name = next(iter(self.dashboard.PRINTERS))
        path = "/api/plug/" + name + "/on"
        with patch.object(self.dashboard, "control_plug", new_callable=AsyncMock) as power:
            power.return_value = True
            for bad in ({"Origin": HTTPS}, {**headers, "Origin": "https://other.invalid"}):
                self.assertEqual(self.client.post(path, base_url=HTTPS, headers=bad).status_code, 403)
            power.assert_not_awaited()
            self.assertEqual(self.client.post(path, base_url=HTTPS, headers=headers).status_code, 200)
            self.assertEqual(power.await_count, 1)
        with patch.object(self.dashboard.duplex, "exchange", return_value=True) as exchange:
            job = next(iter(self.dashboard.duplex.DRIVERS.keys() & self.dashboard.PRINTERS.keys()))
            path = "/api/jobs/" + job + "/3/continue"
            valid = {"token": "a" * 32}
            self.assertEqual(self.client.post(path, base_url=HTTPS, json=valid).status_code, 403)
            self.assertEqual(self.client.post(path, base_url=HTTPS, headers=headers, json=valid).status_code, 200)
            exchange.assert_called_once_with(job, "continue 3 " + "a" * 32)
        old = self.client.get_cookie("__Host-printdash", domain="raspberrypi.local")
        self.assertEqual(self.client.post("/logout", data={"csrf":token}, headers=headers, base_url=HTTPS).status_code, 303)
        self.client.set_cookie(old.key, old.value, domain="raspberrypi.local")
        self.assertEqual(self.client.get("/api/config", base_url=HTTPS).status_code, 401)

    def test_unavailable_and_stale_readings(self):
        self.login()
        plugs = [None] + [True] * (len(self.dashboard.PRINTERS) - 1)
        with (
            patch.object(self.dashboard, "read_plugs", new_callable=AsyncMock, return_value=plugs),
            patch.object(self.dashboard, "cups_queue_has_jobs", return_value=False),
            patch.object(self.dashboard, "snapshot", return_value={}),
            patch.object(self.dashboard, "load_runtime_config", return_value={
                "turn_off_delay": 120, "auto_off_disabled_until": 0, "auto_off_disable_duration": 600,
            }),
        ):
            reply = self.client.get("/api/status", base_url=HTTPS)
            self.assertEqual(reply.status_code, 200)
            for name, state in zip(self.dashboard.PRINTERS, plugs):
                printer = reply.json["printers"][name]
                self.assertIs(printer["plug_status"], state)
                if state:
                    self.assertIsNone(printer["countdown_remaining"])

    def test_cups_sheet_counts(self):
        from power_snapshot import page_counts
        with tempfile.TemporaryDirectory() as temp:
            current, rotated = Path(temp, "page_log"), Path(temp, "page_log.1.gz")
            current.write_text(
                '"Laser alice 4 [10/Dec/2026:09:00:00 +0100] total 17 sample"\n'
                'Laser alice 4 [10/Dec/2026:09:00:00 +0100] 1 1 sample\n'
                'Laser alice 5 [10/Dec/2026:09:00:00 +0100] 2 3 sample\n'
                'Other alice 6 [10/Dec/2026:09:00:00 +0100] total 9\ninvalid\n'
            )
            with gzip.open(rotated, "wt") as old:
                old.write('Laser alice 5 [09/Dec/2026:09:00:00 +0100] 1 3 sample\n')
            with patch("power_snapshot.glob.glob", return_value=[str(current), str(rotated)]):
                self.assertEqual(page_counts({"Laser"}), {"Laser-4": 17, "Laser-5": 6})

    def test_no_shutdown_when_queue_unavailable(self):
        token = self.login()
        with (
            patch.object(self.dashboard, "cups_queue_has_jobs", return_value=None),
            patch.object(self.dashboard.duplex, "exchange", return_value=None),
            patch.object(self.dashboard, "control_plug", new_callable=AsyncMock) as power,
        ):
            name = next(iter(self.dashboard.PRINTERS))
            result = self.client.post("/api/plug/" + name + "/off", base_url=HTTPS,
                                      headers={"Origin": HTTPS, "X-CSRF-Token": token})
            self.assertEqual(result.status_code, 503)
            power.assert_not_awaited()

    def test_throttle(self):
        form = self.client.get("/login", base_url=HTTPS)
        token = re.search(rb'name="csrf" value="([^"]+)"', form.data).group(1).decode()
        for attempt in range(7):
            reply = self.client.post("/login", data={"csrf": token, "password": "wrong"},
                                     headers={"Origin": HTTPS}, base_url=HTTPS,
                                     environ_base={"REMOTE_ADDR": "192.168.10.3"})
            self.assertEqual(reply.status_code, 401 if attempt < 6 else 429)
