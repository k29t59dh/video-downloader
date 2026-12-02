"""Media download engine for yt-dlp and gallery-dl."""

import argparse
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile

from pathlib import Path
from urllib.parse import urlsplit


CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "/config"))
DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", "/downloads"))
STAGING_DIR = Path(
    os.environ.get(
        "STAGING_DIR",
        str(DOWNLOAD_DIR / ".tmp" / "video-downloader"),
    )
)

TWITTER_HOSTS = {
    "twitter.com",
    "www.twitter.com",
    "mobile.twitter.com",
    "x.com",
    "www.x.com",
    "mobile.x.com",
}


VIDEO_EXTENSIONS = {".mp4"}

AUDIO_EXTENSIONS = {
    ".m4a", ".mp3", ".flac", ".opus", ".ogg", ".oga",
    ".aac", ".wav", ".webm", ".alac", ".aiff", ".aif",
    ".mp4", ".mka", ".m4b",
}

MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS

AUDIO_CODEC_PREFERENCES = (
    ("mp4a", "aac"),
    ("alac",),
    ("flac",),
    ("mp3",),
    ("opus",),
    ("vorbis",),
)


class DownloadError(RuntimeError):
    """A download could not be completed."""


def public_address(value):
    """Determine whether an address is acceptable for public media."""

    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False

    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped

        elif address.scope_id is not None:
            return False

    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_unspecified
    )


def validate_url(url, resolve=False):
    """Validate the initial URL, optionally checking DNS results."""

    if not isinstance(url, str) or not url:
        raise DownloadError("Invalid URL.")

    if any(
        ord(character) <= 32 or ord(character) == 127
        for character in url
    ) or "\\" in url:
        raise DownloadError("Invalid characters in URL.")

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise DownloadError("Invalid URL.") from None

    if parsed.scheme not in ("http", "https"):
        raise DownloadError(
            "Only HTTP and HTTPS URLs are supported."
        )

    if not hostname:
        raise DownloadError("Invalid URL.")

    if parsed.username is not None or parsed.password is not None:
        raise DownloadError(
            "URLs containing credentials are not supported."
        )

    if port == 0:
        raise DownloadError("Invalid destination port.")

    hostname = hostname.lower().rstrip(".")

    if "%" in hostname:
        raise DownloadError("Invalid hostname.")

    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None

    if address is not None:
        if not public_address(hostname):
            raise DownloadError(
                "Nonpublic network destinations are not permitted."
            )

    else:
        try:
            hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError:
            raise DownloadError("Invalid hostname.") from None

        if (
            len(hostname) > 253
            or not all(
                re.fullmatch(
                    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",
                    label,
                )
                for label in hostname.split(".")
            )
        ):
            raise DownloadError("Invalid hostname.")

        if "." not in hostname or hostname.endswith((
            ".localhost",
            ".local",
            ".lan",
            ".internal",
            ".home",
            ".home.arpa",
            ".onion",
        )):
            raise DownloadError(
                "Local network hostnames are not permitted."
            )

        # Reject ambiguous numeric IPv4 spellings.
        if re.fullmatch(
            r"(?:0x[0-9a-f]+|\d+)"
            r"(?:\.(?:0x[0-9a-f]+|\d+))*",
            hostname,
        ):
            raise DownloadError("Invalid IP address.")

    if resolve:
        try:
            results = socket.getaddrinfo(
                hostname,
                port or (443 if parsed.scheme == "https" else 80),
                family=socket.AF_UNSPEC,
                type=socket.SOCK_STREAM,
            )
        except OSError:
            raise DownloadError(
                "Unable to resolve the media hostname."
            ) from None

        addresses = {result[4][0] for result in results}

        if not addresses or not all(
            public_address(value) for value in addresses
        ):
            raise DownloadError(
                "Media hostname resolves to a nonpublic address."
            )

    return parsed, hostname


def select_engine(url):
    """Validate the URL and select a download engine."""

    parsed, hostname = validate_url(url)

    if hostname in TWITTER_HOSTS:
        if not re.fullmatch(
            r"/(?:[^/]+/status|i/web/status)/\d+(?:/video/\d+)?/?",
            parsed.path,
        ):
            raise DownloadError(
                "A Twitter/X URL must identify an individual post."
            )

        return "gallery-dl"

    return "yt-dlp"


def safe_stem(filename):
    """Produce a safe, portable filename without its media extension."""

    filename = filename.strip()

    extension = Path(filename).suffix

    if extension.lower() in MEDIA_EXTENSIONS:
        filename = filename[:-len(extension)]

    filename = re.sub(r'[/\\:*?"<>|\x00-\x1f\x7f]', "_", filename)
    filename = filename.strip(" .")

    if not filename:
        raise DownloadError("Invalid output filename.")

    if len(filename.encode("utf-8")) > 200:
        filename = filename.encode("utf-8")[:200].decode(
            "utf-8", errors="ignore"
        )

    return filename


