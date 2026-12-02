"""Daily authentication health scheduling."""

import os
import re

from datetime import datetime

from app.cookie_state import FAILURE_STATES


def schedule_settings():
    """Read and validate automatic testing settings."""

    enabled = os.environ.get(
        "COOKIE_TEST_ENABLED", "false"
    ).strip().lower()

    if enabled not in {
        "true", "false", "1", "0",
        "yes", "no", "on", "off",
    }:
        raise RuntimeError(
            "Invalid COOKIE_TEST_ENABLED configuration."
        )

    test_time = os.environ.get(
        "COOKIE_TEST_TIME", "09:00"
    ).strip()

    if not re.fullmatch(
        r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",
        test_time,
    ):
        raise RuntimeError(
            "COOKIE_TEST_TIME must use HH:MM format."
        )

    return {
        "enabled": enabled in {
            "true", "1", "yes", "on"
        },
        "time": test_time,
    }


class CookieScheduler:
    """Queue at most one scheduled test per service per day."""

    def __init__(self, health, cookies, settings=None):
        self.health = health
        self.cookies = cookies

        self.settings = (
            schedule_settings()
            if settings is None
            else settings
        )

        self.restart_retry = set()

    def recover(self):
        """Allow previously failed services to retry after restart."""

        self.restart_retry = {
            state["service"]
            for state in self.health.list_services()
            if state["confirmed_status"] in FAILURE_STATES
        }

    def completed(self, service):
        """Consume any restart retry after a completed test."""

        self.restart_retry.discard(service)

    def tick(self, now=None):
        """Queue due tests using the container's local timezone."""

        if not self.settings["enabled"]:
            return []

        if now is None:
            now = datetime.now().astimezone()

        if now.strftime("%H:%M") < self.settings["time"]:
            return []

        queued = []

        for state in self.health.list_services():
            service = state["service"]

            if state["suspended"]:
                continue

            if state["test_state"] != "idle":
                continue

            if not self.cookies.status(service)["installed"]:
                continue

            if (
                state["last_tested_at"]
                and service not in self.restart_retry
            ):
                last_test = datetime.fromisoformat(
                    state["last_tested_at"]
                ).astimezone(now.tzinfo)

                if last_test.date() >= now.date():
                    continue

            if self.health.request_test(
                service, automatic=True
            ):
                queued.append(service)
                self.restart_retry.discard(service)

        return queued
