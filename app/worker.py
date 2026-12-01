"""Background worker for persistent download jobs."""

import argparse
import fcntl
import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import threading
import time

from contextlib import contextmanager
from pathlib import Path

from app.downloader import STAGING_DIR
from app.jobs import JobStore


POLL_INTERVAL = 1.0
DEFAULT_TIMEOUT = 21600
TERMINATION_GRACE = 5.0
MAX_LOG_BYTES = 4 * 1024 * 1024
MAX_LINE_BYTES = 65536


PROGRESS_PATTERN = re.compile(
    r"\[download\]\s+(\d+(?:\.\d+)?)%"
    r".*?\bat\s+(.+?)\s+ETA\s+(\S+)"
)


class WorkerError(RuntimeError):
    """A worker operation failed."""


class WorkerBusy(WorkerError):
    """Another worker already holds the exclusive lock."""


def parse_progress(line):
    """Extract progress information from downloader output."""

    match = PROGRESS_PATTERN.search(line)

    if match:
        return {
            "phase": "Downloading stream",
            "progress": float(match.group(1)),
            "speed": match.group(2),
            "eta": match.group(3),
        }

    if line.startswith("Inspecting available formats"):
        return {"phase": "Inspecting formats"}

    if line.startswith("[download] Destination:"):
        return {
            "phase": "Downloading stream",
            "progress": 0,
            "speed": "",
            "eta": "",
        }

    if line.startswith((
        "[Merger]",
        "[VideoRemuxer]",
        "[Fixup",
        "[EmbedSubtitle]",
        "Remuxing audio",
    )):
        return {
            "phase": "Processing media",
            "speed": "",
            "eta": "",
        }

    if line.startswith("Verifying:"):
        return {
            "phase": "Verifying media",
            "speed": "",
            "eta": "",
        }

    if line.startswith("Completed:"):
        return {"phase": "Publishing media"}

    return {}


def redact_log(line):
    """Remove URL query strings and obvious credential fields."""

    line = re.sub(
        r"(https?://[^\s?'\"<>]+)\?[^\s'\"<>]+",
        r"\1?[redacted]",
        line,
    )

    line = re.sub(
        r"(?i)\b(authorization|cookie|set-cookie)"
        r"\s*:\s*.*",
        r"\1: [redacted]",
        line,
    )

    return line


