"""Regression tests for private authentication cookie management."""

import tempfile
import unittest

from pathlib import Path

from app.cookies import (
    CookieError,
    CookieStore,
    MAX_COOKIE_BYTES,
    validate_cookies,
)

from app.web import create_app


HEADER = "# Netscape HTTP Cookie File\n\n"

YOUTUBE = (
    ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tprivate-value\n"
)

TWITTER = (
    ".x.com\tTRUE\t/\tTRUE\t0\tauth_token\tprivate-value\n"
)

UNRELATED = (
    ".example.com\tTRUE\t/\tTRUE\t0\tSID\tunrelated-value\n"
)


class CookieTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.store = CookieStore(self.root)

    def test_empty_storage(self):
        services = self.store.list_services()

        self.assertEqual(len(services), 2)
        self.assertFalse(any(
            service["installed"] for service in services
        ))

    def test_youtube_installation(self):
        result = self.store.install(
            "youtube", HEADER + YOUTUBE
        )

        self.assertTrue(result["installed"])
        self.assertEqual(result["accepted"], 1)
        self.assertEqual(result["discarded"], 0)

        path = self.store.path("youtube")

        self.assertIn(
            "private-value", path.read_text()
        )

        self.assertEqual(
            path.stat().st_mode & 0o777, 0o600
        )

    def test_twitter_installation(self):
        result = self.store.install(
            "twitter", HEADER + TWITTER
        )

        self.assertTrue(result["installed"])
        self.assertFalse(
            self.store.status("youtube")["installed"]
        )

    def test_unrelated_cookies_discarded(self):
        result = self.store.install(
            "youtube", HEADER + YOUTUBE + UNRELATED
        )

        self.assertEqual(result["accepted"], 1)
        self.assertEqual(result["discarded"], 1)

        self.assertNotIn(
            "unrelated-value",
            self.store.path("youtube").read_text(),
        )

    def test_http_only_cookie_preserved(self):
        content = HEADER + "#HttpOnly_" + YOUTUBE

        result, accepted, discarded = validate_cookies(
            "youtube", content
        )

        self.assertIn("#HttpOnly_.youtube.com", result)
        self.assertEqual(accepted, 1)
        self.assertEqual(discarded, 0)

    def test_wrong_service_rejected(self):
        with self.assertRaises(CookieError):
            self.store.install(
                "twitter", HEADER + YOUTUBE
            )

    def test_malformed_file_rejected(self):
        with self.assertRaises(CookieError):
            self.store.install(
                "youtube", HEADER + "invalid entry\n"
            )

    def test_missing_header_rejected(self):
        with self.assertRaises(CookieError):
            self.store.install("youtube", YOUTUBE)

    def test_large_file_rejected(self):
        with self.assertRaises(CookieError):
            self.store.install(
                "youtube",
                "x" * (MAX_COOKIE_BYTES + 1),
            )

    def test_domain_suffix_boundary(self):
        content = HEADER + YOUTUBE.replace(
            ".youtube.com", ".notyoutube.com"
        )

        with self.assertRaises(CookieError):
            self.store.install("youtube", content)

    def test_invalid_replacement_preserves_original(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        original = self.store.path("youtube").read_bytes()

        with self.assertRaises(CookieError):
            self.store.install("youtube", "invalid")

        self.assertEqual(
            self.store.path("youtube").read_bytes(),
            original,
        )

    def test_replacement(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        self.store.install(
            "youtube",
            HEADER + YOUTUBE.replace(
                "private-value", "new-value"
            ),
        )

        content = self.store.path("youtube").read_text()

        self.assertIn("new-value", content)
        self.assertNotIn("private-value", content)

    def test_remove(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        result = self.store.remove("youtube")

        self.assertFalse(result["installed"])
        self.assertFalse(
            self.store.path("youtube").exists()
        )

    def test_unknown_service_rejected(self):
        with self.assertRaises(CookieError):
            self.store.path("../../private")

    def test_directory_permissions(self):
        self.assertEqual(
            self.store.directory.stat().st_mode & 0o777,
            0o700,
        )


class CookieAPITests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        self.app = create_app(
            self.root / "state",
            self.root / "downloads",
            auth_required=False,
        )

        self.app.testing = True
        self.client = self.app.test_client()

        self.client.get("/")

        with self.client.session_transaction() as session:
            self.headers = {
                "X-CSRF-Token": session["csrf_token"]
            }

    def test_status_endpoint(self):
        response = self.client.get("/api/cookies")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            len(response.json["services"]), 2
        )

    def test_upload(self):
        response = self.client.post(
            "/api/cookies/youtube",
            json={"content": HEADER + YOUTUBE},
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["installed"])

        self.assertTrue(
            (self.root / "cookies/youtube.txt").is_file()
        )

    def test_cookie_contents_never_returned(self):
        upload = self.client.post(
            "/api/cookies/youtube",
            json={"content": HEADER + YOUTUBE},
            headers=self.headers,
        )

        status = self.client.get("/api/cookies")

        self.assertNotIn(b"private-value", upload.data)
        self.assertNotIn(b"private-value", status.data)

    def test_upload_requires_csrf(self):
        response = self.client.post(
            "/api/cookies/youtube",
            json={"content": HEADER + YOUTUBE},
        )

        self.assertEqual(response.status_code, 403)

    def test_removal_requires_csrf(self):
        response = self.client.delete(
            "/api/cookies/youtube"
        )

        self.assertEqual(response.status_code, 403)

    def test_removal(self):
        self.client.post(
            "/api/cookies/youtube",
            json={"content": HEADER + YOUTUBE},
            headers=self.headers,
        )

        response = self.client.delete(
            "/api/cookies/youtube",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["installed"])

    def test_invalid_upload(self):
        response = self.client.post(
            "/api/cookies/youtube",
            json={"content": "private-value"},
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 400)
        self.assertNotIn(b"private-value", response.data)

    def test_unknown_service(self):
        response = self.client.post(
            "/api/cookies/unknown",
            json={"content": HEADER + YOUTUBE},
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
