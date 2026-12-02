"""Offline tests for persistent authentication health state."""

import tempfile
import unittest

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.cookies import CookieError
from app.cookie_state import CookieHealthStore
from app.jobs import JobStore


class CookieStateTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.jobs = JobStore(self.root / "state")
        self.health = CookieHealthStore(self.jobs)

    def complete(self, status, service="youtube"):
        self.assertTrue(
            self.health.request_test(service)
        )

        self.assertEqual(
            self.health.claim_next(), service
        )

        return self.health.finish({
            "service": service,
            "status": status,
            "fingerprint": "test-fingerprint",
        })

    def test_initial_state(self):
        services = self.health.list_services()

        self.assertEqual(len(services), 2)

        for service in services:
            self.assertIsNone(service["status"])
            self.assertEqual(service["test_state"], "idle")
            self.assertFalse(service["suspended"])
            self.assertFalse(service["failure_active"])

    def test_request_and_claim(self):
        self.assertTrue(
            self.health.request_test("youtube")
        )

        self.assertEqual(
            self.health.get("youtube")["test_state"],
            "queued",
        )

        self.assertEqual(
            self.health.claim_next(), "youtube"
        )

        self.assertEqual(
            self.health.get("youtube")["test_state"],
            "running",
        )

    def test_duplicate_requests_rejected(self):
        self.assertTrue(
            self.health.request_test("youtube")
        )

        self.assertFalse(
            self.health.request_test("youtube")
        )

        self.health.claim_next()

        self.assertFalse(
            self.health.request_test("youtube")
        )

    def test_concurrent_requests(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda _: self.health.request_test("youtube"),
                range(8),
            ))

        self.assertEqual(sum(results), 1)

    def test_only_one_running_test(self):
        self.health.request_test("youtube")
        self.health.request_test("twitter")

        self.assertIsNotNone(self.health.claim_next())
        self.assertIsNone(self.health.claim_next())

    def test_successful_test(self):
        self.assertIsNone(self.complete("valid"))

        result = self.health.get("youtube")

        self.assertEqual(result["status"], "valid")
        self.assertIsNotNone(result["last_tested_at"])
        self.assertIsNotNone(result["last_success_at"])
        self.assertFalse(result["suspended"])
        self.assertFalse(result["failure_active"])

    def test_failure_suspends_automatic_tests(self):
        self.assertEqual(
            self.complete("rejected"), "failure"
        )

        result = self.health.get("youtube")

        self.assertTrue(result["suspended"])
        self.assertTrue(result["failure_active"])

        self.assertFalse(
            self.health.request_test(
                "youtube", automatic=True
            )
        )

    def test_invalid_file_suspends_automatic_tests(self):
        self.assertEqual(
            self.complete("invalid_file"), "failure"
        )

        self.assertTrue(
            self.health.get("youtube")["suspended"]
        )

    def test_unreadable_file_suspends_automatic_tests(self):
        self.assertEqual(
            self.complete("unreadable"), "failure"
        )

        result = self.health.get("youtube")

        self.assertTrue(result["suspended"])
        self.assertTrue(result["failure_active"])

        self.assertFalse(
            self.health.request_test(
                "youtube", automatic=True
            )
        )

    def test_manual_test_allowed_when_suspended(self):
        self.complete("rejected")

        self.assertTrue(
            self.health.request_test("youtube")
        )

    def test_manual_failure_suppresses_duplicate_event(self):
        self.complete("rejected")

        self.assertIsNone(self.complete("rejected"))

        self.assertTrue(
            self.health.get("youtube")["suspended"]
        )

    def test_manual_success_resumes_automatic_tests(self):
        self.complete("rejected")

        self.assertEqual(
            self.complete("valid"), "recovery"
        )

        result = self.health.get("youtube")

        self.assertFalse(result["suspended"])
        self.assertFalse(result["failure_active"])

        self.assertTrue(
            self.health.request_test(
                "youtube", automatic=True
            )
        )

    def test_inconclusive_does_not_suspend(self):
        self.assertIsNone(self.complete("inconclusive"))

        result = self.health.get("youtube")

        self.assertFalse(result["suspended"])
        self.assertFalse(result["failure_active"])

    def test_inconclusive_does_not_clear_failure(self):
        self.complete("rejected")
        self.complete("inconclusive")

        result = self.health.get("youtube")

        self.assertTrue(result["suspended"])
        self.assertTrue(result["failure_active"])

    def test_last_success_preserved_after_failure(self):
        self.complete("valid")

        previous = self.health.get("youtube")[
            "last_success_at"
        ]

        self.complete("rejected")

        self.assertEqual(
            self.health.get("youtube")["last_success_at"],
            previous,
        )

    def test_services_independent(self):
        self.complete("rejected", "youtube")

        self.assertFalse(
            self.health.get("twitter")["suspended"]
        )

        self.assertTrue(
            self.health.request_test(
                "twitter", automatic=True
            )
        )

    def test_restart_resumes_automatic_testing(self):
        self.complete("rejected")

        self.health.recover_interrupted()

        result = self.health.get("youtube")

        self.assertFalse(result["suspended"])
        self.assertFalse(result["failure_active"])
        self.assertEqual(result["status"], "rejected")

        self.assertTrue(
            self.health.request_test(
                "youtube", automatic=True
            )
        )

    def test_restart_allows_new_failure_event(self):
        self.complete("rejected")
        self.health.recover_interrupted()

        self.assertEqual(
            self.complete("rejected"), "failure"
        )

        self.assertTrue(
            self.health.get("youtube")["suspended"]
        )

    def test_interrupted_test_recovered(self):
        self.health.request_test("youtube")
        self.health.claim_next()

        self.health.recover_interrupted()

        self.assertEqual(
            self.health.get("youtube")["test_state"],
            "queued",
        )

        self.assertEqual(
            self.health.claim_next(), "youtube"
        )

    def test_explicit_requeue(self):
        self.health.request_test("youtube")
        self.health.claim_next()

        self.health.requeue("youtube")

        self.assertEqual(
            self.health.get("youtube")["test_state"],
            "queued",
        )

    def test_persistence(self):
        self.complete("valid")

        reopened = CookieHealthStore(
            JobStore(self.root / "state")
        )

        self.assertEqual(
            reopened.get("youtube"),
            self.health.get("youtube"),
        )

    def test_unknown_service_rejected(self):
        with self.assertRaises(CookieError):
            self.health.request_test("unknown")

    def test_finish_unclaimed_test_rejected(self):
        with self.assertRaises(CookieError):
            self.health.finish({
                "service": "youtube",
                "status": "valid",
            })

    def test_download_history_unaffected(self):
        self.complete("valid")

        self.assertEqual(self.jobs.list_jobs(), [])

        self.jobs.remove_history()

        self.assertEqual(
            self.health.get("youtube")["status"],
            "valid",
        )


if __name__ == "__main__":
    unittest.main()