def copy_cookies(engine, job_dir, url):
    """Create a private working copy of applicable cookies."""

    hostname = urlsplit(url).hostname.lower()

    if engine == "gallery-dl":
        cookie_name = "twitter.txt"
    elif (
        hostname == "youtu.be"
        or hostname == "youtube.com"
        or hostname.endswith(".youtube.com")
    ):
        cookie_name = "youtube.txt"
    else:
        return None

    source = CONFIG_DIR / "cookies" / cookie_name

    if not source.is_file():
        return None

    destination = job_dir / "cookies.txt"

    shutil.copyfile(source, destination)
    destination.chmod(0o600)

    return destination


def ytdlp_base_command(cookies):
    """Construct common yt-dlp arguments."""

    command = [
        "yt-dlp",
        "--ignore-config",
        "--no-js-runtimes",
        "--js-runtimes", "quickjs:/usr/bin/qjs",
        "--no-playlist",
        "--newline",
    ]

    if cookies is not None:
        command.extend(["--cookies", str(cookies)])

    return command


def inspect_formats(url, cookies):
    """Retrieve available media formats without downloading."""

    command = ytdlp_base_command(cookies)

    command.extend([
        "--skip-download",
        "--dump-single-json",
        "--", url,
    ])

    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        text=True,
        check=True,
        timeout=180,
    )

    metadata = json.loads(result.stdout)

    if metadata.get("_type") in ("playlist", "multi_video"):
        raise DownloadError(
            "Please supply a URL for an individual media item."
        )

    return metadata.get("formats") or [metadata]


def select_media(formats):
    """Determine media type and preferred audio format."""

    formats = [
        item for item in formats
        if item.get("url")
        and not item.get("has_drm")
        and item.get("ext") != "mhtml"
        and item.get("protocol") != "mhtml"
    ]

    if any(
        item.get("vcodec") not in (None, "none", "images", "")
        for item in formats
    ):
        return "video", None, None

    audio_formats = [
        item for item in formats
        if item.get("vcodec") == "none"
        and item.get("acodec") not in (None, "none", "")
        and item.get("format_id")
        and (
            "." + item.get("ext", "").lower()
        ) in AUDIO_EXTENSIONS
    ]

    if not audio_formats:
        raise DownloadError("No supported media formats found.")

    def audio_rank(item):
        codec = item["acodec"].lower()

        for rank, prefixes in enumerate(AUDIO_CODEC_PREFERENCES):
            if codec.startswith(prefixes):
                return -rank

        return -len(AUDIO_CODEC_PREFERENCES)

    _, selected = max(
        enumerate(audio_formats),
        key=lambda pair: (audio_rank(pair[1]), pair[0]),
    )

    return (
        "audio",
        selected["format_id"],
        selected["acodec"].lower(),
    )


def build_command(
    engine,
    url,
    media_dir,
    cookies,
    media_type="video",
    format_id=None,
):
    """Construct the appropriate downloader command."""

    if engine == "gallery-dl":
        command = [
            "gallery-dl",
            "--config-ignore",
            "--directory", str(media_dir),
            "--option", "extractor.twitter.videos=true",
            "--option", "extractor.twitter.tweet-endpoint=restid",
            "--filter", "extension == 'mp4'",
        ]

        if cookies is not None:
            command.extend(["--cookies", str(cookies)])

    else:
        command = ytdlp_base_command(cookies)

        command.extend([
            "--max-downloads", "1",
            "--no-simulate",
            "-o", str(media_dir / "%(title).180B.%(ext)s"),
        ])

        if media_type == "video":
            command.extend([
                "--format-sort-force",
                "-f",
                (
                    "bv*[ext=mp4][vcodec!*=av01]"
                    "[acodec~='^(none|mp4a|aac)']"
                    "+ba[ext=m4a]"
                    "/b[ext=mp4][vcodec!*=av01]"
                    "[acodec~='^(mp4a|aac)']"
                ),
                "-S", "res,vcodec:h265,acodec:aac",
                "--merge-output-format", "mp4",
                "--remux-video", "mp4",
                "--embed-subs",
                "--sub-langs", "en.*",
            ])

        else:
            command.extend([
                "-f", format_id,
            ])

    command.extend(["--", url])

    return command


def verify_media(path, expected_type):
    """Verify the downloaded file contains the expected media."""

    result = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_streams",
            "-show_format",
            "-of", "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    metadata = json.loads(result.stdout)
    streams = metadata.get("streams", [])

    video_streams = [
        stream
        for stream in streams
        if stream.get("codec_type") == "video"
        and not stream.get("disposition", {}).get("attached_pic")
    ]

    audio_streams = [
        stream
        for stream in streams
        if stream.get("codec_type") == "audio"
    ]

    if expected_type == "video":
        if not video_streams:
            raise DownloadError(
                f"No video stream found: {path.name}"
            )

        if any(
            stream.get("codec_name") == "av1"
            for stream in video_streams
        ):
            raise DownloadError(
                f"AV1 video is not supported: {path.name}"
            )

    elif expected_type == "audio":
        if not audio_streams:
            raise DownloadError(
                f"No audio stream found: {path.name}"
            )

        if video_streams:
            raise DownloadError(
                f"Unexpected video stream: {path.name}"
            )

    return metadata


