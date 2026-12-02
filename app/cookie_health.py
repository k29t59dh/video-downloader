"""Read-only authentication testing for installed cookies."""

import hashlib
import os
import re
import subprocess
import tempfile
import time

from pathlib import Path

from app.cookies import (
    CookieError,
    MAX_COOKIE_BYTES,
    validate_cookies,
)


YOUTUBE_TEST_URL = (
    "https://www.youtube.com/watch?v=7t0SqerlBA0"
)

TWITTER_TEST_URL = "https://x.com/i/bookmarks"

PROBE_TIMEOUT = 45


RESULT_MESSAGES = {
    "valid": "Authentication verified.",
    "rejected": "Authentication rejected by the service.",
    "invalid_file": "Invalid authentication cookie file.",
    "unreadable": "Authentication cookie file could not be read.",
    "inconclusive": "Authentication could not be verified.",
    "missing": "No cookie file installed.",
}


def build_probe(service, cookie_path=None):
    """Construct a metadata-only authentication probe."""

    if service == "youtube":
        command = [
            "yt-dlp",
            "--ignore-config",
            "--no-js-runtimes",
            "--js-runtimes", "quickjs:/usr/bin/qjs",
            "--no-playlist",
            "--skip-download",
            "--simulate",
            "--socket-timeout", "10",
            "--retries", "0",
            "--extractor-retries", "0",
            "--print", "id",
        ]

        url = YOUTUBE_TEST_URL

    elif service == "twitter":
        command = [
            "gallery-dl",
            "--config-ignore",
            "--simulate",
            "--range", "1",
            "--post-range", "1",
            "--retries", "0",
            "--http-timeout", "10",
        ]

        url = TWITTER_TEST_URL

    else:
        raise CookieError("Unknown cookie service.")

    if cookie_path is not None:
        command.extend(["--cookies", str(cookie_path)])

    command.extend(["--", url])

    return command


def run_probe(command, stop_event=None):
    """Execute a bounded metadata-only request."""

    # Reuse the existing process-group cleanup mechanism.
    from app.worker import terminate_process_group

    if stop_event is not None and stop_event.is_set():
        return None, False, ""

    with tempfile.TemporaryFile() as output:
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=errors,
                start_new_session=True,
            )

            try:
                deadline = time.monotonic() + PROBE_TIMEOUT

                while True:
                    if (
                        stop_event is not None
                        and stop_event.is_set()
                    ):
                        return None, False, ""

                    remaining = deadline - time.monotonic()

                    if remaining <= 0:
                        return None, False, ""

                    try:
                        process.wait(
                            timeout=min(0.25, remaining)
                        )
                        break

                    except subprocess.TimeoutExpired:
                        continue

            finally:
                terminate_process_group(process)

            output.seek(0, os.SEEK_END)
            produced_output = output.tell() > 0

            errors.seek(0, os.SEEK_END)
            errors.seek(max(0, errors.tell() - 65536))

            diagnostics = errors.read(65536).decode(
                "utf-8", errors="replace"
            )

            return (
                process.returncode,
                produced_output,
                diagnostics,
            )


def classify_probe(service, result):
    """Classify a probe without exposing raw diagnostics."""

    code, produced_output, diagnostics = result

    if code is None:
        return "inconclusive"

    if re.search(
        r"429|rate.limit|timed.out|timeout|"
        r"connection refused|connection reset|"
        r"temporary failure|unable to resolve|"
        r"certificate verify failed",
        diagnostics,
        re.IGNORECASE,
    ):
        return "inconclusive"

    if code == 0:
        if service == "youtube" and not produced_output:
            return "inconclusive"

        return "success"

    if service == "youtube":
        if re.search(
            r"confirm your age|age.restrict|"
            r"sign in to confirm your age",
            diagnostics,
            re.IGNORECASE,
        ):
            return "authentication_required"

    elif service == "twitter":
        if code == 16 and re.search(
            r"login required|AuthRequired|"
            r"AuthenticationError|AuthorizationError|"
            r"login rejected",
            diagnostics,
            re.IGNORECASE,
        ):
            return "authentication_required"

    return "inconclusive"


def authentication_result(service, cookie_path, runner):
    """Compare authenticated and anonymous requests."""

    authenticated = classify_probe(
        service,
        runner(build_probe(service, cookie_path)),
    )

    if authenticated == "inconclusive":
        return "inconclusive"

    anonymous = classify_probe(
        service,
        runner(build_probe(service)),
    )

    if anonymous != "authentication_required":
        return "inconclusive"

    if authenticated == "success":
        return "valid"

    if authenticated == "authentication_required":
        return "rejected"

    return "inconclusive"


def test_cookies(store, service, runner=None):
    """Test a private snapshot of installed authentication cookies."""

    if runner is None:
        runner = run_probe

    path = store.path(service)

    fingerprint = None

    def result(status):
        return {
            "service": service,
            "status": status,
            "message": RESULT_MESSAGES[status],
            "fingerprint": fingerprint,
        }

    try:
        try:
            with store.locked():
                content = store.read_private(path)
        except (OSError, CookieError):
            return result("unreadable")

        if content is None:
            return result("missing")

        fingerprint = hashlib.sha256(content).hexdigest()

        if len(content) > MAX_COOKIE_BYTES:
            return result("invalid_file")

        try:
            sanitized, _, _ = validate_cookies(
                service,
                content.decode("utf-8"),
            )
        except (CookieError, UnicodeError):
            return result("invalid_file")

        with tempfile.TemporaryDirectory(
            prefix="vdl-cookie-test-"
        ) as directory:
            snapshot = Path(directory) / "cookies.txt"

            descriptor = os.open(
                snapshot,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )

            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                file.write(sanitized)

            status = authentication_result(
                service,
                snapshot,
                runner,
            )

        # Do not attribute an old test to a replacement file.
        with store.locked():
            current = store.read_private(path)

        if current is None:
            fingerprint = None
            return result("missing")

        if hashlib.sha256(current).hexdigest() != fingerprint:
            return result("inconclusive")

        return result(status)

    except (OSError, CookieError, subprocess.SubprocessError):
        return result("inconclusive")