@contextmanager
def exclusive_lock(path):
    """Allow only one worker per application state directory."""

    descriptor = os.open(
        path,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )

    try:
        try:
            fcntl.flock(
                descriptor,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except BlockingIOError as error:
            raise WorkerBusy(
                "Another download worker is already running."
            ) from error

        yield

    finally:
        os.close(descriptor)


def signal_process_group(process, sig):
    """Signal a process group, handling macOS exit races."""

    try:
        os.killpg(process.pid, sig)
        return True

    except ProcessLookupError:
        return False

    except PermissionError as error:
        # macOS can report EPERM while a process is
        # exiting, before waitpid can reap its status.
        if process.poll() is None:
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                raise error from None

        # The leader has now been reaped. Descendants
        # may still exist, so retry the group signal.
        try:
            os.killpg(process.pid, sig)
            return True

        except ProcessLookupError:
            return False


def terminate_process_group(process, grace=TERMINATION_GRACE):
    """Terminate a downloader and its descendant processes."""

    if not signal_process_group(process, signal.SIGTERM):
        process.wait()
        return

    deadline = time.monotonic() + grace

    while time.monotonic() < deadline:
        process.poll()

        if not signal_process_group(process, 0):
            break

        time.sleep(0.1)

    else:
        signal_process_group(process, signal.SIGKILL)

    process.wait()


CHILD_SCRIPT = """
import json
import os
import sys

from pathlib import Path
from app.downloader import download

os.umask(0o077)

result_path = Path(sys.argv[1])
url = sys.argv[2]
filename = sys.argv[3] or None

try:
    outputs = download(url, filename)
except Exception as error:
    print(f"Error: {error}", file=sys.stderr, flush=True)
    sys.exit(1)

temporary = result_path.with_suffix(".tmp")

temporary.write_text(
    json.dumps([str(path) for path in outputs]),
    encoding="utf-8",
)

os.replace(temporary, result_path)
"""


class DownloadWorker:
    """Execute persistent jobs one at a time."""

    def __init__(
        self,
        store=None,
        staging_dir=None,
        timeout=DEFAULT_TIMEOUT,
        poll_interval=POLL_INTERVAL,
    ):
        self.store = store if store is not None else JobStore()

        self.staging_dir = Path(
            staging_dir if staging_dir is not None
            else STAGING_DIR
        )

        self.work_dir = self.staging_dir / "worker-jobs"
        self.work_dir.mkdir(
            parents=True, exist_ok=True, mode=0o700
        )

        self.timeout = float(timeout)
        self.poll_interval = float(poll_interval)

        if self.timeout <= 0 or self.poll_interval <= 0:
            raise ValueError(
                "Timeout and polling interval must be positive."
            )

        self.stop_event = threading.Event()

    def stop(self):
        """Request a graceful worker shutdown."""

        self.stop_event.set()

    def cleanup_abandoned(self):
        """Remove private directories left by interrupted workers."""

        for path in self.work_dir.iterdir():
            if not re.fullmatch(r"[0-9a-f]{32}", path.name):
                continue

            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)

    def build_child_command(self, job, result_path):
        """Execute the existing download engine in isolation."""

        return [
            sys.executable,
            "-u",
            "-c", CHILD_SCRIPT,
            str(result_path),
            job["url"],
            job["filename"] or "",
        ]

    def execute_job(self, job):
        """Execute one claimed job and record its result."""

        job_id = job["id"]

        directory = self.work_dir / job_id
        result_path = directory / "result.json"

        process = None
        outputs = []
        error = None
        status = "failed"

        log_bytes = 0
        log_truncated = False
        last_progress_update = 0.0
        last_error = None

        try:
            directory.mkdir(mode=0o700)

            environment = os.environ.copy()
            environment["STAGING_DIR"] = str(directory)
            environment["PYTHONUNBUFFERED"] = "1"

            command = self.build_child_command(
                job, result_path
            )

            with self.store.log_path(job_id).open(
                "w", encoding="utf-8"
            ) as log:

                os.fchmod(log.fileno(), 0o600)

                def handle_line(raw_line):
                    nonlocal log_bytes
                    nonlocal log_truncated
                    nonlocal last_progress_update
                    nonlocal last_error

                    line = raw_line.decode(
                        "utf-8", errors="replace"
                    ).rstrip()

                    line = redact_log(line)
                    encoded = (line + "\n").encode("utf-8")

                    if log_bytes + len(encoded) <= MAX_LOG_BYTES:
                        log.write(line + "\n")
                        log.flush()
                        log_bytes += len(encoded)

                    elif not log_truncated:
                        log.write(
                            "\n[Worker] Log size limit reached.\n"
                        )
                        log.flush()
                        log_truncated = True

                    if line.startswith(("Error:", "ERROR:")):
                        last_error = line[:1000]

                    progress = parse_progress(line)

                    if progress:
                        now = time.monotonic()

                        if (
                            "progress" not in progress
                            or progress.get("progress") == 0
                            or now - last_progress_update >= 1
                        ):
                            self.store.update_progress(
                                job_id, **progress
                            )

                            last_progress_update = now

                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    env=environment,
                )

                deadline = time.monotonic() + self.timeout
                next_check = 0.0
                buffer = b""

                with selectors.DefaultSelector() as selector:
                    selector.register(
                        process.stdout,
                        selectors.EVENT_READ,
                    )

                    while True:
                        now = time.monotonic()

                        if now >= next_check:
                            if self.stop_event.is_set():
                                error = (
                                    "Interrupted by worker shutdown."
                                )
                                break

                            if self.store.cancellation_requested(
                                job_id
                            ):
                                status = "cancelled"
                                error = "Cancelled by user."
                                break

                            next_check = (
                                now + self.poll_interval
                            )

                        if now >= deadline:
                            error = "Download timeout exceeded."
                            break

                        if not selector.get_map():
                            if process.poll() is not None:
                                break

                            time.sleep(0.1)
                            continue

                        events = selector.select(timeout=0.25)

                        for key, _ in events:
                            chunk = os.read(
                                key.fileobj.fileno(), 65536
                            )

                            if not chunk:
                                selector.unregister(key.fileobj)
                                continue

                            buffer += chunk

                            while b"\n" in buffer:
                                line, buffer = buffer.split(
                                    b"\n", 1
                                )
                                handle_line(line)

                            if len(buffer) > MAX_LINE_BYTES:
                                handle_line(
                                    buffer[:MAX_LINE_BYTES]
                                )
                                buffer = buffer[MAX_LINE_BYTES:]

                    if buffer:
                        handle_line(buffer)

                terminate_process_group(process)
                process.stdout.close()

                returncode = process.returncode
                process = None

                if result_path.is_file():
                    outputs = json.loads(
                        result_path.read_text(
                            encoding="utf-8"
                        )
                    )

                    if (
                        isinstance(outputs, list)
                        and outputs
                        and all(
                            isinstance(item, str)
                            for item in outputs
                        )
                    ):
                        status = "completed"
                        error = None
                    else:
                        outputs = []
                        error = "Invalid download result."

                elif error is None:
                    error = last_error or (
                        "Download process exited with code "
                        f"{returncode}."
                    )

        except Exception as exception:
            status = "failed"
            error = redact_log(str(exception))[:1000]

        finally:
            if process is not None:
                try:
                    terminate_process_group(process)
                finally:
                    if process.stdout is not None:
                        process.stdout.close()

            if directory.is_dir() and not directory.is_symlink():
                shutil.rmtree(directory)

        return self.store.finish(
            job_id,
            status,
            outputs=outputs,
            error=error,
        )

    def run(self, once=False):
        """Process queued jobs until stopped."""

        lock_path = self.store.state_dir / "worker.lock"

        with exclusive_lock(lock_path):
            recovered = self.store.recover_interrupted()

            if recovered:
                print(
                    f"Recovered {recovered} interrupted job(s).",
                    flush=True,
                )

            self.cleanup_abandoned()

            print("Download worker started.", flush=True)

            while not self.stop_event.is_set():
                job = self.store.claim_next()

                if job is not None:
                    print(
                        f"Starting job {job['id']}",
                        flush=True,
                    )

                    result = self.execute_job(job)

                    print(
                        f"Job {job['id']}: {result['status']}",
                        flush=True,
                    )

                if once:
                    break

                if job is None:
                    self.stop_event.wait(self.poll_interval)

            print("Download worker stopped.", flush=True)


def main():
    parser = argparse.ArgumentParser(
        description="Run the persistent download worker."
    )

    parser.add_argument(
        "--once",
        action="store_true",
        help="Process at most one queued job and exit.",
    )

    parser.add_argument(
        "--timeout",
        type=float,
        default=float(
            os.environ.get(
                "JOB_TIMEOUT", DEFAULT_TIMEOUT
            )
        ),
        help="Maximum duration of one job, in seconds.",
    )

    args = parser.parse_args()

    os.umask(0o077)

    worker = DownloadWorker(timeout=args.timeout)

    def stop_worker(signum, frame):
        worker.stop()

    signal.signal(signal.SIGTERM, stop_worker)
    signal.signal(signal.SIGINT, stop_worker)

    try:
        worker.run(once=args.once)
    except WorkerError as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
