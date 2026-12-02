"""Offline regression tests for the download engine."""

import json
import os
import subprocess
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from app import downloader as d


def audio(codec, extension, format_id):
    return {
        "url": "https://example.com/audio",
        "format_id": format_id,
        "vcodec": "none",
        "acodec": codec,
        "ext": extension,
    }


def video(codec):
    return {
        "url": "https://example.com/video",
        "format_id": "video",
        "vcodec": codec,
        "acodec": "none",
        "ext": "mp4",
    }


class RoutingTests(unittest.TestCase):

    def test_youtube(self):
        self.assertEqual(
            d.select_engine("https://www.youtube.com/watch?v=test"),
            "yt-dlp",
        )

    def test_other_site(self):
        self.assertEqual(
            d.select_engine("https://example.com/media"),
            "yt-dlp",
        )

    def test_twitter(self):
        for host in ("twitter.com", "x.com", "mobile.twitter.com"):
            with self.subTest(host=host):
                self.assertEqual(
                    d.select_engine(f"https://{host}/user/status/123"),
                    "gallery-dl",
                )

    def test_twitter_profile_rejected(self):
        with self.assertRaises(d.DownloadError):
            d.select_engine("https://x.com/user")

    def test_invalid_urls(self):
        urls = [
            "not a URL",
            "file:///etc/passwd",
            "ftp://example.com/video",
            "https://",
            "https://user:password@example.com/video",
        ]

        for url in urls:
            with self.subTest(url=url):
                with self.assertRaises(d.DownloadError):
                    d.select_engine(url)


class FilenameTests(unittest.TestCase):

    def test_extensions(self):
        for extension in (".mp4", ".m4a", ".mp3", ".flac", ".MP4"):
            with self.subTest(extension=extension):
                self.assertEqual(
                    d.safe_stem("Example" + extension),
                    "Example",
                )

    def test_invalid_characters(self):
        self.assertEqual(d.safe_stem("A/B:C"), "A_B_C")

    def test_unicode(self):
        self.assertEqual(d.safe_stem("Café"), "Café")

    def test_empty_filename(self):
        for name in ("", " ", "..."):
            with self.subTest(name=name):
                with self.assertRaises(d.DownloadError):
                    d.safe_stem(name)

    def test_path_separators_removed(self):
        result = d.safe_stem("../../example")
        self.assertNotIn("/", result)
        self.assertNotIn("\\", result)
        self.assertFalse(result.startswith("."))

    def test_length_limit(self):
        result = d.safe_stem("é" * 200)
        self.assertLessEqual(len(result.encode("utf-8")), 200)


class FormatTests(unittest.TestCase):

    def test_codec_preferences(self):
        codecs = [
            audio("mp4a.40.2", "m4a", "aac"),
            audio("alac", "m4a", "alac"),
            audio("flac", "flac", "flac"),
            audio("mp3", "mp3", "mp3"),
            audio("opus", "webm", "opus"),
            audio("vorbis", "ogg", "vorbis"),
        ]

        for index, preferred in enumerate(codecs):
            for alternative in codecs[index + 1:]:
                with self.subTest(
                    preferred=preferred["format_id"],
                    alternative=alternative["format_id"],
                ):
                    for formats in (
                        [preferred, alternative],
                        [alternative, preferred],
                    ):
                        self.assertEqual(
                            d.select_media(formats)[:2],
                            ("audio", preferred["format_id"]),
                        )

    def test_native_quality_order(self):
        formats = [
            audio("aac", "m4a", "low"),
            audio("aac", "m4a", "high"),
        ]

        self.assertEqual(
            d.select_media(formats)[:2],
            ("audio", "high"),
        )

    def test_video_preferred(self):
        formats = [
            video("avc1"),
            audio("aac", "m4a", "audio"),
        ]

        self.assertEqual(
            d.select_media(formats),
            ("video", None, None),
        )

    def test_av1_remains_video(self):
        formats = [
            video("av01"),
            audio("aac", "m4a", "audio"),
        ]

        self.assertEqual(
            d.select_media(formats),
            ("video", None, None),
        )

    def test_mixcloud_formats(self):
        formats = [
            audio("unknown", "m4a", "http"),
            audio("mp4a.40.2", "mp4", "hls-64"),
            audio("opus", "webm", "dash-low"),
            audio("mp4a.40.2", "mp4", "hls-192"),
            audio("opus", "webm", "dash-high"),
        ]

        self.assertEqual(
            d.select_media(formats)[:2],
            ("audio", "hls-192"),
        )

    def test_no_media(self):
        with self.assertRaises(d.DownloadError):
            d.select_media([])

    def test_drm_formats_excluded(self):
        protected = audio("aac", "m4a", "protected")
        protected["has_drm"] = True

        self.assertEqual(
            d.select_media([
                protected,
                audio("mp3", "mp3", "available"),
            ])[:2],
            ("audio", "available"),
        )


