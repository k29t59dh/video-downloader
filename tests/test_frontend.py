"""Regression tests for frontend templates and static assets."""

import tempfile
import unittest

from pathlib import Path

from app.jobs import JobStore
from app.web import create_app


class FrontendTests(unittest.TestCase):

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

    def test_download_form(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="download-form"', response.data)
        self.assertIn(b'id="media-url"', response.data)
        self.assertIn(b'id="filename"', response.data)

    def test_static_references(self):
        response = self.client.get("/")

        for asset in ("style.css", "app.js", "favicon.svg"):
            with self.subTest(asset=asset):
                self.assertIn(
                    f"/static/{asset}".encode(),
                    response.data,
                )

    def test_static_assets(self):
        for asset in ("style.css", "app.js", "favicon.svg"):
            with self.subTest(asset=asset):
                with self.client.get(
                    f"/static/{asset}"
                ) as response:
                    self.assertEqual(
                        response.status_code, 200
                    )

    def test_csrf_meta_tag(self):
        response = self.client.get("/")

        with self.client.session_transaction() as session:
            token = session["csrf_token"]

        self.assertIn(
            f'content="{token}"'.encode(),
            response.data,
        )

    def test_bookmarklet_does_not_submit(self):
        url = "https://example.com/video"

        response = self.client.get(
            "/",
            query_string={"url": url},
        )

        self.assertIn(
            f'value="{url}"'.encode(),
            response.data,
        )

        self.assertEqual(
            JobStore(self.root / "state").list_jobs(),
            [],
        )

    def test_bookmarklet_html_escaped(self):
        url = 'https://example.com/"><script>alert(1)</script>'

        response = self.client.get(
            "/",
            query_string={"url": url},
        )

        self.assertNotIn(
            b"<script>alert(1)</script>",
            response.data,
        )

        self.assertIn(
            b"&lt;script&gt;",
            response.data,
        )

    def test_source_link(self):
        response = self.client.get("/")

        self.assertIn(
            b"https://github.com/k29t59dh/video-downloader",
            response.data,
        )

        self.assertIn(b"AGPL-3.0", response.data)

    def test_logout_hidden_without_authentication(self):
        response = self.client.get("/")

        self.assertNotIn(
            b"Sign out",
            response.data,
        )


if __name__ == "__main__":
    unittest.main()
