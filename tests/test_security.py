"""Offline regression tests for initial URL and host validation."""

import os
import socket
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from app import downloader as d
from app.web import create_app


def dns_result(address):
    if ":" in address:
        return (
            socket.AF_INET6,
            socket.SOCK_STREAM,
            6,
            "",
            (address, 443, 0, 0),
        )

    return (
        socket.AF_INET,
        socket.SOCK_STREAM,
        6,
        "",
        (address, 443),
    )


class URLSecurityTests(unittest.TestCase):

    def test_private_addresses_rejected(self):
        for address in (
            "10.0.1.50",
            "172.17.0.1",
            "192.168.1.1",
            "127.0.0.1",
            "169.254.169.254",
            "100.64.0.1",
            "0.0.0.0",
            "224.0.0.1",
            "255.255.255.255",
            "192.0.2.1",
            "[::1]",
            "[::]",
            "[fd00::1]",
            "[fe80::1]",
            "[ff02::1]",
            "[::ffff:127.0.0.1]",
        ):
            with self.subTest(address=address):
                with self.assertRaises(d.DownloadError):
                    d.select_engine(f"http://{address}/")

    def test_local_hostnames_rejected(self):
        for hostname in (
            "localhost",
            "localhost.",
            "nas",
            "nas.lan",
            "nas.lan.",
            "server.local",
            "server.internal",
            "router.home",
            "router.home.arpa",
        ):
            with self.subTest(hostname=hostname):
                with self.assertRaises(d.DownloadError):
                    d.select_engine(f"http://{hostname}/")

    def test_numeric_aliases_rejected(self):
        for hostname in (
            "2130706433",
            "127.1",
            "0177.0.0.1",
            "0x7f000001",
            "0x7f.0.0.1",
        ):
            with self.subTest(hostname=hostname):
                with self.assertRaises(d.DownloadError):
                    d.select_engine(f"http://{hostname}/")

    def test_malformed_urls_rejected(self):
        for url in (
            "http://[::1/",
            "http://example.com:invalid/",
            "http://example.com:65536/",
            "http://example.com:0/",
            "https://@example.com/",
            "https://example.com\\@localhost/",
            "https://example.com/\nvideo",
            "https://example.com/a b",
            "http://127%2e0%2e0%2e1/",
        ):
            with self.subTest(url=url):
                with self.assertRaises(d.DownloadError):
                    d.select_engine(url)

    def test_public_addresses_accepted(self):
        for address in (
            "8.8.8.8",
            "1.1.1.1",
            "[2606:4700:4700::1111]",
        ):
            with self.subTest(address=address):
                self.assertEqual(
                    d.select_engine(f"https://{address}/"),
                    "yt-dlp",
                )

    def test_submission_does_not_resolve_dns(self):
        with patch.object(d.socket, "getaddrinfo") as resolve:
            d.select_engine("https://example.com/video")
            resolve.assert_not_called()

    def test_public_dns_result_accepted(self):
        with patch.object(
            d.socket,
            "getaddrinfo",
            return_value=[
                dns_result("8.8.8.8"),
                dns_result("2606:4700:4700::1111"),
            ],
        ):
            d.validate_url(
                "https://example.com/video",
                resolve=True,
            )

    def test_private_dns_result_rejected(self):
        with patch.object(
            d.socket,
            "getaddrinfo",
            return_value=[dns_result("10.0.1.50")],
        ):
            with self.assertRaises(d.DownloadError):
                d.validate_url(
                    "https://example.com/video",
                    resolve=True,
                )

    def test_mixed_dns_results_rejected(self):
        with patch.object(
            d.socket,
            "getaddrinfo",
            return_value=[
                dns_result("8.8.8.8"),
                dns_result("192.168.1.1"),
            ],
        ):
            with self.assertRaises(d.DownloadError):
                d.validate_url(
                    "https://example.com/video",
                    resolve=True,
                )

    def test_ipv6_private_dns_result_rejected(self):
        with patch.object(
            d.socket,
            "getaddrinfo",
            return_value=[dns_result("fd00::1")],
        ):
            with self.assertRaises(d.DownloadError):
                d.validate_url(
                    "https://example.com/video",
                    resolve=True,
                )

    def test_dns_failure_rejected(self):
        with patch.object(
            d.socket,
            "getaddrinfo",
            side_effect=socket.gaierror("No address"),
        ):
            with self.assertRaises(d.DownloadError):
                d.validate_url(
                    "https://example.com/video",
                    resolve=True,
                )

    def test_empty_dns_result_rejected(self):
        with patch.object(
            d.socket, "getaddrinfo", return_value=[]
        ):
            with self.assertRaises(d.DownloadError):
                d.validate_url(
                    "https://example.com/video",
                    resolve=True,
                )

    def test_download_rejects_private_dns_before_launch(self):
        with (
            patch.object(
                d.socket,
                "getaddrinfo",
                return_value=[dns_result("10.0.1.50")],
            ),
            patch.object(d.subprocess, "run") as run,
        ):
            with self.assertRaises(d.DownloadError):
                d.download("https://example.com/video")

            run.assert_not_called()


class TrustedHostTests(unittest.TestCase):

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def application(self, hosts):
        with patch.dict(os.environ):
            if hosts is None:
                os.environ.pop("TRUSTED_HOSTS", None)
            else:
                os.environ["TRUSTED_HOSTS"] = hosts

            return create_app(
                self.root / "state",
                self.root / "downloads",
                auth_required=False,
            )

    def test_allowed_hosts(self):
        app = self.application(
            "nas.lan,10.0.1.50,localhost,127.0.0.1"
        )

        client = app.test_client()

        for host in (
            "nas.lan:8895",
            "10.0.1.50:8895",
            "localhost:8895",
            "127.0.0.1:8895",
        ):
            with self.subTest(host=host):
                response = client.get(
                    "/", headers={"Host": host}
                )

                self.assertEqual(response.status_code, 200)

    def test_untrusted_host_rejected(self):
        app = self.application("nas.lan,localhost")

        response = app.test_client().get(
            "/", headers={"Host": "untrusted.example.com"}
        )

        self.assertEqual(response.status_code, 400)

    def test_untrusted_api_host_rejected(self):
        app = self.application("nas.lan")

        response = app.test_client().get(
            "/api/jobs",
            headers={"Host": "untrusted.example.com"},
        )

        self.assertEqual(response.status_code, 400)

    def test_host_suffix_not_implicitly_trusted(self):
        app = self.application("nas.lan")

        response = app.test_client().get(
            "/",
            headers={"Host": "nas.lan.example.com"},
        )

        self.assertEqual(response.status_code, 400)

    def test_health_check_allowed(self):
        app = self.application("127.0.0.1,localhost")

        response = app.test_client().get(
            "/healthz",
            headers={"Host": "127.0.0.1:8895"},
        )

        self.assertEqual(response.status_code, 200)

    def test_optional_configuration(self):
        app = self.application(None)

        self.assertIsNone(app.config["TRUSTED_HOSTS"])

    def test_blank_configuration(self):
        for value in ("", "   "):
            with self.subTest(value=value):
                app = self.application(value)
                self.assertIsNone(app.config["TRUSTED_HOSTS"])

    def test_empty_configuration_rejected(self):
        with self.assertRaises(RuntimeError):
            self.application(" , ")


if __name__ == "__main__":
    unittest.main()
