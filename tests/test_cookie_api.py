"""Offline tests for cookie health and read-only management."""

import hashlib
import os
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from app.cookies import CookieStore
from app.cookie_state import CookieHealthStore
from app.jobs import JobStore
from app.web import create_app


CONTENT = (
    "# Netscape HTTP Cookie File\n\n"
    ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tprivate-value\n"
)


class CookieHealthAPITests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.cookies = CookieStore(self.root)
        self.jobs = JobStore(self.root / "state")
        self.health = CookieHealthStore(self.jobs)

        with patch.dict(os.environ):
            os.environ.pop("ALLOW_COOKIE_MANAGEMENT", None)

            self.app = create_app(
                self.root / "state",
                self.root / "downloads",
                auth_required=False,
            )

        self.client = self.app.test_client()
        self.client.get("/")

        with self.client.session_transaction() as session:
            self.headers = {
                "X-CSRF-Token": session["csrf_token"]
            }

    def install(self):
        self.cookies.install("youtube", CONTENT)

    def complete(self, status):
        self.health.request_test("youtube")
        self.health.claim_next()

        fingerprint = hashlib.sha256(
            self.cookies.path("youtube").read_bytes()
        ).hexdigest()

        self.health.finish({
            "service": "youtube",
            "status": status,
            "fingerprint": fingerprint,
        })

    def summary(self):
        response = self.client.get("/api/cookies")
        self.assertEqual(response.status_code, 200)
        return response.json

    def test_default_management_disabled(self):
        self.assertFalse(self.summary()["management_allowed"])

    def test_invalid_management_setting(self):
        with patch.dict(
            os.environ,
            {"ALLOW_COOKIE_MANAGEMENT": "invalid"},
        ):
            with self.assertRaises(RuntimeError):
                create_app(
                    self.root / "state",
                    self.root / "downloads",
                    auth_required=False,
                )

    def test_no_cookies_normal(self):
        self.assertEqual(self.summary()["severity"], "normal")

    def test_untested_cookie_warning(self):
        self.install()

        self.assertEqual(self.summary()["severity"], "warning")

    def test_verified_cookie_normal(self):
        self.install()
        self.complete("valid")

        self.assertEqual(self.summary()["severity"], "normal")

    def test_rejected_cookie_error(self):
        self.install()
        self.complete("rejected")

        self.assertEqual(self.summary()["severity"], "error")

    def test_restart_preserves_error(self):
        self.install()
        self.complete("rejected")
        self.health.recover_interrupted()

        self.assertEqual(self.summary()["severity"], "error")

    def test_inconclusive_preserves_confirmed_failure(self):
        self.install()
        self.complete("rejected")
        self.complete("inconclusive")

        self.assertEqual(self.summary()["severity"], "error")

    def test_replacement_invalidates_previous_result(self):
        self.install()
        self.complete("rejected")

        self.cookies.install(
            "youtube",
            CONTENT.replace("private-value", "replacement"),
        )

        self.assertEqual(self.summary()["severity"], "warning")

    def test_success_clears_error(self):
        self.install()
        self.complete("rejected")
        self.complete("valid")

        self.assertEqual(self.summary()["severity"], "normal")

    def test_read_only_modifications_rejected(self):
        self.install()

        self.cookies.install(
            "youtube",
            CONTENT.replace("private-value", "replacement"),
        )

        current = self.cookies.path("youtube").read_bytes()
        previous = self.cookies.previous_path(
            "youtube"
        ).read_bytes()

        for method, path in (
            ("POST", "/api/cookies/youtube"),
            ("DELETE", "/api/cookies/youtube"),
            ("POST", "/api/cookies/youtube/restore"),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.open(
                    path,
                    method=method,
                    json={"content": CONTENT},
                    headers=self.headers,
                )

                self.assertEqual(response.status_code, 403)

                self.assertEqual(
                    self.cookies.path("youtube").read_bytes(),
                    current,
                )

                self.assertEqual(
                    self.cookies.previous_path(
                        "youtube"
                    ).read_bytes(),
                    previous,
                )

    def test_manual_test_available_when_disabled(self):
        self.install()

        response = self.client.post(
            "/api/cookies/youtube/test",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 202)

        self.assertEqual(
            self.health.get("youtube")["test_state"],
            "queued",
        )

    def test_duplicate_test_rejected(self):
        self.install()

        self.health.request_test("youtube")

        response = self.client.post(
            "/api/cookies/youtube/test",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 409)

    def test_missing_cookies_cannot_be_tested(self):
        response = self.client.post(
            "/api/cookies/youtube/test",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 409)

    def test_manual_test_requires_csrf(self):
        self.install()

        response = self.client.post(
            "/api/cookies/youtube/test"
        )

        self.assertEqual(response.status_code, 403)

    def test_suspended_service_can_be_tested(self):
        self.install()
        self.complete("rejected")

        response = self.client.post(
            "/api/cookies/youtube/test",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 202)

    def test_no_private_data_returned(self):
        self.install()
        self.complete("valid")

        response = self.client.get("/api/cookies")

        self.assertNotIn(b"private-value", response.data)
        self.assertNotIn(b"fingerprint", response.data)
        self.assertNotIn(b"previous_available", response.data)

    def test_job_poll_includes_cookie_health(self):
        self.install()

        response = self.client.get("/api/jobs")

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            response.json["cookie_health"]["severity"],
            "warning",
        )


if __name__ == "__main__":
    unittest.main()
