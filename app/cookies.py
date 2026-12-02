"""Private storage of service-specific authentication cookies."""

import os
import fcntl
import re
import stat
import tempfile

from contextlib import contextmanager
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

    def previous_path(self, service):
        return self.path(service).with_suffix(".previous.txt")

    @contextmanager
    def locked(self):
        lock = self.directory / ".cookies.lock"

        descriptor = os.open(
            lock,
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )

        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    @staticmethod
    def read_private(path):
        try:
            descriptor = os.open(
                path,
                os.O_RDONLY | os.O_NOFOLLOW,
            )
        except FileNotFoundError:
            return None

        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(
                os.fstat(stream.fileno()).st_mode
            ):
                raise CookieError("Invalid cookie storage file.")

            return stream.read()

    @staticmethod
    def cookie_entries(content):
        return sorted(
            line.strip()
            for line in content.splitlines()
            if line.strip()
            and (
                not line.startswith(b"#")
                or line.startswith(b"#HttpOnly_")
            )
        )

    def atomic_write(self, path, content):
        descriptor, temporary = tempfile.mkstemp(
            prefix=".cookies-",
            dir=self.directory,
        )

        try:
            with os.fdopen(descriptor, "wb") as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(content)
                output.flush()
                os.fsync(output.fileno())

            os.replace(temporary, path)

        finally:
            Path(temporary).unlink(missing_ok=True)

    def status(self, service):
        path = self.path(service)

        result = {
            "service": service,
            "label": SERVICES[service]["label"],
            "installed": False,
            "modified_at": None,
            "previous_available": False,
            "previous_modified_at": None,
        }

        try:
            previous = self.previous_path(service).lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(previous.st_mode):
                raise CookieError("Invalid cookie backup file.")

            result["previous_available"] = True
            result["previous_modified_at"] = datetime.fromtimestamp(
                previous.st_mtime,
                timezone.utc,
            ).isoformat()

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

        new = sanitized.encode("utf-8")

        with self.locked():
            current = self.read_private(path)

            changed = (
                current is None
                or self.cookie_entries(current)
                != self.cookie_entries(new)
            )

            if changed:
                if current is not None:
                    self.atomic_write(
                        self.previous_path(service),
                        current,
                    )

                self.atomic_write(path, new)

            result = self.status(service)
            result["accepted"] = accepted
            result["discarded"] = discarded
            result["changed"] = changed

            return result

    def remove(self, service):
        path = self.path(service)

        with self.locked():
            current = self.read_private(path)

            if current is not None:
                self.atomic_write(
                    self.previous_path(service),
                    current,
                )

                path.unlink()

            return self.status(service)

    def restore(self, service):
        path = self.path(service)
        previous_path = self.previous_path(service)

        with self.locked():
            previous = self.read_private(previous_path)

            if previous is None:
                raise CookieError("No previous cookie file available.")

            current = self.read_private(path)

            self.atomic_write(path, previous)

            if current is None:
                previous_path.unlink()
            else:
                self.atomic_write(previous_path, current)

            return self.status(service)