class CookieTests(unittest.TestCase):

    def test_private_cookie_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config"
            cookies = config / "cookies"
            cookies.mkdir(parents=True)

            original = cookies / "youtube.txt"
            original.write_text("test cookies")

            job = root / "job"
            job.mkdir()

            with patch.object(d, "CONFIG_DIR", config):
                copied = d.copy_cookies(
                    "yt-dlp",
                    job,
                    "https://www.youtube.com/watch?v=test",
                )

                self.assertEqual(
                    copied.read_text(),
                    original.read_text(),
                )

                self.assertEqual(
                    copied.stat().st_mode & 0o777,
                    0o600,
                )

                copied.write_text("changed")
                self.assertEqual(
                    original.read_text(),
                    "test cookies",
                )

                self.assertIsNone(
                    d.copy_cookies(
                        "yt-dlp",
                        job,
                        "https://example.com/audio",
                    )
                )


class PublicationTests(unittest.TestCase):

    def test_collision_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "downloads"
            destination.mkdir()

            source = root / "source.m4a"
            source.write_bytes(b"new media")

            original = destination / "Example.m4a"
            original.write_bytes(b"original media")

            with patch.object(d, "DOWNLOAD_DIR", destination):
                published = d.publish_media(source, "Example")

            self.assertEqual(
                published.name,
                "Example (2).m4a",
            )

            self.assertEqual(
                original.read_bytes(),
                b"original media",
            )

            self.assertEqual(
                published.read_bytes(),
                b"new media",
            )

            self.assertEqual(
                published.stat().st_mode & 0o777,
                0o644,
            )

            self.assertEqual(
                published.stat().st_ino,
                source.stat().st_ino,
            )

            source.unlink()

            self.assertTrue(published.exists())
            self.assertEqual(published.stat().st_nlink, 1)


class CommandTests(unittest.TestCase):

    def test_video_command(self):
        command = d.build_command(
            "yt-dlp",
            "https://example.com/video",
            Path("/tmp/media"),
            None,
        )

        self.assertIn("--no-playlist", command)
        self.assertIn("--embed-subs", command)
        self.assertIn("--merge-output-format", command)
        self.assertIn("res,vcodec:h265,acodec:aac", command)

    def test_audio_command(self):
        command = d.build_command(
            "yt-dlp",
            "https://example.com/audio",
            Path("/tmp/media"),
            None,
            "audio",
            "hls-192",
        )

        self.assertEqual(
            command[command.index("-f") + 1],
            "hls-192",
        )

        self.assertNotIn("--embed-subs", command)
        self.assertNotIn("--remux-video", command)

    def test_gallery_command(self):
        command = d.build_command(
            "gallery-dl",
            "https://x.com/user/status/123",
            Path("/tmp/media"),
            None,
        )

        self.assertEqual(command[0], "gallery-dl")
        self.assertIn("extension == 'mp4'", command)


class MediaValidationTests(unittest.TestCase):

    def verify_streams(self, streams, media_type):
        result = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"streams": streams}),
        )

        with patch.object(d.subprocess, "run", return_value=result):
            return d.verify_media(Path("test.mp4"), media_type)

    def test_valid_video(self):
        self.verify_streams(
            [{"codec_type": "video", "codec_name": "h264"}],
            "video",
        )

    def test_av1_rejected(self):
        with self.assertRaises(d.DownloadError):
            self.verify_streams(
                [{"codec_type": "video", "codec_name": "av1"}],
                "video",
            )

    def test_audio_with_artwork(self):
        self.verify_streams(
            [
                {"codec_type": "audio", "codec_name": "aac"},
                {
                    "codec_type": "video",
                    "codec_name": "mjpeg",
                    "disposition": {"attached_pic": 1},
                },
            ],
            "audio",
        )

    def test_audio_rejected_as_video(self):
        with self.assertRaises(d.DownloadError):
            self.verify_streams(
                [{"codec_type": "audio", "codec_name": "aac"}],
                "video",
            )

    def test_empty_streams_rejected(self):
        for media_type in ("video", "audio"):
            with self.subTest(media_type=media_type):
                with self.assertRaises(d.DownloadError):
                    self.verify_streams([], media_type)


class FailureTests(unittest.TestCase):

    def test_failed_download_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staging = root / ".tmp"
            staging.mkdir()

            failed = subprocess.CompletedProcess(
                args=[],
                returncode=1,
            )

            with (
                patch.object(d, "DOWNLOAD_DIR", root),
                patch.object(d, "STAGING_DIR", staging),
                patch.object(d, "CONFIG_DIR", root / "config"),
                patch.object(d.subprocess, "run", return_value=failed),
                patch.object(
                    d.socket,
                    "getaddrinfo",
                    return_value=[
                        (
                            d.socket.AF_INET,
                            d.socket.SOCK_STREAM,
                            6,
                            "",
                            ("8.8.8.8", 443),
                        ),
                    ],
                ),
            ):
                with self.assertRaises(d.DownloadError):
                    d.download("https://x.com/user/status/123")

            self.assertEqual(list(staging.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
