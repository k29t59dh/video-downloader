"""Regression tests for finalization and build information."""

import tempfile
import threading
import unittest

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.jobs import JobStore, JobError
from app.web import create_app


URL = "https://www.youtube.com/watch?v=7t0SqerlBA0"


class FinalizationTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.store = JobStore(self.root / "state")

    def test_finish_does_not_require_later_lookup(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        with patch.object(
            self.store, "get", return_value=None
        ):
            result = self.store.finish(
                job["id"], "completed"
            )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["id"], job["id"])

    def test_retry_does_not_require_later_lookup(self):
        job = self.store.submit(URL)
        self.store.claim_next()
        self.store.finish(job["id"], "failed")

        with patch.object(
            self.store, "get", return_value=None
        ):
            result = self.store.retry(job["id"])

        self.assertEqual(result["status"], "queued")
        self.assertEqual(result["retry_of"], job["id"])

    def test_concurrent_retry_and_removal(self):
        job = self.store.submit(URL)
        self.store.claim_next()
        self.store.finish(job["id"], "failed")

        barrier = threading.Barrier(2)

        def retry():
            barrier.wait(timeout=5)

            try:
                return self.store.retry(job["id"])
            except JobError:
                return None

        def remove():
            barrier.wait(timeout=5)
            return self.store.remove_history(job["id"])

        with ThreadPoolExecutor(max_workers=2) as executor:
            retried = executor.submit(retry)
            removed = executor.submit(remove)

            result = retried.result(timeout=15)

            self.assertEqual(
                removed.result(timeout=15)["removed"],
                1,
            )

        self.assertIsNone(self.store.get(job["id"]))

        if result is not None:
            retained = self.store.get(result["id"])

            self.assertEqual(retained["status"], "queued")
            self.assertIsNone(retained["retry_of"])


class BuildInformationTests(unittest.TestCase):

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

    def test_build_revision_displayed(self):
        revision = "0123456789abcdef" * 2 + "01234567"

        with patch.dict(
            "os.environ", {"BUILD_REVISION": revision}
        ):
            response = self.client.get("/")

        self.assertIn(b"Build 0123456", response.data)
        self.assertIn(
            ("/commit/" + revision).encode(),
            response.data,
        )

    def test_local_build_fallback(self):
        with patch.dict(
            "os.environ", {"BUILD_REVISION": ""}
        ):
            response = self.client.get("/")

        self.assertIn(b"Local build", response.data)

    def test_invalid_build_revision_rejected(self):
        with patch.dict(
            "os.environ", {"BUILD_REVISION": "../../invalid"}
        ):
            response = self.client.get("/")

        self.assertIn(b"Local build", response.data)
        self.assertNotIn(b"/commit/../../invalid", response.data)


if __name__ == "__main__":
    unittest.main()
