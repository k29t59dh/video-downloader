"""Regression tests for private authentication cookie management."""

import os
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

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

    def test_first_upload_has_no_previous(self):
        result = self.store.install("youtube", HEADER + YOUTUBE)

        self.assertTrue(result["changed"])
        self.assertFalse(result["previous_available"])

    def test_replacement_creates_private_backup(self):
        self.store.install("youtube", HEADER + YOUTUBE)
        original = self.store.path("youtube").read_bytes()

        result = self.store.install(
            "youtube",
            HEADER + YOUTUBE.replace("private-value", "new-value"),
        )

        backup = self.store.previous_path("youtube")

        self.assertTrue(result["previous_available"])
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

    def test_identical_upload_preserves_backup(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        new = YOUTUBE.replace("private-value", "new-value")
        self.store.install("youtube", HEADER + new)

        backup = self.store.previous_path("youtube").read_bytes()
        modified = self.store.path("youtube").stat().st_mtime_ns

        result = self.store.install(
            "youtube",
            HEADER + "# Different comment\n" + new,
        )

        self.assertFalse(result["changed"])
        self.assertEqual(
            self.store.previous_path("youtube").read_bytes(),
            backup,
        )
        self.assertEqual(
            self.store.path("youtube").stat().st_mtime_ns,
            modified,
        )

    def test_invalid_upload_preserves_backup(self):
        self.store.install("youtube", HEADER + YOUTUBE)
        self.store.install(
            "youtube",
            HEADER + YOUTUBE.replace("private-value", "new-value"),
        )

        current = self.store.path("youtube").read_bytes()
        previous = self.store.previous_path("youtube").read_bytes()

        with self.assertRaises(CookieError):
            self.store.install("youtube", "invalid")

        self.assertEqual(
            self.store.path("youtube").read_bytes(), current
        )
        self.assertEqual(
            self.store.previous_path("youtube").read_bytes(), previous
        )

    def test_restore_swaps_versions(self):
        self.store.install("youtube", HEADER + YOUTUBE)
        original = self.store.path("youtube").read_bytes()

        self.store.install(
            "youtube",
            HEADER + YOUTUBE.replace("private-value", "new-value"),
        )

        newer = self.store.path("youtube").read_bytes()

        self.store.restore("youtube")

        self.assertEqual(
            self.store.path("youtube").read_bytes(), original
        )
        self.assertEqual(
            self.store.previous_path("youtube").read_bytes(), newer
        )

        self.store.restore("youtube")

        self.assertEqual(
            self.store.path("youtube").read_bytes(), newer
        )

    def test_remove_then_restore(self):
        self.store.install("youtube", HEADER + YOUTUBE)
        original = self.store.path("youtube").read_bytes()

        removed = self.store.remove("youtube")

        self.assertFalse(removed["installed"])
        self.assertTrue(removed["previous_available"])

        restored = self.store.restore("youtube")

        self.assertTrue(restored["installed"])
        self.assertFalse(restored["previous_available"])
        self.assertEqual(
            self.store.path("youtube").read_bytes(), original
        )

    def test_restore_without_backup_rejected(self):
        with self.assertRaises(CookieError):
            self.store.restore("youtube")

    def test_repeated_removal_preserves_backup(self):
        self.store.install("youtube", HEADER + YOUTUBE)
        self.store.remove("youtube")

        original = self.store.previous_path("youtube").read_bytes()

        self.store.remove("youtube")

        self.assertEqual(
            self.store.previous_path("youtube").read_bytes(),
            original,
        )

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

        with patch.dict(
            os.environ,
            {"ALLOW_COOKIE_MANAGEMENT": "true"},
        ):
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
        self.assertTrue(response.json["management_allowed"])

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

    def test_restore_endpoint(self):
        self.client.post(
            "/api/cookies/youtube",
            json={"content": HEADER + YOUTUBE},
            headers=self.headers,
        )

        self.client.delete(
            "/api/cookies/youtube",
            headers=self.headers,
        )

        response = self.client.post(
            "/api/cookies/youtube/restore",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["installed"])
        self.assertFalse(response.json["previous_available"])
        self.assertNotIn(b"private-value", response.data)

    def test_restore_requires_csrf(self):
        response = self.client.post(
            "/api/cookies/youtube/restore"
        )

        self.assertEqual(response.status_code, 403)

    def test_restore_without_backup(self):
        response = self.client.post(
            "/api/cookies/youtube/restore",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 400)

    def test_unknown_service(self):
        response = self.client.post(
            "/api/cookies/unknown",
            json={"content": HEADER + YOUTUBE},
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
