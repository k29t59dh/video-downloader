"""Offline tests for authentication health probes."""

import tempfile
import unittest

from pathlib import Path
from unittest.mock import Mock

from app.cookies import CookieStore
from app.cookie_health import (
    build_probe,
    classify_probe,
    test_cookies,
)


HEADER = "# Netscape HTTP Cookie File\n\n"

YOUTUBE = (
    ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tprivate-value\n"
)

TWITTER = (
    ".x.com\tTRUE\t/\tTRUE\t0\tauth_token\tprivate-value\n"
)

YOUTUBE_REJECTED = (
    1, False, "ERROR: Sign in to confirm your age."
)

TWITTER_REJECTED = (
    16, False, "AuthenticationError: Login required"
)

SUCCESS = (0, True, "")


class CookieHealthTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.store = CookieStore(self.root)

    def test_youtube_command(self):
        command = build_probe("youtube", "/tmp/cookies.txt")

        self.assertIn("--skip-download", command)
        self.assertIn("--simulate", command)
        self.assertIn("--ignore-config", command)
        self.assertIn("--cookies", command)

    def test_twitter_command(self):
        command = build_probe("twitter", "/tmp/cookies.txt")

        self.assertIn("--simulate", command)
        self.assertIn("--config-ignore", command)
        self.assertIn("--post-range", command)

    def test_anonymous_command(self):
        for service in ("youtube", "twitter"):
            self.assertNotIn(
                "--cookies", build_probe(service)
            )

    def test_valid_youtube(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        runner = Mock(
            side_effect=[SUCCESS, YOUTUBE_REJECTED]
        )

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(result["status"], "valid")
        self.assertEqual(runner.call_count, 2)

    def test_valid_twitter(self):
        self.store.install("twitter", HEADER + TWITTER)

        runner = Mock(
            side_effect=[SUCCESS, TWITTER_REJECTED]
        )

        result = test_cookies(
            self.store, "twitter", runner
        )

        self.assertEqual(result["status"], "valid")

    def test_empty_twitter_bookmarks(self):
        self.store.install("twitter", HEADER + TWITTER)

        runner = Mock(
            side_effect=[
                (0, False, ""),
                TWITTER_REJECTED,
            ]
        )

        result = test_cookies(
            self.store, "twitter", runner
        )

        self.assertEqual(result["status"], "valid")

    def test_rejected_youtube(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        runner = Mock(
            side_effect=[
                YOUTUBE_REJECTED,
                YOUTUBE_REJECTED,
            ]
        )

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(result["status"], "rejected")

    def test_rejected_twitter(self):
        self.store.install("twitter", HEADER + TWITTER)

        runner = Mock(
            side_effect=[
                TWITTER_REJECTED,
                TWITTER_REJECTED,
            ]
        )

        result = test_cookies(
            self.store, "twitter", runner
        )

        self.assertEqual(result["status"], "rejected")

    def test_public_resource_not_proof_of_authentication(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        runner = Mock(
            side_effect=[SUCCESS, SUCCESS]
        )

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(
            result["status"], "inconclusive"
        )

    def test_network_failure(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        runner = Mock(
            return_value=(1, False, "Connection reset")
        )

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(
            result["status"], "inconclusive"
        )

        runner.assert_called_once()

    def test_timeout(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        runner = Mock(return_value=(None, False, ""))

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(
            result["status"], "inconclusive"
        )

    def test_rate_limit_not_authentication_failure(self):
        self.assertEqual(
            classify_probe(
                "twitter",
                (16, False, "Login required: HTTP 429"),
            ),
            "inconclusive",
        )

    def test_missing_cookie_file(self):
        runner = Mock()

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(result["status"], "missing")
        runner.assert_not_called()

    def test_unreadable_cookie_file(self):
        from unittest.mock import patch

        self.store.install("youtube", HEADER + YOUTUBE)

        runner = Mock()

        with patch.object(
            self.store,
            "read_private",
            side_effect=PermissionError("Permission denied"),
        ):
            result = test_cookies(
                self.store, "youtube", runner
            )

        self.assertEqual(result["status"], "unreadable")
        runner.assert_not_called()

    def test_cookie_symlink_is_not_followed(self):
        target = self.root / "unrelated.txt"
        target.write_text("private data")

        self.store.path("youtube").symlink_to(target)

        runner = Mock()

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(result["status"], "unreadable")
        runner.assert_not_called()
        self.assertEqual(target.read_text(), "private data")

    def test_invalid_cookie_file(self):
        self.store.path("youtube").write_text("invalid")

        runner = Mock()

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(
            result["status"], "invalid_file"
        )

        runner.assert_not_called()

    def test_original_cookie_file_unchanged(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        path = self.store.path("youtube")
        original = path.read_bytes()
        modified = path.stat().st_mtime_ns
        snapshots = []

        def runner(command):
            if "--cookies" not in command:
                return YOUTUBE_REJECTED

            snapshot = Path(
                command[command.index("--cookies") + 1]
            )

            snapshots.append(snapshot)

            self.assertNotEqual(snapshot, path)
            self.assertEqual(
                snapshot.stat().st_mode & 0o777,
                0o600,
            )

            snapshot.write_text("modified by downloader")

            return SUCCESS

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(result["status"], "valid")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(
            path.stat().st_mtime_ns, modified
        )

        self.assertFalse(snapshots[0].exists())

    def test_replacement_during_test(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        def runner(command):
            if "--cookies" not in command:
                return YOUTUBE_REJECTED

            self.store.install(
                "youtube",
                HEADER + YOUTUBE.replace(
                    "private-value", "replacement"
                ),
            )

            return SUCCESS

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertEqual(
            result["status"], "inconclusive"
        )

    def test_raw_diagnostics_not_returned(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        runner = Mock(
            return_value=(
                1, False, "private-value"
            )
        )

        result = test_cookies(
            self.store, "youtube", runner
        )

        self.assertNotIn("private-value", str(result))

    def test_fingerprint_changes_after_replacement(self):
        self.store.install("youtube", HEADER + YOUTUBE)

        first = test_cookies(
            self.store,
            "youtube",
            Mock(side_effect=[
                SUCCESS, YOUTUBE_REJECTED
            ]),
        )

        self.store.install(
            "youtube",
            HEADER + YOUTUBE.replace(
                "private-value", "replacement"
            ),
        )

        second = test_cookies(
            self.store,
            "youtube",
            Mock(side_effect=[
                SUCCESS, YOUTUBE_REJECTED
            ]),
        )

        self.assertNotEqual(
            first["fingerprint"],
            second["fingerprint"],
        )


if __name__ == "__main__":
    unittest.main()
