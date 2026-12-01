"""Offline tests for the authenticated Flask API."""

import json
import tempfile
import unittest

from pathlib import Path

from app.jobs import JobStore

from app.web import (
    configure_password,
    create_app,
    load_credentials,
)


URL = "https://example.com/media"
PASSWORD = "test-password-12345"


class AuthenticationTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()

        configure_password(self.state, PASSWORD)

        self.app = create_app(
            self.state,
            self.downloads,
            auth_required=True,
        )

        self.app.testing = True
        self.client = self.app.test_client()

    def login(self, password=PASSWORD):
        self.client.get("/login")

        with self.client.session_transaction() as session:
            token = session["csrf_token"]

        return self.client.post(
            "/login",
            data={
                "password": password,
                "csrf_token": token,
            },
        )

    def test_password_not_plaintext(self):
        credentials = load_credentials(self.state)

        self.assertNotEqual(
            credentials["password_hash"],
            PASSWORD,
        )

        path = self.state / "auth.json"

        self.assertNotIn(PASSWORD, path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_short_password_rejected(self):
        with self.assertRaises(ValueError):
            configure_password(self.state, "short")

    def test_missing_credentials(self):
        with self.assertRaises(RuntimeError):
            create_app(
                self.root / "unconfigured",
                self.downloads,
                auth_required=True,
            )

    def test_login_required(self):
        self.assertEqual(
            self.client.get("/").status_code, 302
        )

        self.assertEqual(
            self.client.get("/api/jobs").status_code, 401
        )

    def test_correct_password(self):
        self.assertEqual(
            self.login().status_code, 302
        )

        self.assertEqual(
            self.client.get("/").status_code, 200
        )

    def test_incorrect_password(self):
        self.assertEqual(
            self.login("wrong-password").status_code,
            401,
        )

        self.assertEqual(
            self.client.get("/api/jobs").status_code,
            401,
        )

    def test_login_csrf_required(self):
        self.assertEqual(
            self.client.post(
                "/login",
                data={"password": PASSWORD},
            ).status_code,
            403,
        )

    def test_logout(self):
        self.login()

        with self.client.session_transaction() as session:
            token = session["csrf_token"]

        response = self.client.post(
            "/logout",
            data={"csrf_token": token},
        )

        self.assertEqual(response.status_code, 302)

        self.assertEqual(
            self.client.get("/api/jobs").status_code,
            401,
        )

    def test_session_cookie(self):
        response = self.login()

        cookie = response.headers["Set-Cookie"]

        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)

    def test_security_headers(self):
        response = self.client.get("/login")

        self.assertEqual(
            response.headers["Cache-Control"],
            "no-store",
        )

        self.assertEqual(
            response.headers["X-Frame-Options"],
            "DENY",
        )

        self.assertIn(
            "script-src 'self'",
            response.headers["Content-Security-Policy"],
        )


