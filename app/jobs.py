"""Persistent job storage for the media downloader."""

import json
import sqlite3
import uuid

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.downloader import CONFIG_DIR, select_engine, safe_stem


TERMINAL_STATES = {"completed", "failed", "cancelled"}


def timestamp():
    """Return a timezone-aware UTC timestamp."""

    return datetime.now(timezone.utc).isoformat(
        timespec="milliseconds"
    )


class JobError(RuntimeError):
    """An invalid job operation."""


class JobStore:
    """Thread-safe persistent storage for download jobs."""

    def __init__(self, state_dir=None):
        self.state_dir = Path(
            state_dir if state_dir is not None
            else CONFIG_DIR / "state"
        )

        self.state_dir.mkdir(
            parents=True, exist_ok=True, mode=0o700
        )

        self.log_dir = self.state_dir / "logs"
        self.log_dir.mkdir(exist_ok=True, mode=0o700)

        self.database = self.state_dir / "jobs.sqlite3"

        self.initialize()

    @contextmanager
    def connection(self):
        """Open and close an independent database connection."""

        connection = sqlite3.connect(
            self.database,
            timeout=10,
        )

        connection.row_factory = sqlite3.Row

        try:
            connection.execute("PRAGMA foreign_keys = ON")

            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        """Create the database schema if necessary."""

        with self.connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    filename TEXT,
                    status TEXT NOT NULL DEFAULT 'queued'
                        CHECK (
                            status IN (
                                'queued',
                                'running',
                                'completed',
                                'failed',
                                'cancelled'
                            )
                        ),
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    phase TEXT,
                    progress REAL,
                    speed TEXT,
                    eta TEXT,
                    outputs TEXT NOT NULL DEFAULT '[]',
                    error TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    retry_of TEXT REFERENCES jobs(id)
                )
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS jobs_queue
                ON jobs(status, created_at)
            """)

            connection.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS one_running_job
                ON jobs(status)
                WHERE status = 'running'
            """)

        self.database.chmod(0o600)

    @staticmethod
    def decode(row):
        """Convert a database row to a Python dictionary."""

        if row is None:
            return None

        job = dict(row)

        job["outputs"] = json.loads(job["outputs"])
        job["cancel_requested"] = bool(
            job["cancel_requested"]
        )

        return job

    def submit(self, url, filename=None, retry_of=None):
        """Validate and enqueue a new download."""

        url = url.strip()

        select_engine(url)

        if filename:
            filename = safe_stem(filename)
        else:
            filename = None

        job_id = uuid.uuid4().hex

        with self.connection() as connection:
            connection.execute("""
                INSERT INTO jobs (
                    id, url, filename, status,
                    created_at, retry_of
                )
                VALUES (?, ?, ?, 'queued', ?, ?)
            """, (
                job_id,
                url,
                filename,
                timestamp(),
                retry_of,
            ))

        return self.get(job_id)

    def get(self, job_id):
        """Retrieve an individual job."""

        with self.connection() as connection:
            row = connection.execute("""
                SELECT * FROM jobs WHERE id = ?
            """, (job_id,)).fetchone()

        return self.decode(row)

    def list_jobs(self, limit=100):
        """Retrieve recent jobs, newest first."""

        limit = max(1, min(int(limit), 1000))

        with self.connection() as connection:
            rows = connection.execute("""
                SELECT * FROM jobs
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
            """, (limit,)).fetchall()

        return [self.decode(row) for row in rows]

    def list_for_web(self, history_limit=100):
        """Return all active jobs and the most recent history."""

        history_limit = max(1, min(int(history_limit), 1000))

        with self.connection() as connection:
            connection.execute("BEGIN")

            active = connection.execute("""
                SELECT * FROM jobs
                WHERE status IN ('queued', 'running')
                ORDER BY created_at DESC, rowid DESC
            """).fetchall()

            history = connection.execute("""
                SELECT * FROM jobs
                WHERE status IN ('completed', 'failed', 'cancelled')
                ORDER BY finished_at DESC, rowid DESC
                LIMIT ?
            """, (history_limit,)).fetchall()

            total = connection.execute("""
                SELECT COUNT(*) FROM jobs
                WHERE status IN ('completed', 'failed', 'cancelled')
            """).fetchone()[0]

        return {
            "jobs": [
                self.decode(row)
                for row in (*active, *history)
            ],
            "history_total": total,
        }

    def remove_history(self, job_id=None):
        """Remove terminal jobs and their logs, never media files."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            if job_id is not None:
                row = connection.execute("""
                    SELECT id, status FROM jobs WHERE id = ?
                """, (job_id,)).fetchone()

                if row is None:
                    raise JobError("Job not found.")

                if row["status"] not in TERMINAL_STATES:
                    raise JobError("Cannot remove an active job.")

                connection.execute("""
                    UPDATE jobs SET retry_of = NULL
                    WHERE retry_of = ?
                """, (job_id,))

                connection.execute("""
                    DELETE FROM jobs WHERE id = ?
                """, (job_id,))

                removed = [job_id]

            else:
                rows = connection.execute("""
                    SELECT id FROM jobs
                    WHERE status IN (
                        'completed', 'failed', 'cancelled'
                    )
                """).fetchall()

                removed = [row["id"] for row in rows]

                connection.execute("""
                    UPDATE jobs SET retry_of = NULL
                    WHERE retry_of IN (
                        SELECT id FROM jobs
                        WHERE status IN (
                            'completed', 'failed', 'cancelled'
                        )
                    )
                """)

                connection.execute("""
                    DELETE FROM jobs
                    WHERE status IN (
                        'completed', 'failed', 'cancelled'
                    )
                """)

        log_cleanup_errors = 0

        for removed_id in removed:
            try:
                (self.log_dir / f"{removed_id}.log").unlink(
                    missing_ok=True
                )
            except OSError:
                log_cleanup_errors += 1

        return {
            "removed": len(removed),
            "log_cleanup_errors": log_cleanup_errors,
        }

    def claim_next(self):
        """Atomically claim the oldest queued job."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            running = connection.execute("""
                SELECT id FROM jobs
                WHERE status = 'running'
                LIMIT 1
            """).fetchone()

            if running is not None:
                return None

            row = connection.execute("""
                SELECT id FROM jobs
                WHERE status = 'queued'
                ORDER BY created_at, rowid
                LIMIT 1
            """).fetchone()

            if row is None:
                return None

            job_id = row["id"]

            connection.execute("""
                UPDATE jobs
                SET status = 'running',
                    started_at = ?,
                    phase = 'Starting'
                WHERE id = ?
            """, (timestamp(), job_id))

            result = connection.execute("""
                SELECT * FROM jobs WHERE id = ?
            """, (job_id,)).fetchone()

        return self.decode(result)

    def update_progress(
        self,
        job_id,
        phase=None,
        progress=None,
        speed=None,
        eta=None,
    ):
        """Update progress for an active job."""

        fields = {}

        if phase is not None:
            fields["phase"] = phase

        if progress is not None:
            fields["progress"] = max(
                0.0, min(100.0, float(progress))
            )

        if speed is not None:
            fields["speed"] = speed

        if eta is not None:
            fields["eta"] = eta

        if not fields:
            return

        assignments = ", ".join(
            f"{field} = ?" for field in fields
        )

        with self.connection() as connection:
            connection.execute(
                f"""
                UPDATE jobs
                SET {assignments}
                WHERE id = ? AND status = 'running'
                """,
                (*fields.values(), job_id),
            )

    def finish(self, job_id, status, outputs=None, error=None):
        """Record the final result of an active job."""

        if status not in TERMINAL_STATES:
            raise JobError("Invalid final job status.")

        output_names = [
            Path(output).name for output in (outputs or [])
        ]

        with self.connection() as connection:
            result = connection.execute("""
                UPDATE jobs
                SET status = ?,
                    finished_at = ?,
                    phase = NULL,
                    progress = CASE
                        WHEN ? = 'completed' THEN 100
                        ELSE progress
                    END,
                    speed = NULL,
                    eta = NULL,
                    outputs = ?,
                    error = ?
                WHERE id = ? AND status = 'running'
            """, (
                status,
                timestamp(),
                status,
                json.dumps(output_names, ensure_ascii=False),
                error,
                job_id,
            ))

            if result.rowcount != 1:
                raise JobError("Job is not running.")

            finished = connection.execute("""
                SELECT * FROM jobs WHERE id = ?
            """, (job_id,)).fetchone()

        return self.decode(finished)

    def request_cancel(self, job_id):
        """Cancel a queued job or signal an active job."""

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            row = connection.execute("""
                SELECT status FROM jobs WHERE id = ?
            """, (job_id,)).fetchone()

            if row is None:
                raise JobError("Job not found.")

            if row["status"] == "queued":
                connection.execute("""
                    UPDATE jobs
                    SET status = 'cancelled',
                        cancel_requested = 1,
                        finished_at = ?
                    WHERE id = ?
                """, (timestamp(), job_id))

            elif row["status"] == "running":
                connection.execute("""
                    UPDATE jobs
                    SET cancel_requested = 1
                    WHERE id = ?
                """, (job_id,))

            else:
                raise JobError("Job has already finished.")

        return self.get(job_id)

    def cancellation_requested(self, job_id):
        """Check whether cancellation has been requested."""

        job = self.get(job_id)

        return bool(job and job["cancel_requested"])

    def retry(self, job_id):
        """Create a new job from a failed or cancelled job."""

        new_id = uuid.uuid4().hex

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")

            original = connection.execute("""
                SELECT * FROM jobs WHERE id = ?
            """, (job_id,)).fetchone()

            if original is None:
                raise JobError("Job not found.")

            if original["status"] not in {"failed", "cancelled"}:
                raise JobError(
                    "Only failed or cancelled jobs can be retried."
                )

            connection.execute("""
                INSERT INTO jobs (
                    id, url, filename, status,
                    created_at, retry_of
                )
                VALUES (?, ?, ?, 'queued', ?, ?)
            """, (
                new_id,
                original["url"],
                original["filename"],
                timestamp(),
                job_id,
            ))

            result = connection.execute("""
                SELECT * FROM jobs WHERE id = ?
            """, (new_id,)).fetchone()

        return self.decode(result)

    def recover_interrupted(self):
        """Mark previously running jobs as interrupted.

        Call only at worker startup, after obtaining exclusive
        ownership of the download worker.
        """

        with self.connection() as connection:
            result = connection.execute("""
                UPDATE jobs
                SET status = 'failed',
                    finished_at = ?,
                    phase = NULL,
                    speed = NULL,
                    eta = NULL,
                    error = 'Interrupted by application restart.'
                WHERE status = 'running'
            """, (timestamp(),))

            return result.rowcount

    def log_path(self, job_id):
        """Return the private log path for an existing job."""

        if self.get(job_id) is None:
            raise JobError("Job not found.")

        return self.log_dir / f"{job_id}.log"
