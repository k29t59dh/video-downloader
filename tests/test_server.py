"""Regression tests for container service integration."""

import subprocess
import sys
import tempfile
import unittest

from pathlib import Path

from app.server import service_commands, stop_services
from app.web import configure_password, create_app


class ServerTests(unittest.TestCase):

    def test_service_commands(self):
        commands = service_commands()

        self.assertEqual(
            set(commands),
            {"download-worker", "web-server"},
        )

        self.assertIn(
            "app.worker",
            commands["download-worker"],
        )

        self.assertIn(
            "app.web:create_app()",
            commands["web-server"],
        )

        self.assertIn(
            "0.0.0.0:8895",
            commands["web-server"],
        )

    def test_service_shutdown(self):
        processes = {}

        try:
            for name in ("first", "second"):
                processes[name] = subprocess.Popen([
                    sys.executable,
                    "-c",
                    "import time; time.sleep(60)",
                ])

            stop_services(processes)

            for process in processes.values():
                self.assertIsNotNone(process.returncode)

        finally:
            for process in processes.values():
                if process.poll() is None:
                    process.kill()

                process.wait()

    def test_health_without_authentication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            app = create_app(
                root / "state",
                root / "downloads",
                auth_required=False,
            )

            response = app.test_client().get("/healthz")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json, {"status": "ok"})

    def test_health_with_authentication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state"

            configure_password(
                state,
                "test-password-12345",
            )

            app = create_app(
                state,
                root / "downloads",
                auth_required=True,
            )

            response = app.test_client().get("/healthz")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json, {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