class APITests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()

        configure_password(self.state, PASSWORD)

        self.store = JobStore(self.state)

        self.app = create_app(
            self.state,
            self.downloads,
            auth_required=True,
        )

        self.app.testing = True
        self.client = self.app.test_client()

        with self.client.session_transaction() as session:
            session["authenticated"] = True
            session["csrf_token"] = "test-token"

        self.headers = {
            "X-CSRF-Token": "test-token"
        }

    def post(self, path, data=None):
        return self.client.post(
            path,
            json=data,
            headers=self.headers,
        )

    def test_list_jobs(self):
        self.store.submit(URL)

        response = self.client.get("/api/jobs")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json["jobs"]), 1)

    def test_submit_job(self):
        response = self.post(
            "/api/jobs",
            {"url": URL, "filename": "Example.mp4"},
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["status"], "queued")
        self.assertEqual(response.json["filename"], "Example")

    def test_submit_blank_filename(self):
        response = self.post(
            "/api/jobs",
            {"url": URL, "filename": "   "},
        )

        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.json["filename"])

    def test_invalid_url(self):
        response = self.post(
            "/api/jobs",
            {"url": "file:///etc/passwd"},
        )

        self.assertEqual(response.status_code, 400)

    def test_invalid_filename_type(self):
        response = self.post(
            "/api/jobs",
            {"url": URL, "filename": 123},
        )

        self.assertEqual(response.status_code, 400)

    def test_invalid_json(self):
        self.assertEqual(
            self.post("/api/jobs", ["invalid"]).status_code,
            400,
        )

    def test_csrf_required(self):
        response = self.client.post(
            "/api/jobs",
            json={"url": URL},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.store.list_jobs(), [])

    def test_individual_job(self):
        job = self.store.submit(URL)

        response = self.client.get(
            f"/api/jobs/{job['id']}"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["id"], job["id"])

    def test_missing_job(self):
        self.assertEqual(
            self.client.get(
                "/api/jobs/nonexistent"
            ).status_code,
            404,
        )

    def test_cancel_job(self):
        job = self.store.submit(URL)

        response = self.post(
            f"/api/jobs/{job['id']}/cancel"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json["status"], "cancelled"
        )

    def test_retry_job(self):
        job = self.store.submit(URL)
        self.store.request_cancel(job["id"])

        response = self.post(
            f"/api/jobs/{job['id']}/retry"
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.json["retry_of"], job["id"]
        )

    def test_invalid_retry(self):
        job = self.store.submit(URL)

        response = self.post(
            f"/api/jobs/{job['id']}/retry"
        )

        self.assertEqual(response.status_code, 409)

    def test_log_access(self):
        job = self.store.submit(URL)

        self.store.log_path(job["id"]).write_text(
            "Example diagnostic message"
        )

        response = self.client.get(
            f"/api/jobs/{job['id']}/log"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/plain")
        self.assertIn(
            b"Example diagnostic message",
            response.data,
        )

    def test_missing_log(self):
        job = self.store.submit(URL)

        self.assertEqual(
            self.client.get(
                f"/api/jobs/{job['id']}/log"
            ).status_code,
            404,
        )

    def completed_job(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        self.store.finish(
            job["id"],
            "completed",
            outputs=["Example.mp4"],
        )

        return job

    def test_completed_file(self):
        job = self.completed_job()

        (self.downloads / "Example.mp4").write_bytes(
            b"example media"
        )

        response = self.client.get(
            f"/api/jobs/{job['id']}"
        )

        file = response.json["files"][0]

        self.assertTrue(file["available"])

        with self.client.get(file["url"]) as download:
            self.assertEqual(download.status_code, 200)
            self.assertEqual(
                download.data, b"example media"
            )

            self.assertIn(
                "attachment",
                download.headers["Content-Disposition"],
            )

    def test_deleted_file(self):
        job = self.completed_job()

        response = self.client.get(
            f"/api/jobs/{job['id']}"
        )

        self.assertFalse(
            response.json["files"][0]["available"]
        )

        self.assertIsNone(
            response.json["files"][0]["url"]
        )

    def test_unrelated_file_rejected(self):
        job = self.completed_job()

        (self.downloads / "Private.txt").write_text(
            "private"
        )

        self.assertEqual(
            self.client.get(
                f"/api/jobs/{job['id']}/files/Private.txt"
            ).status_code,
            404,
        )

    def test_symlink_rejected(self):
        job = self.completed_job()

        private = self.root / "private.txt"
        private.write_text("private")

        (self.downloads / "Example.mp4").symlink_to(
            private
        )

        self.assertEqual(
            self.client.get(
                f"/api/jobs/{job['id']}/files/Example.mp4"
            ).status_code,
            404,
        )



class OptionalAuthenticationTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()

        self.app = create_app(
            self.state,
            self.downloads,
            auth_required=False,
        )

        self.app.testing = True
        self.client = self.app.test_client()

    def test_no_password_required(self):
        self.assertFalse(
            (self.state / "auth.json").exists()
        )

        self.assertEqual(
            self.client.get("/").status_code,
            200,
        )

        self.assertEqual(
            self.client.get("/api/jobs").status_code,
            200,
        )

    def test_persistent_session_key(self):
        path = self.state / "session.key"

        self.assertTrue(path.is_file())
        self.assertEqual(
            path.stat().st_mode & 0o777,
            0o600,
        )

        reopened = create_app(
            self.state,
            self.downloads,
            auth_required=False,
        )

        self.assertEqual(
            self.app.secret_key,
            reopened.secret_key,
        )

    def test_anonymous_csrf_required(self):
        response = self.client.post(
            "/api/jobs",
            json={"url": URL},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            JobStore(self.state).list_jobs(),
            [],
        )

    def test_anonymous_submission(self):
        self.client.get("/")

        with self.client.session_transaction() as session:
            token = session["csrf_token"]

        response = self.client.post(
            "/api/jobs",
            json={"url": URL},
            headers={"X-CSRF-Token": token},
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.json["status"], "queued"
        )

    def test_incorrect_csrf_token(self):
        self.client.get("/")

        response = self.client.post(
            "/api/jobs",
            json={"url": URL},
            headers={"X-CSRF-Token": "incorrect"},
        )

        self.assertEqual(response.status_code, 403)

    def test_login_bypassed(self):
        response = self.client.get(
            "/login",
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(
            b'current-password', response.data
        )

    def test_bookmarklet_prefill(self):
        response = self.client.get(
            "/",
            query_string={"url": URL},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            URL.encode(), response.data
        )

        self.assertEqual(
            JobStore(self.state).list_jobs(),
            [],
        )

    def test_bookmarklet_query_preserved(self):
        url = URL + "?a=1&b=2"

        response = self.client.get(
            "/",
            query_string={"url": url},
        )

        self.assertIn(
            b"?a=1&amp;b=2",
            response.data,
        )

    def test_bookmarklet_login_preservation(self):
        configure_password(self.state, PASSWORD)

        protected = create_app(
            self.state,
            self.downloads,
            auth_required=True,
        )

        protected.testing = True
        client = protected.test_client()

        response = client.get(
            "/",
            query_string={"url": URL},
        )

        self.assertEqual(response.status_code, 302)

        login_url = response.headers["Location"]

        client.get(login_url)

        with client.session_transaction() as session:
            token = session["csrf_token"]

        response = client.post(
            login_url,
            data={
                "password": PASSWORD,
                "csrf_token": token,
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(URL.encode(), response.data)

        self.assertEqual(
            JobStore(self.state).list_jobs(),
            [],
        )

    def test_invalid_bookmarklet_scheme(self):
        response = self.client.get(
            "/",
            query_string={"url": "file:///etc/passwd"},
        )

        self.assertNotIn(
            b"file:///etc/passwd",
            response.data,
        )

    def test_authentication_defaults_disabled(self):
        from unittest.mock import patch

        with patch.dict("os.environ", {}, clear=True):
            app = create_app(
                self.state,
                self.downloads,
            )

        self.assertFalse(
            app.config["AUTH_REQUIRED"]
        )

    def test_authentication_enabled_by_environment(self):
        from unittest.mock import patch

        configure_password(self.state, PASSWORD)

        with patch.dict(
            "os.environ",
            {"AUTH_REQUIRED": "true"},
        ):
            app = create_app(
                self.state,
                self.downloads,
            )

        self.assertTrue(
            app.config["AUTH_REQUIRED"]
        )

    def test_invalid_authentication_configuration(self):
        from unittest.mock import patch

        with patch.dict(
            "os.environ",
            {"AUTH_REQUIRED": "invalid"},
        ):
            with self.assertRaises(RuntimeError):
                create_app(
                    self.state,
                    self.downloads,
                )


if __name__ == "__main__":
    unittest.main()
