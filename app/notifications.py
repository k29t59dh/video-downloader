"""Persistent Apprise configuration and notification delivery."""

import json
import re
import subprocess
import sys
import tempfile
import time

from app.jobs import timestamp


MAX_DESTINATIONS = 10
MAX_URL_LENGTH = 4096
DELIVERY_TIMEOUT = 45


class NotificationError(ValueError):
    """Invalid notification configuration or operation."""


VALIDATION_SCRIPT = """
import json
import logging
import sys

logging.disable(logging.CRITICAL)

import apprise

try:
    client = apprise.Apprise()

    for url in json.load(sys.stdin):
        if not client.add(url):
            sys.exit(1)

    sys.exit(0)

except Exception:
    sys.exit(1)
"""


def validate_urls(urls):
    """Validate notification destinations without sending anything."""

    if not isinstance(urls, list):
        raise NotificationError("Expected a list of Apprise URLs.")

    if len(urls) > MAX_DESTINATIONS:
        raise NotificationError(
            "At most ten notification destinations are supported."
        )

    cleaned = []

    for url in urls:
        if not isinstance(url, str):
            raise NotificationError("Invalid Apprise URL.")

        url = url.strip()

        if (
            not url
            or len(url) > MAX_URL_LENGTH
            or any(ord(c) < 32 or ord(c) == 127 for c in url)
            or not re.match(
                r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url
            )
        ):
            raise NotificationError("Invalid Apprise URL.")

        if url not in cleaned:
            cleaned.append(url)

    if not cleaned:
        return []

    try:
        result = subprocess.run(
            [sys.executable, "-c", VALIDATION_SCRIPT],
            input=json.dumps(cleaned).encode("utf-8"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        raise NotificationError(
            "Notification configuration could not be validated."
        ) from None

    if result.returncode != 0:
        raise NotificationError(
            "Unsupported or invalid Apprise URL."
        )

    return cleaned


class NotificationStore:
    """Store notification settings and delivery results."""

    def __init__(self, jobs):
        self.jobs = jobs

        with jobs.connection() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    urls TEXT NOT NULL DEFAULT '[]',
                    revision INTEGER NOT NULL DEFAULT 0,
                    test_state TEXT NOT NULL DEFAULT 'idle'
                        CHECK (
                            test_state IN (
                                'idle', 'queued', 'running'
                            )
                        ),
                    last_status TEXT,
                    last_attempt_at TEXT,
                    last_event TEXT
                )
            """)

            connection.execute("""
                INSERT OR IGNORE INTO notifications (id)
                VALUES (1)
            """)

    def snapshot(self):
        with self.jobs.connection() as connection:
            row = connection.execute("""
                SELECT * FROM notifications WHERE id = 1
            """).fetchone()

        result = dict(row)
        result.pop("id")
        result["urls"] = json.loads(result["urls"])

        return result

    def public_status(self, include_urls=False):
        """Exclude destination URLs from routine polling."""

        state = self.snapshot()

        state["configured"] = bool(state["urls"])
        state["destination_count"] = len(state["urls"])

        state["severity"] = (
            "error"
            if state["configured"]
            and state["last_status"] == "failed"
            else "normal"
        )

        if not include_urls:
            state.pop("urls")

        return state

    def save(self, urls):
        urls = validate_urls(urls)

        encoded = json.dumps(urls)

        with self.jobs.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            current = connection.execute("""
                SELECT urls FROM notifications WHERE id = 1
            """).fetchone()["urls"]

            if json.loads(current) != urls:
                connection.execute("""
                    UPDATE notifications
                    SET urls = ?,
                        revision = revision + 1,
                        last_status = NULL,
                        last_attempt_at = NULL,
                        last_event = NULL,
                        test_state = 'idle'
                    WHERE id = 1
                """, (encoded,))

        return self.public_status(include_urls=True)

    def request_test(self):
        with self.jobs.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT urls FROM notifications WHERE id = 1
            """).fetchone()

            if not json.loads(row["urls"]):
                raise NotificationError(
                    "No notification destinations configured."
                )

            result = connection.execute("""
                UPDATE notifications
                SET test_state = 'queued'
                WHERE id = 1 AND test_state = 'idle'
            """)

            return result.rowcount == 1

    def claim_test(self):
        with self.jobs.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            result = connection.execute("""
                UPDATE notifications
                SET test_state = 'running'
                WHERE id = 1 AND test_state = 'queued'
            """)

            if result.rowcount != 1:
                return None

            row = connection.execute("""
                SELECT urls, revision
                FROM notifications WHERE id = 1
            """).fetchone()

            return {
                "urls": json.loads(row["urls"]),
                "revision": row["revision"],
            }

    def finish(self, event, success, revision):
        """Ignore results for superseded configurations."""

        with self.jobs.connection() as connection:
            result = connection.execute("""
                UPDATE notifications
                SET last_status = ?,
                    last_attempt_at = ?,
                    last_event = ?,
                    test_state = CASE
                        WHEN ? = 'test' THEN 'idle'
                        ELSE test_state
                    END
                WHERE id = 1 AND revision = ?
            """, (
                "sent" if success else "failed",
                timestamp(),
                event,
                event,
                revision,
            ))

            return result.rowcount == 1

    def recover(self):
        with self.jobs.connection() as connection:
            connection.execute("""
                UPDATE notifications
                SET test_state = 'queued'
                WHERE id = 1 AND test_state = 'running'
            """)


DELIVERY_SCRIPT = """
import json
import logging
import sys

logging.disable(logging.CRITICAL)

import apprise

try:
    payload = json.load(sys.stdin)

    client = apprise.Apprise()

    for url in payload["urls"]:
        if not client.add(url):
            sys.exit(1)

    result = client.notify(
        title=payload["title"],
        body=payload["body"],
    )

    sys.exit(0 if bool(result) else 1)

except Exception:
    sys.exit(1)
"""


def deliver(urls, title, body, stop_event=None):
    """Send notifications with bounded execution time."""

    from app.worker import terminate_process_group

    if not urls:
        return False

    if stop_event is not None and stop_event.is_set():
        return False

    payload = json.dumps({
        "urls": urls,
        "title": title,
        "body": body,
    }).encode("utf-8")

    # Secrets are passed through private stdin, never argv.
    with tempfile.TemporaryFile() as input_file:
        input_file.write(payload)
        input_file.seek(0)

        process = subprocess.Popen(
            [sys.executable, "-c", DELIVERY_SCRIPT],
            stdin=input_file,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

        try:
            deadline = time.monotonic() + DELIVERY_TIMEOUT

            while True:
                if stop_event is not None and stop_event.is_set():
                    return False

                remaining = deadline - time.monotonic()

                if remaining <= 0:
                    return False

                try:
                    return process.wait(
                        timeout=min(0.25, remaining)
                    ) == 0

                except subprocess.TimeoutExpired:
                    continue

        finally:
            terminate_process_group(process)
