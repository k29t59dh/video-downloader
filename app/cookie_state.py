"""Persistent authentication health state."""

import hashlib

from app.cookies import SERVICES, CookieError
from app.cookie_health import RESULT_MESSAGES
from app.jobs import timestamp


FAILURE_STATES = {"rejected", "invalid_file", "unreadable"}


class CookieHealthStore:
    """Store authentication test requests and results."""

    def __init__(self, store):
        self.store = store

        with self.store.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            connection.execute("""
                CREATE TABLE IF NOT EXISTS cookie_health (
                    service TEXT PRIMARY KEY,
                    status TEXT,
                    message TEXT,
                    fingerprint TEXT,
                    last_tested_at TEXT,
                    last_success_at TEXT,
                    test_state TEXT NOT NULL DEFAULT 'idle'
                        CHECK (
                            test_state IN (
                                'idle', 'queued', 'running'
                            )
                        ),
                    requested_at TEXT,
                    suspended INTEGER NOT NULL DEFAULT 0,
                    failure_active INTEGER NOT NULL DEFAULT 0
                )
            """)

            columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(cookie_health)"
                )
            }

            for column in (
                "confirmed_status",
                "confirmed_fingerprint",
            ):
                if column not in columns:
                    connection.execute(
                        f"ALTER TABLE cookie_health ADD COLUMN {column} TEXT"
                    )

            connection.executemany("""
                INSERT OR IGNORE INTO cookie_health (service)
                VALUES (?)
            """, [(service,) for service in SERVICES])

    @staticmethod
    def validate_service(service):
        if service not in SERVICES:
            raise CookieError("Unknown cookie service.")

    @staticmethod
    def decode(row):
        result = dict(row)

        for field in ("suspended", "failure_active"):
            result[field] = bool(result[field])

        return result

    def get(self, service):
        self.validate_service(service)

        with self.store.connection() as connection:
            row = connection.execute("""
                SELECT * FROM cookie_health
                WHERE service = ?
            """, (service,)).fetchone()

        return self.decode(row)

    def list_services(self):
        with self.store.connection() as connection:
            rows = connection.execute("""
                SELECT * FROM cookie_health
                ORDER BY service
            """).fetchall()

        return [self.decode(row) for row in rows]

    def public_status(self, cookie_store, management_allowed=False):
        """Return cookie health without credentials or fingerprints."""

        states = {
            state["service"]: state
            for state in self.list_services()
        }

        services = cookie_store.list_services()
        overall = "normal"

        for service in services:
            name = service["service"]
            state = states[name]

            current = None
            unreadable = False

            if service["installed"]:
                try:
                    content = cookie_store.read_private(
                        cookie_store.path(name)
                    )

                    if content is not None:
                        current = hashlib.sha256(content).hexdigest()

                except (OSError, CookieError):
                    unreadable = True

            severity = "normal"
            status = None
            description = "No cookies installed."
            last_tested = None

            if service["installed"]:
                severity = "warning"

                if unreadable:
                    severity = "error"
                    status = "unreadable"
                    description = "Cookie file could not be read."

                elif current is None:
                    status = "untested"
                    description = "Cookie file awaiting verification."

                elif (
                    state["confirmed_fingerprint"] == current
                    and state["confirmed_status"] in FAILURE_STATES
                ):
                    severity = "error"
                    status = state["confirmed_status"]
                    description = RESULT_MESSAGES[status]

                elif state["fingerprint"] != current:
                    status = "untested"

                    description = (
                        "Cookie file changed. Verification required."
                        if state["last_tested_at"]
                        else "Authentication not yet tested."
                    )

                elif state["status"] == "valid":
                    severity = "normal"
                    status = "valid"
                    description = RESULT_MESSAGES[status]

                else:
                    status = state["status"] or "untested"
                    description = (
                        state["message"]
                        or "Authentication not yet tested."
                    )

                if state["fingerprint"] == current:
                    last_tested = state["last_tested_at"]

            if severity == "error":
                overall = "error"
            elif severity == "warning" and overall == "normal":
                overall = "warning"

            service["health"] = {
                "severity": severity,
                "status": status,
                "message": description,
                "last_tested_at": last_tested,
                "last_success_at": state["last_success_at"],
                "test_state": state["test_state"],
                "suspended": state["suspended"],
            }

            if not management_allowed:
                service.pop("previous_available", None)
                service.pop("previous_modified_at", None)

        return {
            "services": services,
            "management_allowed": management_allowed,
            "severity": overall,
        }

    def request_test(self, service, automatic=False):
        """Queue one test, rejecting duplicate requests."""

        self.validate_service(service)

        with self.store.connection() as connection:
            result = connection.execute("""
                UPDATE cookie_health
                SET test_state = 'queued',
                    requested_at = ?
                WHERE service = ?
                    AND test_state = 'idle'
                    AND (? = 0 OR suspended = 0)
            """, (
                timestamp(),
                service,
                int(automatic),
            ))

            return result.rowcount == 1

    def claim_next(self):
        """Claim the oldest pending authentication test."""

        with self.store.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            running = connection.execute("""
                SELECT service FROM cookie_health
                WHERE test_state = 'running'
                LIMIT 1
            """).fetchone()

            if running is not None:
                return None

            row = connection.execute("""
                SELECT service FROM cookie_health
                WHERE test_state = 'queued'
                ORDER BY requested_at, service
                LIMIT 1
            """).fetchone()

            if row is None:
                return None

            service = row["service"]

            connection.execute("""
                UPDATE cookie_health
                SET test_state = 'running'
                WHERE service = ?
            """, (service,))

            return service

    def finish(self, result):
        """Record a completed test and update failure flags."""

        service = result["service"]
        status = result["status"]

        self.validate_service(service)

        if status not in RESULT_MESSAGES:
            raise CookieError("Invalid authentication test result.")

        now = timestamp()

        with self.store.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            previous = connection.execute("""
                SELECT * FROM cookie_health
                WHERE service = ?
            """, (service,)).fetchone()

            if previous["test_state"] != "running":
                raise CookieError("Authentication test is not running.")

            suspended = previous["suspended"]
            failure_active = previous["failure_active"]
            last_success = previous["last_success_at"]

            event = None

            confirmed_status = previous["confirmed_status"]
            confirmed_fingerprint = previous["confirmed_fingerprint"]

            if status in FAILURE_STATES or status == "valid":
                confirmed_status = status
                confirmed_fingerprint = result.get("fingerprint")

            if status in FAILURE_STATES:
                suspended = 1

                if not failure_active:
                    event = "failure"

                failure_active = 1

            elif status == "valid":
                if failure_active:
                    event = "recovery"

                suspended = 0
                failure_active = 0
                last_success = now

            connection.execute("""
                UPDATE cookie_health
                SET status = ?,
                    message = ?,
                    fingerprint = ?,
                    last_tested_at = ?,
                    last_success_at = ?,
                    test_state = 'idle',
                    requested_at = NULL,
                    suspended = ?,
                    failure_active = ?,
                    confirmed_status = ?,
                    confirmed_fingerprint = ?
                WHERE service = ?
            """, (
                status,
                RESULT_MESSAGES[status],
                result.get("fingerprint"),
                now,
                last_success,
                suspended,
                failure_active,
                confirmed_status,
                confirmed_fingerprint,
                service,
            ))

            return event

    def recover_interrupted(self):
        """Reset automatic suspension and recover queued work.

        Call only at worker startup under the exclusive worker lock.
        """

        with self.store.connection() as connection:
            connection.execute("""
                UPDATE cookie_health
                SET suspended = 0,
                    failure_active = 0,
                    test_state = CASE
                        WHEN test_state = 'running'
                        THEN 'queued'
                        ELSE test_state
                    END
            """)

    def requeue(self, service):
        """Return an interrupted test to the queue."""

        self.validate_service(service)

        with self.store.connection() as connection:
            connection.execute("""
                UPDATE cookie_health
                SET test_state = 'queued'
                WHERE service = ?
                    AND test_state = 'running'
            """, (service,))
