"""Offline tests for the background download worker."""

import sys
import tempfile
import threading
import unittest

from pathlib import Path

from app.jobs import JobStore

from app.worker import (
    DownloadWorker,
    WorkerBusy,
    exclusive_lock,
    parse_progress,
    redact_log,
)


URL = "https://example.com/media"


class TestWorker(DownloadWorker):

    def __init__(self, script, **kwargs):
        super().__init__(**kwargs)
        self.script = script

    def build_child_command(self, job, result_path):
        return [
            sys.executable,
            "-u",
            "-c", self.script,
            str(result_path),
        ]


class ProgressTests(unittest.TestCase):

    def test_download_progress(self):
        result = parse_progress(
            "[download] 42.5% of 100MiB "
            "at 2.00MiB/s ETA 00:30"
        )

        self.assertEqual(result["progress"], 42.5)
        self.assertEqual(result["speed"], "2.00MiB/s")
        self.assertEqual(result["eta"], "00:30")

    def test_processing_phase(self):
        result = parse_progress(
            "[Merger] Merging formats"
        )

        self.assertEqual(
            result["phase"], "Processing media"
        )

    def test_inspection_phase(self):
        self.assertEqual(
            parse_progress("Inspecting available formats"),
            {"phase": "Inspecting formats"},
        )

    def test_new_stream(self):
        self.assertEqual(
            parse_progress("[download] Destination: test.m4a")
            ["progress"],
            0,
        )

    def test_unrecognized_line(self):
        self.assertEqual(
            parse_progress("Some other message"), {}
        )

    def test_query_redaction(self):
        line = redact_log(
            "https://example.com/media?token=secret"
        )

        self.assertNotIn("secret", line)

    def test_cookie_redaction(self):
        self.assertNotIn(
            "secret",
            redact_log("Cookie: token=secret"),
        )


class WorkerTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)

        self.root = Path(temporary.name)
        self.store = JobStore(self.root / "state")

    def make_worker(self, script, timeout=10):
        return TestWorker(
            script,
            store=self.store,
            staging_dir=self.root / "staging",
            timeout=timeout,
            poll_interval=0.1,
        )

    def test_exclusive_lock(self):
        lock = self.root / "worker.lock"

        with exclusive_lock(lock):
            with self.assertRaises(WorkerBusy):
                with exclusive_lock(lock):
                    pass

        with exclusive_lock(lock):
            pass

    def test_successful_job(self):
        job = self.store.submit(URL)

        worker = self.make_worker(
            """
import json
import sys
from pathlib import Path
print("Inspecting available formats")
Path(sys.argv[1]).write_text(
    json.dumps(["/downloads/Test.mp4"])
)
"""
        )

        worker.run(once=True)

        result = self.store.get(job["id"])

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"], ["Test.mp4"])
        self.assertEqual(result["progress"], 100)

        self.assertEqual(list(worker.work_dir.iterdir()), [])

        log = self.store.log_path(job["id"])

        self.assertIn(
            "Inspecting available formats",
            log.read_text(),
        )

        self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_failed_job(self):
        job = self.store.submit(URL)

        worker = self.make_worker(
            'print("Error: Test failure"); raise SystemExit(1)'
        )

        worker.run(once=True)

        result = self.store.get(job["id"])

        self.assertEqual(result["status"], "failed")
        self.assertIn("Test failure", result["error"])
        self.assertEqual(list(worker.work_dir.iterdir()), [])

    def test_timeout(self):
        job = self.store.submit(URL)

        worker = self.make_worker(
            "import time; time.sleep(30)",
            timeout=0.5,
        )

        worker.run(once=True)

        result = self.store.get(job["id"])

        self.assertEqual(result["status"], "failed")
        self.assertIn("timeout", result["error"])
        self.assertEqual(list(worker.work_dir.iterdir()), [])

    def test_cancellation(self):
        job = self.store.submit(URL)
        claimed = self.store.claim_next()

        worker = self.make_worker(
            "import time; time.sleep(30)"
        )

        timer = threading.Timer(
            0.3,
            self.store.request_cancel,
            args=(job["id"],),
        )

        timer.start()

        try:
            result = worker.execute_job(claimed)
        finally:
            timer.cancel()
            timer.join()

        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(list(worker.work_dir.iterdir()), [])

    def test_recovery_and_cleanup(self):
        job = self.store.submit(URL)
        self.store.claim_next()

        worker = self.make_worker("raise SystemExit(1)")

        abandoned = worker.work_dir / job["id"]
        abandoned.mkdir()
        (abandoned / "temporary").write_text("test")

        unrelated = worker.work_dir / "unrelated"
        unrelated.mkdir()

        worker.run(once=True)

        self.assertFalse(abandoned.exists())
        self.assertTrue(unrelated.exists())

        self.assertEqual(
            self.store.get(job["id"])["status"],
            "failed",
        )

    def test_cookie_test_execution(self):
        from unittest.mock import patch

        worker = self.make_worker("raise SystemExit(1)")

        worker.cookie_health.request_test("youtube")

        with patch(
            "app.worker.test_cookies",
            return_value={
                "service": "youtube",
                "status": "valid",
                "fingerprint": "test",
            },
        ) as probe:
            worker.run(once=True)

        probe.assert_called_once()

        result = worker.cookie_health.get("youtube")

        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["test_state"], "idle")
        self.assertEqual(self.store.list_jobs(), [])

    def test_cookie_test_priority(self):
        from unittest.mock import patch

        job = self.store.submit(URL)

        worker = self.make_worker("raise SystemExit(1)")

        worker.cookie_health.request_test("youtube")

        with patch(
            "app.worker.test_cookies",
            return_value={
                "service": "youtube",
                "status": "valid",
                "fingerprint": "test",
            },
        ):
            worker.run(once=True)

        self.assertEqual(
            self.store.get(job["id"])["status"],
            "queued",
        )

    def test_cookie_test_interrupted(self):
        from unittest.mock import patch

        worker = self.make_worker("raise SystemExit(1)")

        worker.cookie_health.request_test("youtube")
        worker.cookie_health.claim_next()

        def probe(*args, **kwargs):
            worker.stop()

            return {
                "service": "youtube",
                "status": "inconclusive",
                "fingerprint": "test",
            }

        with patch(
            "app.worker.test_cookies",
            side_effect=probe,
        ):
            worker.execute_cookie_test("youtube")

        result = worker.cookie_health.get("youtube")

        self.assertEqual(result["test_state"], "queued")
        self.assertIsNone(result["status"])

    def test_cookie_failure_and_recovery_notifications(self):
        from unittest.mock import patch

        worker = self.make_worker("raise SystemExit(1)")

        with patch(
            "app.notifications.validate_urls",
            return_value=["mailto://example.com"],
        ):
            worker.notifications.save(["mailto://example.com"])

        def complete(status):
            worker.cookie_health.request_test("youtube")
            worker.cookie_health.claim_next()

            with patch(
                "app.worker.test_cookies",
                return_value={
                    "service": "youtube",
                    "status": status,
                    "message": "Test result.",
                    "fingerprint": "test",
                },
            ):
                worker.execute_cookie_test("youtube")

        with patch(
            "app.worker.deliver", return_value=True
        ) as delivery:

            complete("rejected")
            self.assertEqual(delivery.call_count, 1)

            complete("rejected")
            self.assertEqual(delivery.call_count, 1)

            complete("inconclusive")
            self.assertEqual(delivery.call_count, 1)

            complete("valid")
            self.assertEqual(delivery.call_count, 2)

            complete("rejected")
            self.assertEqual(delivery.call_count, 3)

        self.assertTrue(
            worker.cookie_health.get("youtube")["suspended"]
        )

    def test_manual_notification_execution(self):
        from unittest.mock import patch

        worker = self.make_worker("raise SystemExit(1)")

        with patch(
            "app.notifications.validate_urls",
            return_value=["mailto://example.com"],
        ):
            worker.notifications.save(["mailto://example.com"])

        worker.notifications.request_test()

        with patch(
            "app.worker.deliver", return_value=True
        ) as delivery:
            worker.run(once=True)

        delivery.assert_called_once()

        state = worker.notifications.public_status()

        self.assertEqual(state["last_status"], "sent")
        self.assertEqual(state["last_event"], "test")
        self.assertEqual(state["test_state"], "idle")

    def test_failed_notification_recorded(self):
        from unittest.mock import patch

        worker = self.make_worker("raise SystemExit(1)")

        with patch(
            "app.notifications.validate_urls",
            return_value=["mailto://example.com"],
        ):
            worker.notifications.save(["mailto://example.com"])

        worker.notifications.request_test()

        with patch(
            "app.worker.deliver", return_value=False
        ):
            worker.run(once=True)

        state = worker.notifications.public_status()

        self.assertEqual(state["last_status"], "failed")
        self.assertEqual(state["severity"], "error")
        self.assertEqual(state["test_state"], "idle")

    def test_empty_queue(self):
        worker = self.make_worker("raise SystemExit(1)")
        worker.run(once=True)

        self.assertEqual(self.store.list_jobs(), [])



