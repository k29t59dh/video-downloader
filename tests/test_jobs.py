"""Offline regression tests for persistent job storage."""

import tempfile
import unittest

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.jobs import JobStore, JobError
from app.downloader import DownloadError


URL = "https://example.com/media"


class JobStoreTests(unittest.TestCase):

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)

        self.state_dir = Path(self.temporary.name)
        self.store = JobStore(self.state_dir)

    def test_submit(self):
        job = self.store.submit(URL, "Example.mp4")

        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["filename"], "Example")
        self.assertEqual(job["url"], URL)
        self.assertEqual(job["outputs"], [])
        self.assertFalse(job["cancel_requested"])

    def test_invalid_url(self):
        with self.assertRaises(DownloadError):
            self.store.submit("file:///etc/passwd")

        self.assertEqual(self.store.list_jobs(), [])

    def test_unique_job_ids(self):
        first = self.store.submit(URL)
        second = self.store.submit(URL)

        self.assertNotEqual(first["id"], second["id"])

    def test_persistence(self):
        original = self.store.submit(URL)

        reopened = JobStore(self.state_dir)

        self.assertEqual(
            reopened.get(original["id"]),
            original,
        )

    def test_fifo_queue(self):
        first = self.store.submit(URL)
        second = self.store.submit(URL)

        active = self.store.claim_next()

        self.assertEqual(active["id"], first["id"])
        self.assertEqual(active["status"], "running")

        self.assertIsNone(self.store.claim_next())

        self.store.finish(first["id"], "completed")

        active = self.store.claim_next()

        self.assertEqual(active["id"], second["id"])

    def test_empty_queue(self):
        self.assertIsNone(self.store.claim_next())

    def test_concurrent_claim(self):
        self.store.submit(URL)
        self.store.submit(URL)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda _: self.store.claim_next(),
                range(8),
            ))

        claimed = [
            result for result in results
            if result is not None
        ]

        self.assertEqual(len(claimed), 1)

    def test_progress(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        self.store.update_progress(
            job["id"],
            phase="Downloading",
            progress=42.5,
            speed="2 MiB/s",
            eta="00:30",
        )

        updated = self.store.get(job["id"])

        self.assertEqual(updated["progress"], 42.5)
        self.assertEqual(updated["phase"], "Downloading")
        self.assertEqual(updated["speed"], "2 MiB/s")
        self.assertEqual(updated["eta"], "00:30")

    def test_progress_bounds(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        self.store.update_progress(
            job["id"], progress=120
        )

        self.assertEqual(
            self.store.get(job["id"])["progress"],
            100,
        )

    def test_completed_job(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        finished = self.store.finish(
            job["id"],
            "completed",
            outputs=["/downloads/Example.m4a"],
        )

        self.assertEqual(finished["status"], "completed")
        self.assertEqual(finished["progress"], 100)
        self.assertEqual(
            finished["outputs"], ["Example.m4a"]
        )
        self.assertIsNotNone(finished["finished_at"])

    def test_failed_job(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        failed = self.store.finish(
            job["id"],
            "failed",
            error="Download unavailable.",
        )

        self.assertEqual(failed["status"], "failed")
        self.assertEqual(
            failed["error"], "Download unavailable."
        )

    def test_cancel_queued(self):
        job = self.store.submit(URL)

        cancelled = self.store.request_cancel(job["id"])

        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNone(self.store.claim_next())

    def test_cancel_running(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        requested = self.store.request_cancel(job["id"])

        self.assertEqual(requested["status"], "running")
        self.assertTrue(
            self.store.cancellation_requested(job["id"])
        )

        self.store.finish(job["id"], "cancelled")

        self.assertEqual(
            self.store.get(job["id"])["status"],
            "cancelled",
        )

    def test_cancel_completed_rejected(self):
        job = self.store.submit(URL)
        self.store.claim_next()
        self.store.finish(job["id"], "completed")

        with self.assertRaises(JobError):
            self.store.request_cancel(job["id"])

    def test_retry(self):
        original = self.store.submit(URL, "Example")
        self.store.claim_next()

        self.store.finish(original["id"], "failed")

        retried = self.store.retry(original["id"])

        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["url"], original["url"])
        self.assertEqual(retried["filename"], "Example")
        self.assertEqual(retried["retry_of"], original["id"])
        self.assertNotEqual(retried["id"], original["id"])

        self.assertEqual(
            self.store.get(original["id"])["status"],
            "failed",
        )

    def test_retry_completed_rejected(self):
        job = self.store.submit(URL)
        self.store.claim_next()
        self.store.finish(job["id"], "completed")

        with self.assertRaises(JobError):
            self.store.retry(job["id"])

    def test_restart_recovery(self):
        interrupted = self.store.submit(URL)
        queued = self.store.submit(URL)

        self.store.claim_next()

        reopened = JobStore(self.state_dir)

        self.assertEqual(reopened.recover_interrupted(), 1)

        failed = reopened.get(interrupted["id"])

        self.assertEqual(failed["status"], "failed")
        self.assertIn("restart", failed["error"])

        self.assertEqual(
            reopened.get(queued["id"])["status"],
            "queued",
        )

        self.assertEqual(
            reopened.claim_next()["id"],
            queued["id"],
        )

    def test_history(self):
        first = self.store.submit(URL)
        second = self.store.submit(URL)

        jobs = self.store.list_jobs()

        self.assertEqual(jobs[0]["id"], second["id"])
        self.assertEqual(jobs[1]["id"], first["id"])

        self.assertEqual(
            len(self.store.list_jobs(limit=1)),
            1,
        )

    def test_database_permissions(self):
        self.assertEqual(
            self.store.database.stat().st_mode & 0o777,
            0o600,
        )

    def test_log_path(self):
        job = self.store.submit(URL)

        self.assertEqual(
            self.store.log_path(job["id"]),
            self.state_dir / "logs" / f"{job['id']}.log",
        )

    def test_unknown_log_path(self):
        with self.assertRaises(JobError):
            self.store.log_path("../../etc/passwd")


if __name__ == "__main__":
    unittest.main()
