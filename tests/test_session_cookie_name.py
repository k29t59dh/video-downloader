"""Tests for configurable session cookie isolation."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.web import create_app


class SessionCookieNameTests(unittest.TestCase):

    def cookie_name(self, environment):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads = root / "downloads"
            downloads.mkdir()

            with patch.dict(os.environ, environment, clear=True):
                app = create_app(
                    state_dir=root / "state",
                    download_dir=downloads,
                    auth_required=False,
                )

                return app.config["SESSION_COOKIE_NAME"]

    def test_default_cookie_name(self):
        self.assertEqual(
            self.cookie_name({}),
            "video_downloader_session",
        )

    def test_custom_cookie_name(self):
        self.assertEqual(
            self.cookie_name({
                "SESSION_COOKIE_NAME": "video_downloader_test_session"
            }),
            "video_downloader_test_session",
        )

    def test_blank_cookie_name(self):
        self.assertEqual(
            self.cookie_name({"SESSION_COOKIE_NAME": "  "}),
            "video_downloader_session",
        )


if __name__ == "__main__":
    unittest.main()