def normalize_audio(path, metadata):
    """Remux AAC or ALAC audio to M4A without re-encoding."""

    audio_streams = [
        stream
        for stream in metadata.get("streams", [])
        if stream.get("codec_type") == "audio"
    ]

    codecs = {
        stream.get("codec_name")
        for stream in audio_streams
    }

    if not codecs or not codecs.issubset({"aac", "alac"}):
        return path

    if path.suffix.lower() == ".m4a":
        return path

    destination = path.with_suffix(".m4a")

    print("Remuxing audio to M4A", flush=True)

    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel", "error",
            "-n",
            "-i", str(path),
            "-map", "0:a",
            "-map", "0:v?",
            "-map_metadata", "0",
            "-c", "copy",
            "-movflags", "+faststart",
            str(destination),
        ],
        check=True,
        timeout=600,
    )

    verify_media(destination, "audio")
    path.unlink()

    return destination


def publish_media(source, stem):
    """Publish completed media without overwriting another file."""

    source.chmod(0o644)

    for number in range(1, 10000):
        suffix = "" if number == 1 else f" ({number})"
        destination = (
            DOWNLOAD_DIR
            / f"{stem}{suffix}{source.suffix.lower()}"
        )

        try:
            os.link(source, destination)
        except FileExistsError:
            continue

        return destination

    raise DownloadError("Unable to find an available output filename.")


def download(url, filename=None):
    """Download and publish media from an individual URL."""

    engine = select_engine(url)
    validate_url(url, resolve=True)

    custom_stem = safe_stem(filename) if filename else None

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    STAGING_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)

    if DOWNLOAD_DIR.stat().st_dev != STAGING_DIR.stat().st_dev:
        raise DownloadError(
            "Download and staging directories must share a filesystem."
        )

    print(f"Download engine: {engine}", flush=True)

    with tempfile.TemporaryDirectory(
        prefix="job-", dir=STAGING_DIR
    ) as temporary_directory:

        job_dir = Path(temporary_directory)
        media_dir = job_dir / "media"
        media_dir.mkdir(mode=0o700)

        cookies = copy_cookies(engine, job_dir, url)

        print(
            "Authentication: cookies" if cookies else "Authentication: anonymous",
            flush=True,
        )

        media_type = "video"
        format_id = None

        if engine == "yt-dlp":
            print("Inspecting available formats", flush=True)

            formats = inspect_formats(url, cookies)

            media_type, format_id, audio_codec = select_media(
                formats
            )

            if media_type == "audio":
                print(
                    f"Selected audio codec: {audio_codec}",
                    flush=True,
                )

        print(f"Media type: {media_type}", flush=True)

        command = build_command(
            engine,
            url,
            media_dir,
            cookies,
            media_type,
            format_id,
        )

        result = subprocess.run(command, cwd=media_dir)

        # yt-dlp uses exit code 101 when its download limit is reached.
        accepted_codes = (0, 101) if engine == "yt-dlp" else (0,)

        if result.returncode not in accepted_codes:
            raise DownloadError(
                f"{engine} exited with code {result.returncode}."
            )

        allowed_extensions = (
            VIDEO_EXTENSIONS
            if media_type == "video"
            else AUDIO_EXTENSIONS
        )

        files = sorted(
            path
            for path in media_dir.iterdir()
            if path.is_file()
            and not path.is_symlink()
            and path.suffix.lower() in allowed_extensions
        )

        if not files:
            raise DownloadError("No supported media was downloaded.")

        if engine == "yt-dlp" and len(files) != 1:
            raise DownloadError("Expected exactly one downloaded media file.")

        # Validate every file before publishing any of them.
        verified_files = []

        for path in files:
            print(f"Verifying: {path.name}", flush=True)

            metadata = verify_media(path, media_type)

            if media_type == "audio":
                path = normalize_audio(path, metadata)

            verified_files.append(path)

        files = verified_files

        completed = []

        for number, path in enumerate(files, start=1):
            if custom_stem:
                stem = custom_stem

                if len(files) > 1:
                    stem = f"{stem} - {number:02d}"
            else:
                stem = safe_stem(path.stem)

            destination = publish_media(path, stem)

            completed.append(destination)
            print(f"Completed: {destination}", flush=True)

        return completed


def main():
    parser = argparse.ArgumentParser(
        description="Download media using yt-dlp or gallery-dl."
    )

    parser.add_argument("url", help="Media or Twitter/X post URL")
    parser.add_argument(
        "--filename",
        help="Optional custom output filename",
    )

    args = parser.parse_args()

    os.umask(0o077)

    try:
        download(args.url, args.filename)
    except (
        DownloadError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        parser.exit(1, f"Error: {error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "\nDownload interrupted.\n")


if __name__ == "__main__":
    main()
