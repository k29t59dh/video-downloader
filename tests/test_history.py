"""Regression tests for history management."""

import tempfile
import unittest

from pathlib import Path

from app.jobs import JobStore, JobError
from app.web import create_app


URL = "https://www.youtube.com/watch?v=7t0SqerlBA0"


class HistoryTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = JobStore(self.root / "state")

    def finished_job(self, status="completed"):
        job = self.store.submit(URL)
        claimed = self.store.claim_next()
        self.assertEqual(job["id"], claimed["id"])

        return self.store.finish(
            job["id"], status, outputs=["example.mp4"]
        )

    def test_remove_completed_job(self):
        job = self.finished_job()
        log = self.store.log_path(job["id"])
        log.write_text("Diagnostic information")

        result = self.store.remove_history(job["id"])

        self.assertEqual(result["removed"], 1)
        self.assertIsNone(self.store.get(job["id"]))
        self.assertFalse(log.exists())

    def test_removal_preserves_media(self):
        media = self.root / "example.mp4"
        media.write_bytes(b"example media")

        job = self.finished_job()
        self.store.remove_history(job["id"])

        self.assertEqual(
            media.read_bytes(), b"example media"
        )

    def test_cannot_remove_queued_job(self):
        job = self.store.submit(URL)

        with self.assertRaises(JobError):
            self.store.remove_history(job["id"])

        self.assertIsNotNone(self.store.get(job["id"]))

    def test_cannot_remove_running_job(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        with self.assertRaises(JobError):
            self.store.remove_history(job["id"])

        self.assertIsNotNone(self.store.get(job["id"]))

    def test_clear_preserves_active_jobs(self):
        self.finished_job()
        self.finished_job("failed")
        self.finished_job("cancelled")

        running = self.store.submit(URL)
        self.store.claim_next()
        queued = self.store.submit(URL)

        result = self.store.remove_history()

        self.assertEqual(result["removed"], 3)

        self.assertEqual(
            {job["id"] for job in self.store.list_jobs()},
            {running["id"], queued["id"]},
        )

    def test_remove_original_with_retry(self):
        original = self.finished_job("failed")
        retry = self.store.retry(original["id"])

        self.store.remove_history(original["id"])

        retained = self.store.get(retry["id"])

        self.assertEqual(retained["status"], "queued")
        self.assertIsNone(retained["retry_of"])

    def test_clear_with_retry_relationship(self):
        original = self.finished_job("failed")
        retry = self.store.retry(original["id"])

        self.store.remove_history()

        retained = self.store.get(retry["id"])

        self.assertIsNotNone(retained)
        self.assertIsNone(retained["retry_of"])

    def test_history_limit_does_not_limit_active_jobs(self):
        self.finished_job()
        self.finished_job()
        self.finished_job()

        for _ in range(5):
            self.store.submit(URL)

        result = self.store.list_for_web(history_limit=2)

        self.assertEqual(result["history_total"], 3)
        self.assertEqual(len(result["jobs"]), 7)

    def test_empty_history(self):
        result = self.store.remove_history()
        self.assertEqual(result["removed"], 0)


class HistoryAPITests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

        self.app = create_app(
            self.root / "state",
            self.root / "downloads",
            auth_required=False,
        )

        self.app.testing = True
        self.client = self.app.test_client()
        self.store = JobStore(self.root / "state")

        self.client.get("/")

        with self.client.session_transaction() as session:
            self.headers = {
                "X-CSRF-Token": session["csrf_token"]
            }

    def finished_job(self):
        job = self.store.submit(URL)
        self.store.claim_next()
        return self.store.finish(job["id"], "completed")

    def test_remove_endpoint(self):
        job = self.finished_job()

        response = self.client.delete(
            "/api/jobs/" + job["id"],
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["removed"], 1)

    def test_clear_endpoint(self):
        self.finished_job()

        response = self.client.delete(
            "/api/jobs/history",
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["removed"], 1)

    def test_removal_requires_csrf(self):
        job = self.finished_job()

        response = self.client.delete(
            "/api/jobs/" + job["id"]
        )

        self.assertEqual(response.status_code, 403)

    def test_clear_requires_csrf(self):
        response = self.client.delete("/api/jobs/history")

        self.assertEqual(response.status_code, 403)

    def test_active_removal_rejected(self):
        job = self.store.submit(URL)

        response = self.client.delete(
            "/api/jobs/" + job["id"],
            headers=self.headers,
        )

        self.assertEqual(response.status_code, 409)

    def test_history_total(self):
        self.finished_job()
        response = self.client.get("/api/jobs")

        self.assertEqual(response.json["history_total"], 1)


if __name__ == "__main__":
    unittest.main()
