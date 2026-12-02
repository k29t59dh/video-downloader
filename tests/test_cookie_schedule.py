"""Offline tests for daily authentication scheduling."""

import os
import tempfile
import unittest

from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

from app.cookies import CookieStore
from app.cookie_state import CookieHealthStore
from app.cookie_schedule import (
    CookieScheduler,
    schedule_settings,
)
from app.jobs import JobStore


LOCAL = timezone(timedelta(hours=-5))

CONTENT = (
    "# Netscape HTTP Cookie File\n\n"
    ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tprivate-value\n"
)


class ScheduleTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.cookies = CookieStore(self.root)
        self.jobs = JobStore(self.root / "state")
        self.health = CookieHealthStore(self.jobs)

        self.cookies.install("youtube", CONTENT)

        self.scheduler = self.make_scheduler()

    def make_scheduler(self, enabled=True, time="09:00"):
        return CookieScheduler(
            self.health,
            self.cookies,
            settings={
                "enabled": enabled,
                "time": time,
            },
        )

    def now(self, day=2, hour=9, minute=0):
        return datetime(
            2026, 12, day, hour, minute,
            tzinfo=LOCAL,
        )

    def complete(self, status, now, service="youtube"):
        state = self.health.get(service)

        if state["test_state"] == "idle":
            self.health.request_test(service)

        self.assertEqual(
            self.health.claim_next(), service
        )

        with patch(
            "app.cookie_state.timestamp",
            return_value=now.isoformat(),
        ):
            event = self.health.finish({
                "service": service,
                "status": status,
                "fingerprint": "test-fingerprint",
            })

        self.scheduler.completed(service)

        return event

    def test_default_disabled(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                schedule_settings(),
                {"enabled": False, "time": "09:00"},
            )

    def test_custom_settings(self):
        with patch.dict(os.environ, {
            "COOKIE_TEST_ENABLED": "true",
            "COOKIE_TEST_TIME": "14:30",
        }):
            self.assertEqual(
                schedule_settings(),
                {"enabled": True, "time": "14:30"},
            )

    def test_invalid_enabled_setting(self):
        with patch.dict(os.environ, {
            "COOKIE_TEST_ENABLED": "sometimes",
        }):
            with self.assertRaises(RuntimeError):
                schedule_settings()

    def test_invalid_time_setting(self):
        for value in ("25:00", "9:00", "09:60", "abc"):
            with self.subTest(value=value):
                with patch.dict(os.environ, {
                    "COOKIE_TEST_TIME": value,
                }):
                    with self.assertRaises(RuntimeError):
                        schedule_settings()

    def test_disabled_scheduler(self):
        scheduler = self.make_scheduler(enabled=False)

        self.assertEqual(
            scheduler.tick(self.now()), []
        )

    def test_before_scheduled_time(self):
        self.assertEqual(
            self.scheduler.tick(
                self.now(hour=8, minute=59)
            ),
            [],
        )

    def test_at_scheduled_time(self):
        self.assertEqual(
            self.scheduler.tick(self.now()),
            ["youtube"],
        )

    def test_missed_time_caught_up(self):
        self.assertEqual(
            self.scheduler.tick(self.now(hour=14)),
            ["youtube"],
        )

    def test_custom_schedule(self):
        scheduler = self.make_scheduler(time="14:30")

        self.assertEqual(
            scheduler.tick(
                self.now(hour=14, minute=29)
            ),
            [],
        )

        self.assertEqual(
            scheduler.tick(
                self.now(hour=14, minute=30)
            ),
            ["youtube"],
        )

    def test_no_duplicate_queued_test(self):
        self.scheduler.tick(self.now())

        self.assertEqual(
            self.scheduler.tick(self.now()), []
        )

    def test_no_duplicate_running_test(self):
        self.scheduler.tick(self.now())
        self.health.claim_next()

        self.assertEqual(
            self.scheduler.tick(self.now()), []
        )

    def test_only_once_per_day(self):
        self.scheduler.tick(self.now())

        self.complete("valid", self.now())

        self.assertEqual(
            self.scheduler.tick(self.now(hour=14)),
            [],
        )

    def test_next_day(self):
        self.complete("valid", self.now())

        self.assertEqual(
            self.scheduler.tick(self.now(day=3)),
            ["youtube"],
        )

    def test_manual_success_counts_today(self):
        self.complete(
            "valid",
            self.now(hour=8),
        )

        self.assertEqual(
            self.scheduler.tick(self.now()), []
        )

    def test_inconclusive_retries_next_day(self):
        self.complete("inconclusive", self.now())

        self.assertEqual(
            self.scheduler.tick(self.now(hour=12)),
            [],
        )

        self.assertEqual(
            self.scheduler.tick(self.now(day=3)),
            ["youtube"],
        )

    def test_missing_cookie_file_skipped(self):
        self.cookies.remove("youtube")

        self.assertEqual(
            self.scheduler.tick(self.now()), []
        )

    def test_failure_suspends_future_days(self):
        self.complete("rejected", self.now())

        self.assertEqual(
            self.scheduler.tick(self.now(day=3)),
            [],
        )

    def test_manual_recovery_resumes_schedule(self):
        self.complete("rejected", self.now())

        self.complete(
            "valid",
            self.now(hour=10),
        )

        self.assertEqual(
            self.scheduler.tick(self.now(day=3)),
            ["youtube"],
        )

    def test_restart_after_success_does_not_duplicate(self):
        self.complete("valid", self.now())

        self.health.recover_interrupted()

        restarted = self.make_scheduler()
        restarted.recover()

        self.assertEqual(
            restarted.tick(self.now(hour=12)),
            [],
        )

    def test_restart_after_failure_retries_same_day(self):
        self.assertEqual(
            self.complete("rejected", self.now()),
            "failure",
        )

        self.health.recover_interrupted()

        self.scheduler = self.make_scheduler()
        self.scheduler.recover()

        self.assertEqual(
            self.scheduler.tick(self.now(hour=12)),
            ["youtube"],
        )

        self.assertEqual(
            self.complete(
                "rejected",
                self.now(hour=12),
            ),
            "failure",
        )

        self.assertEqual(
            self.scheduler.tick(self.now(hour=13)),
            [],
        )

    def test_restart_after_failure_before_schedule(self):
        self.complete(
            "rejected",
            self.now(hour=7),
        )

        self.health.recover_interrupted()

        restarted = self.make_scheduler()
        restarted.recover()

        self.assertEqual(
            restarted.tick(self.now(hour=8)),
            [],
        )

        self.assertEqual(
            restarted.tick(self.now()),
            ["youtube"],
        )

    def test_restart_followed_by_manual_success(self):
        self.complete(
            "rejected",
            self.now(hour=7),
        )

        self.health.recover_interrupted()

        self.scheduler = self.make_scheduler()
        self.scheduler.recover()

        self.complete(
            "valid",
            self.now(hour=8),
        )

        self.assertEqual(
            self.scheduler.tick(self.now()), []
        )

    def test_services_independent(self):
        self.cookies.install(
            "twitter",
            CONTENT.replace(
                ".youtube.com", ".x.com"
            ),
        )

        self.complete("rejected", self.now())

        self.assertEqual(
            self.scheduler.tick(self.now(day=3)),
            ["twitter"],
        )

    def test_utc_timestamp_uses_local_date(self):
        # December 3 at 02:00 UTC is December 2
        # at 21:00 in the configured local timezone.
        completed = datetime(
            2026, 12, 3, 2, 0,
            tzinfo=timezone.utc,
        )

        self.complete("valid", completed)

        self.assertEqual(
            self.scheduler.tick(
                self.now(day=2, hour=22)
            ),
            [],
        )

        self.assertEqual(
            self.scheduler.tick(self.now(day=3)),
            ["youtube"],
        )


if __name__ == "__main__":
    unittest.main()
