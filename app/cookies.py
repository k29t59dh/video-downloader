"""Private storage of service-specific authentication cookies."""

import os
import re
import stat
import tempfile

from datetime import datetime, timezone
from pathlib import Path


MAX_COOKIE_BYTES = 128 * 1024

SERVICES = {
    "youtube": {
        "label": "YouTube",
        "domains": ("youtube.com", "google.com", "youtu.be"),
    },
    "twitter": {
        "label": "Twitter / X",
        "domains": ("twitter.com", "x.com"),
    },
}


class CookieError(ValueError):
    """Invalid cookie file or cookie management operation."""


def validate_cookies(service, content):
    """Validate Netscape cookies and retain service-specific entries."""

    if service not in SERVICES:
        raise CookieError("Unknown cookie service.")

    if not isinstance(content, str):
        raise CookieError("Expected a text cookie file.")

    if len(content.encode("utf-8")) > MAX_COOKIE_BYTES:
        raise CookieError("Cookie file exceeds 128 KiB.")

    if "\x00" in content:
        raise CookieError("Invalid cookie file.")

    lines = content.lstrip("\ufeff").splitlines()

    if not lines or lines[0].strip() not in {
        "# Netscape HTTP Cookie File",
        "# HTTP Cookie File",
    }:
        raise CookieError(
            "Expected a Netscape-format cookies.txt file."
        )

    domains = SERVICES[service]["domains"]

    accepted = []
    discarded = 0

    for number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue

        if line.startswith("#") and not line.startswith("#HttpOnly_"):
            continue

        fields = line.split("\t")

        if len(fields) != 7:
            raise CookieError(
                f"Invalid cookie entry on line {number}."
            )

        domain, subdomains, path, secure, expiry, name, value = fields

        if domain.startswith("#HttpOnly_"):
            domain = domain[len("#HttpOnly_"):]

        domain = domain.removeprefix(".").lower()

        if (
            not re.fullmatch(r"[a-z0-9.-]+", domain)
            or domain.startswith(".")
            or domain.endswith(".")
            or ".." in domain
            or subdomains not in {"TRUE", "FALSE"}
            or secure not in {"TRUE", "FALSE"}
            or not path.startswith("/")
            or (expiry and not expiry.isascii())
            or (expiry and not expiry.isdigit())
            or not (name or value)
        ):
            raise CookieError(
                f"Invalid cookie entry on line {number}."
            )

        if any(
            domain == allowed
            or domain.endswith("." + allowed)
            for allowed in domains
        ):
            accepted.append(line)
        else:
            discarded += 1

    if not accepted:
        raise CookieError(
            "No cookies for the selected service were found."
        )

    sanitized = (
        "# Netscape HTTP Cookie File\n"
        "# Managed by Video Downloader\n\n"
        + "\n".join(accepted)
        + "\n"
    )

    return sanitized, len(accepted), discarded


class CookieStore:
    """Manage private cookie files without exposing their contents."""

    def __init__(self, config_dir):
        self.directory = Path(config_dir) / "cookies"

        self.directory.mkdir(
            parents=True,
            exist_ok=True,
            mode=0o700,
        )

        self.directory.chmod(0o700)

    def path(self, service):
        if service not in SERVICES:
            raise CookieError("Unknown cookie service.")

        return self.directory / f"{service}.txt"

    def status(self, service):
        path = self.path(service)

        result = {
            "service": service,
            "label": SERVICES[service]["label"],
            "installed": False,
            "modified_at": None,
        }

        try:
            metadata = path.lstat()
        except FileNotFoundError:
            return result

        if not stat.S_ISREG(metadata.st_mode):
            raise CookieError("Invalid cookie storage file.")

        result["installed"] = True

        result["modified_at"] = datetime.fromtimestamp(
            metadata.st_mtime,
            timezone.utc,
        ).isoformat()

        return result

    def list_services(self):
        return [
            self.status(service)
            for service in SERVICES
        ]

    def install(self, service, content):
        path = self.path(service)

        sanitized, accepted, discarded = validate_cookies(
            service,
            content,
        )

        descriptor, temporary = tempfile.mkstemp(
            prefix=".cookies-",
            dir=self.directory,
        )

        try:
            with os.fdopen(
                descriptor,
                "w",
                encoding="utf-8",
            ) as output:

                os.fchmod(output.fileno(), 0o600)
                output.write(sanitized)
                output.flush()
                os.fsync(output.fileno())

            os.replace(temporary, path)

        finally:
            Path(temporary).unlink(missing_ok=True)

        result = self.status(service)
        result["accepted"] = accepted
        result["discarded"] = discarded

        return result

    def remove(self, service):
        self.path(service).unlink(missing_ok=True)

        return self.status(service)
