"""Supervise the web server and download worker."""

import os
import signal
import subprocess
import sys
import threading
import time


SHUTDOWN_TIMEOUT = 20


def check_directories():
    """Validate mounted directories before starting services."""

    for directory in ("/config", "/downloads"):
        if not os.path.isdir(directory):
            raise RuntimeError(
                f"{directory} is not a directory."
            )

        if not os.access(directory, os.W_OK | os.X_OK):
            raise RuntimeError(
                f"{directory} is not writable by "
                f"UID {os.getuid()}, GID {os.getgid()}. "
                "Check the host directory ownership and permissions."
            )

    os.chmod("/config", 0o700)


def service_commands():
    """Return commands for both application services."""

    return {
        "download-worker": [
            sys.executable,
            "-u",
            "-m",
            "app.worker",
        ],
        "web-server": [
            sys.executable,
            "-m",
            "gunicorn",
            "--bind", "0.0.0.0:8895",
            "--workers", "1",
            "--worker-class", "gthread",
            "--threads", "4",
            "--timeout", "120",
            "--graceful-timeout", "15",
            "app.web:create_app()",
        ],
    }


def stop_services(processes):
    """Request graceful shutdown, then enforce a deadline."""

    for name, process in processes.items():
        if process.poll() is None:
            print(f"Stopping {name}...", flush=True)

            try:
                process.terminate()
            except ProcessLookupError:
                pass

    deadline = time.monotonic() + SHUTDOWN_TIMEOUT

    while time.monotonic() < deadline:
        if all(
            process.poll() is not None
            for process in processes.values()
        ):
            break

        time.sleep(0.1)

    for name, process in processes.items():
        if process.poll() is None:
            print(
                f"Forcing termination of {name}.",
                flush=True,
            )

            try:
                process.kill()
            except ProcessLookupError:
                pass

        process.wait()


def main():
    os.umask(0o077)

    stopping = threading.Event()
    processes = {}
    exit_code = 0

    def request_shutdown(signum, frame):
        stopping.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)

    try:
        check_directories()

        for name, command in service_commands().items():
            if stopping.is_set():
                break

            print(f"Starting {name}...", flush=True)

            processes[name] = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
            )

        while not stopping.is_set():
            for name, process in processes.items():
                code = process.poll()

                if code is not None:
                    print(
                        f"{name} exited unexpectedly: {code}",
                        file=sys.stderr,
                        flush=True,
                    )

                    exit_code = 1
                    stopping.set()
                    break

            stopping.wait(0.5)

    except Exception as error:
        print(
            f"Supervisor error: {error}",
            file=sys.stderr,
            flush=True,
        )

        exit_code = 1

    finally:
        stop_services(processes)

    print("Video Downloader stopped.", flush=True)

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
