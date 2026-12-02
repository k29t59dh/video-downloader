"""Offline tests for notification settings and delivery state."""

import os
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from app.jobs import JobStore
from app.notifications import (
    NotificationStore,
    NotificationError,
    validate_urls,
)
from app.web import create_app


URL = (
    "mailto://mail.lan:25"
    "?smtp=mail.lan"
    "&from=video-downloader@nas.lan"
    "&to=alerts@mail.lan"
)

SECRET_URL = "discord://123456789/example-secret-token"


class NotificationTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.jobs = JobStore(self.root / "state")
        self.notifications = NotificationStore(self.jobs)

    def save(self, urls=None):
        if urls is None:
            urls = [URL]

        with patch(
            "app.notifications.validate_urls",
            return_value=urls,
        ):
            return self.notifications.save(urls)

    def test_initial_state(self):
        state = self.notifications.public_status()

        self.assertFalse(state["configured"])
        self.assertEqual(state["severity"], "normal")
        self.assertEqual(state["test_state"], "idle")

    def test_local_smtp_url_validation(self):
        self.assertEqual(validate_urls([URL]), [URL])

    def test_invalid_url(self):
        with self.assertRaises(NotificationError):
            validate_urls(["not a notification URL"])

    def test_invalid_scheme(self):
        with self.assertRaises(NotificationError):
            validate_urls(["invalidscheme://example.com"])

    def test_empty_configuration(self):
        self.assertEqual(validate_urls([]), [])

    def test_save_and_retrieve(self):
        self.save()

        state = self.notifications.public_status(
            include_urls=True
        )

        self.assertEqual(state["urls"], [URL])
        self.assertTrue(state["configured"])

    def test_polling_excludes_urls(self):
        self.save([SECRET_URL])

        state = self.notifications.public_status()

        self.assertNotIn("urls", state)
        self.assertNotIn("example-secret-token", str(state))

    def test_persistence(self):
        self.save()

        reopened = NotificationStore(
            JobStore(self.root / "state")
        )

        self.assertEqual(
            reopened.snapshot()["urls"], [URL]
        )

    def test_clear_configuration(self):
        self.save()
        self.save([])

        self.assertFalse(
            self.notifications.public_status()["configured"]
        )

    def test_missing_configuration_cannot_send_test(self):
        with self.assertRaises(NotificationError):
            self.notifications.request_test()

    def test_queue_and_claim(self):
        self.save()

        self.assertTrue(
            self.notifications.request_test()
        )

        self.assertFalse(
            self.notifications.request_test()
        )

        configuration = self.notifications.claim_test()

        self.assertEqual(configuration["urls"], [URL])
        self.assertIsNone(self.notifications.claim_test())

        self.assertEqual(
            self.notifications.public_status()["test_state"],
            "running",
        )

    def test_successful_delivery(self):
        self.save()
        self.notifications.request_test()

        configuration = self.notifications.claim_test()

        self.notifications.finish(
            "test", True, configuration["revision"]
        )

        state = self.notifications.public_status()

        self.assertEqual(state["last_status"], "sent")
        self.assertEqual(state["test_state"], "idle")
        self.assertEqual(state["severity"], "normal")

    def test_failed_delivery(self):
        self.save()

        revision = self.notifications.snapshot()["revision"]

        self.notifications.finish("failure", False, revision)

        state = self.notifications.public_status()

        self.assertEqual(state["last_status"], "failed")
        self.assertEqual(state["severity"], "error")

    def test_configuration_change_clears_delivery_result(self):
        self.save()

        revision = self.notifications.snapshot()["revision"]

        self.notifications.finish("failure", False, revision)

        self.save([SECRET_URL])

        state = self.notifications.public_status()

        self.assertIsNone(state["last_status"])
        self.assertEqual(state["severity"], "normal")

    def test_obsolete_delivery_result_ignored(self):
        self.save()

        revision = self.notifications.snapshot()["revision"]

        self.save([SECRET_URL])

        self.assertFalse(
            self.notifications.finish(
                "test", True, revision
            )
        )

        self.assertIsNone(
            self.notifications.public_status()["last_status"]
        )

    def test_unchanged_configuration_preserves_result(self):
        self.save()

        revision = self.notifications.snapshot()["revision"]

        self.notifications.finish("test", True, revision)

        self.save()

        self.assertEqual(
            self.notifications.public_status()["last_status"],
            "sent",
        )

    def test_restart_recovers_interrupted_test(self):
        self.save()
        self.notifications.request_test()
        self.notifications.claim_test()

        self.notifications.recover()

        self.assertEqual(
            self.notifications.public_status()["test_state"],
            "queued",
        )


class NotificationAPITests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)

        with patch.dict(
            os.environ,
            {"COOKIE_TEST_ENABLED": "false"},
        ):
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

    def save(self):
        with patch(
            "app.notifications.validate_urls",
            return_value=[SECRET_URL],
        ):
            return self.client.put(
                "/api/notifications",
                headers=self.headers,
                json={"urls": [SECRET_URL]},
            )

    def test_settings_returns_saved_urls(self):
        self.assertEqual(self.save().status_code, 200)

        result = self.client.get("/api/notifications")

        self.assertEqual(result.json["urls"], [SECRET_URL])

    def test_polling_does_not_return_credentials(self):
        self.save()

        result = self.client.get("/api/jobs")

        self.assertEqual(result.status_code, 200)

        self.assertNotIn(
            b"example-secret-token", result.data
        )

        self.assertTrue(
            result.json["notifications"]["configured"]
        )

    def test_save_requires_csrf(self):
        result = self.client.put(
            "/api/notifications",
            json={"urls": [URL]},
        )

        self.assertEqual(result.status_code, 403)

    def test_queue_test(self):
        self.save()

        result = self.client.post(
            "/api/notifications/test",
            headers=self.headers,
        )

        self.assertEqual(result.status_code, 202)

    def test_duplicate_test_rejected(self):
        self.save()

        for expected in (202, 409):
            result = self.client.post(
                "/api/notifications/test",
                headers=self.headers,
            )

            self.assertEqual(result.status_code, expected)

    def test_test_requires_csrf(self):
        self.save()

        result = self.client.post(
            "/api/notifications/test"
        )

        self.assertEqual(result.status_code, 403)

    def test_missing_configuration_rejected(self):
        result = self.client.post(
            "/api/notifications/test",
            headers=self.headers,
        )

        self.assertEqual(result.status_code, 400)


if __name__ == "__main__":
    unittest.main()