class ProcessGroupTests(unittest.TestCase):

    def test_exited_leader_permission_race(self):
        import signal
        from unittest.mock import Mock, patch
        from app.worker import signal_process_group

        process = Mock()
        process.pid = 12345
        process.poll.return_value = 0

        with patch(
            "app.worker.os.killpg",
            side_effect=[
                PermissionError(),
                ProcessLookupError(),
            ],
        ) as killpg:
            self.assertFalse(
                signal_process_group(process, signal.SIGTERM)
            )

        self.assertEqual(killpg.call_count, 2)
        process.poll.assert_called_once()

    def test_surviving_descendants(self):
        import signal
        from unittest.mock import Mock, patch
        from app.worker import signal_process_group

        process = Mock()
        process.pid = 12345
        process.poll.return_value = 0

        with patch(
            "app.worker.os.killpg",
            side_effect=[PermissionError(), None],
        ) as killpg:
            self.assertTrue(
                signal_process_group(process, signal.SIGTERM)
            )

        self.assertEqual(killpg.call_count, 2)

    def test_genuine_permission_error(self):
        import signal
        from unittest.mock import Mock, patch
        from app.worker import signal_process_group

        process = Mock()
        process.pid = 12345
        process.poll.return_value = None

        import subprocess
        process.wait.side_effect = subprocess.TimeoutExpired(
            cmd="test",
            timeout=0.25,
        )

        with patch(
            "app.worker.os.killpg",
            side_effect=PermissionError(),
        ):
            with self.assertRaises(PermissionError):
                signal_process_group(process, signal.SIGTERM)

    def test_permission_error_after_reaping(self):
        import signal
        from unittest.mock import Mock, patch
        from app.worker import signal_process_group

        process = Mock()
        process.pid = 12345
        process.poll.return_value = 0

        with patch(
            "app.worker.os.killpg",
            side_effect=[
                PermissionError(),
                PermissionError(),
            ],
        ):
            with self.assertRaises(PermissionError):
                signal_process_group(process, signal.SIGTERM)


    def test_leader_exit_in_progress(self):
        import signal
        from unittest.mock import Mock, patch
        from app.worker import signal_process_group

        process = Mock()
        process.pid = 12345
        process.poll.return_value = None
        process.wait.return_value = -15

        with patch(
            "app.worker.os.killpg",
            side_effect=[
                PermissionError(),
                ProcessLookupError(),
            ],
        ) as killpg:
            self.assertFalse(
                signal_process_group(process, signal.SIGTERM)
            )

        process.wait.assert_called_once_with(timeout=0.25)
        self.assertEqual(killpg.call_count, 2)

    def test_leader_exit_with_surviving_descendants(self):
        import signal
        from unittest.mock import Mock, patch
        from app.worker import signal_process_group

        process = Mock()
        process.pid = 12345
        process.poll.return_value = None
        process.wait.return_value = -15

        with patch(
            "app.worker.os.killpg",
            side_effect=[PermissionError(), None],
        ) as killpg:
            self.assertTrue(
                signal_process_group(process, signal.SIGTERM)
            )

        process.wait.assert_called_once_with(timeout=0.25)
        self.assertEqual(killpg.call_count, 2)


if __name__ == "__main__":
    unittest.main()
