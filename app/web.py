"""Authenticated web interface for Video Downloader."""

import argparse
import getpass
import hmac
import json
import os
import re
import secrets
import tempfile

from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

from werkzeug.security import (
    check_password_hash,
    generate_password_hash,
)

from app.downloader import (
    CONFIG_DIR,
    DOWNLOAD_DIR,
    DownloadError,
)

from app.jobs import JobStore, JobError
from app.cookies import CookieStore, CookieError
from app.cookie_state import CookieHealthStore
from app.cookie_schedule import schedule_settings
from app.notifications import (
    NotificationStore,
    NotificationError,
)


MAX_URL_LENGTH = 8192
MAX_FILENAME_LENGTH = 1024
MIN_PASSWORD_LENGTH = 12



def configure_password(state_dir, password):
    """Store a password hash and a new session signing key."""

    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Password must contain at least "
            f"{MIN_PASSWORD_LENGTH} characters."
        )

    state_dir = Path(state_dir)

    state_dir.mkdir(
        parents=True, exist_ok=True, mode=0o700
    )

    credentials = {
        "password_hash": generate_password_hash(password),
        "secret_key": secrets.token_hex(32),
    }

    descriptor, temporary = tempfile.mkstemp(
        prefix=".auth-",
        dir=state_dir,
    )

    try:
        with os.fdopen(
            descriptor, "w", encoding="utf-8"
        ) as output:
            os.fchmod(output.fileno(), 0o600)
            json.dump(credentials, output)
            output.flush()
            os.fsync(output.fileno())

        os.replace(
            temporary,
            state_dir / "auth.json",
        )

    finally:
        Path(temporary).unlink(missing_ok=True)


def load_credentials(state_dir):
    """Load previously configured authentication settings."""

    path = Path(state_dir) / "auth.json"

    if not path.is_file():
        raise RuntimeError(
            "Administrator password not configured. "
            "Run python -m app.web --set-password."
        )

    credentials = json.loads(
        path.read_text(encoding="utf-8")
    )

    if not all(
        isinstance(credentials.get(key), str)
        and credentials[key]
        for key in ("password_hash", "secret_key")
    ):
        raise RuntimeError(
            "Invalid authentication configuration."
        )

    return credentials



def load_session_key(state_dir):
    """Create or load a persistent anonymous session key."""

    state_dir = Path(state_dir)
    path = state_dir / "session.key"

    if not path.exists():
        descriptor, temporary = tempfile.mkstemp(
            prefix=".session-",
            dir=state_dir,
        )

        try:
            with os.fdopen(
                descriptor, "w", encoding="utf-8"
            ) as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(secrets.token_hex(32))
                output.flush()
                os.fsync(output.fileno())

            try:
                os.link(temporary, path)
            except FileExistsError:
                # Another web process created the key first.
                pass

        finally:
            Path(temporary).unlink(missing_ok=True)

    key = path.read_text(encoding="utf-8").strip()

    if len(key) != 64 or any(
        char not in "0123456789abcdef"
        for char in key
    ):
        raise RuntimeError("Invalid session signing key.")

    return key


def authentication_required():
    """Read the optional authentication configuration."""

    value = os.environ.get(
        "AUTH_REQUIRED", "false"
    ).strip().lower()

    if value in {"1", "true", "yes", "on"}:
        return True

    if value in {"0", "false", "no", "off"}:
        return False

    raise RuntimeError(
        "Invalid AUTH_REQUIRED configuration."
    )


def cookie_management_allowed():
    """Read the optional browser cookie management setting."""

    value = os.environ.get(
        "ALLOW_COOKIE_MANAGEMENT", "false"
    ).strip().lower()

    if value in {"1", "true", "yes", "on"}:
        return True

    if value in {"0", "false", "no", "off"}:
        return False

    raise RuntimeError(
        "Invalid ALLOW_COOKIE_MANAGEMENT configuration."
    )


def create_app(
    state_dir=None,
    download_dir=None,
    auth_required=None,
):
    """Create the Flask application."""

    store = JobStore(state_dir)
    cookie_store = CookieStore(store.state_dir.parent)
    cookie_health = CookieHealthStore(store)
    notifications = NotificationStore(store)
    cookie_schedule = schedule_settings()

    downloads = Path(
        download_dir if download_dir is not None
        else DOWNLOAD_DIR
    ).resolve()

    if auth_required is None:
        auth_required = authentication_required()

    credentials = (
        load_credentials(store.state_dir)
        if auth_required else None
    )

    secret_key = (
        credentials["secret_key"]
        if auth_required
        else load_session_key(store.state_dir)
    )

    app = Flask(__name__)

    app.config.update(
        SECRET_KEY=secret_key,
        AUTH_REQUIRED=auth_required,
        ALLOW_COOKIE_MANAGEMENT=cookie_management_allowed(),
        SESSION_COOKIE_NAME=(
            os.environ.get("SESSION_COOKIE_NAME", "").strip()
            or "video_downloader_session"
        ),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=(
            os.environ.get("SECURE_COOKIE", "0") == "1"
        ),
        MAX_CONTENT_LENGTH=32768,
    )

    @app.context_processor
    def build_information():
        revision = os.environ.get(
            "BUILD_REVISION", ""
        ).strip().lower()

        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            revision = None

        return {
            "build_revision": revision,
            "build_short": revision[:7] if revision else None,
        }

    trusted_hosts = os.environ.get("TRUSTED_HOSTS", "").strip()

    if trusted_hosts:
        hosts = [
            host.strip()
            for host in trusted_hosts.split(",")
            if host.strip()
        ]

        if not hosts:
            raise RuntimeError(
                "TRUSTED_HOSTS must contain at least one hostname."
            )

        app.config["TRUSTED_HOSTS"] = hosts

    def prefill_url():
        url = request.args.get("url", "").strip()

        if len(url) > MAX_URL_LENGTH:
            return ""

        if not url.lower().startswith(
            ("http://", "https://")
        ):
            return ""

        return url

    def csrf_token():
        token = session.get("csrf_token")

        if not token:
            token = secrets.token_urlsafe(32)
            session["csrf_token"] = token

        return token

    def valid_csrf():
        expected = session.get("csrf_token")

        supplied = (
            request.headers.get("X-CSRF-Token")
            or request.form.get("csrf_token")
        )

        return (
            isinstance(expected, str)
            and isinstance(supplied, str)
            and hmac.compare_digest(expected, supplied)
        )

    def authenticated(function):
        @wraps(function)
        def wrapper(*args, **kwargs):
            if (
                app.config["AUTH_REQUIRED"]
                and not session.get("authenticated")
            ):
                if request.path.startswith("/api/"):
                    return jsonify(
                        error="Authentication required."
                    ), 401

                return redirect(url_for(
                    "login",
                    url=prefill_url() or None,
                ))

            return function(*args, **kwargs)

        return wrapper

    @app.before_request
    def protect_requests():
        if request.endpoint in {
            "install_cookies",
            "remove_cookies",
            "restore_cookies",
        } and not app.config["ALLOW_COOKIE_MANAGEMENT"]:
            return jsonify(
                error="Browser cookie management is disabled."
            ), 403

        if request.endpoint == "install_cookies":
            request.max_content_length = 1024 * 1024

        if request.method in {
            "POST", "PUT", "PATCH", "DELETE"
        }:
            if not valid_csrf():
                if request.path.startswith("/api/"):
                    return jsonify(
                        error="Invalid CSRF token."
                    ), 403

                abort(403)

    @app.after_request
    def secure_response(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"

        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self'; "
            "img-src 'self'; "
            "object-src 'none'; "
            "base-uri 'none'; "
            "form-action 'self'; "
            "frame-ancestors 'none'"
        )

        return response

    def require_job(job_id):
        job = store.get(job_id)

        if job is None:
            abort(404)

        return job

    def public_job(job):
        result = dict(job)

        result["files"] = []

        for name in job["outputs"]:
            path = downloads / name

            available = (
                Path(name).name == name
                and not path.is_symlink()
                and path.is_file()
            )

            result["files"].append({
                "name": name,
                "available": available,
                "url": (
                    url_for(
                        "download_file",
                        job_id=job["id"],
                        name=name,
                    )
                    if available else None
                ),
            })

        result["log_available"] = (
            (store.log_dir / f'{job["id"]}.log').is_file()
        )

        return result

    @app.errorhandler(DownloadError)
    def download_error(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(JobError)
    def job_error(error):
        return jsonify(error=str(error)), 409

    @app.errorhandler(404)
    def not_found(error):
        return jsonify(error="Not found."), 404

    @app.route("/login", methods=["GET", "POST"])
    def login():
        pending_url = prefill_url()

        if not app.config["AUTH_REQUIRED"]:
            return redirect(url_for(
                "index",
                url=pending_url or None,
            ))

        error = None

        if request.method == "POST":
            password = request.form.get("password", "")

            if (
                len(password) <= 1024
                and check_password_hash(
                    credentials["password_hash"],
                    password,
                )
            ):
                session.clear()
                session["authenticated"] = True
                csrf_token()

                return redirect(url_for(
                    "index",
                    url=pending_url or None,
                ))

            error = "Incorrect password."

        elif session.get("authenticated"):
            return redirect(url_for(
                "index",
                url=pending_url or None,
            ))

        return render_template(
            "login.html",
            csrf_token=csrf_token(),
            error=error,
        ), (401 if error else 200)

    @app.post("/logout")
    @authenticated
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.errorhandler(CookieError)
    def cookie_error(error):
        return jsonify(error=str(error)), 400

    def cookie_summary():
        result = cookie_health.public_status(
            cookie_store,
            app.config["ALLOW_COOKIE_MANAGEMENT"],
        )

        result["schedule"] = {
            **cookie_schedule,
            "timezone": os.environ.get("TZ") or "Local time",
        }

        return result

    @app.errorhandler(NotificationError)
    def notification_error(error):
        return jsonify(error=str(error)), 400

    @app.get("/api/notifications")
    @authenticated
    def notification_settings():
        return jsonify(
            notifications.public_status(include_urls=True)
        )

    @app.put("/api/notifications")
    @authenticated
    def save_notifications():
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            raise NotificationError(
                "Expected notification settings."
            )

        return jsonify(
            notifications.save(data.get("urls"))
        )

    @app.post("/api/notifications/test")
    @authenticated
    def test_notification():
        if not notifications.request_test():
            return jsonify(
                error="A notification test is already pending."
            ), 409

        return jsonify(status="queued"), 202

    @app.get("/api/cookies")
    @authenticated
    def list_cookies():
        return jsonify(cookie_summary())

    @app.post("/api/cookies/<service>/test")
    @authenticated
    def request_cookie_test(service):
        status = cookie_store.status(service)

        if not status["installed"]:
            return jsonify(
                error="No cookie file installed."
            ), 409

        if not cookie_health.request_test(service):
            return jsonify(
                error="An authentication test is already pending."
            ), 409

        return jsonify(
            status="queued",
            service=service,
        ), 202

    @app.post("/api/cookies/<service>")
    @authenticated
    def install_cookies(service):
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify(
                error="Expected a cookie file."
            ), 400

        result = cookie_store.install(
            service,
            data.get("content"),
        )

        return jsonify(result)

    @app.delete("/api/cookies/<service>")
    @authenticated
    def remove_cookies(service):
        return jsonify(
            cookie_store.remove(service)
        )

    @app.post("/api/cookies/<service>/restore")
    @authenticated
    def restore_cookies(service):
        return jsonify(
            cookie_store.restore(service)
        )

    @app.get("/healthz")
    def health():
        with store.connection() as connection:
            connection.execute(
                "SELECT id FROM jobs LIMIT 1"
            ).fetchone()

        return jsonify(status="ok")

    @app.get("/")
    @authenticated
    def index():
        return render_template(
            "index.html",
            csrf_token=csrf_token(),
            auth_required=app.config["AUTH_REQUIRED"],
            media_url=prefill_url(),
        )

    @app.get("/api/jobs")
    @authenticated
    def list_jobs():
        result = store.list_for_web()

        return jsonify(
            jobs=[
                public_job(job)
                for job in result["jobs"]
            ],
            history_total=result["history_total"],
            cookie_health=cookie_summary(),
            notifications=notifications.public_status(),
        )

    @app.delete("/api/jobs/history")
    @authenticated
    def clear_history():
        return jsonify(store.remove_history())

    @app.delete("/api/jobs/<job_id>")
    @authenticated
    def remove_job(job_id):
        require_job(job_id)
        return jsonify(store.remove_history(job_id))

    @app.post("/api/jobs")
    @authenticated
    def submit_job():
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify(
                error="Expected a JSON object."
            ), 400

        url = data.get("url")
        filename = data.get("filename")

        if (
            not isinstance(url, str)
            or not url.strip()
            or len(url) > MAX_URL_LENGTH
        ):
            return jsonify(
                error="Invalid media URL."
            ), 400

        if filename is not None:
            if (
                not isinstance(filename, str)
                or len(filename) > MAX_FILENAME_LENGTH
            ):
                return jsonify(
                    error="Invalid filename."
                ), 400

            filename = filename.strip() or None

        job = store.submit(url, filename)

        return jsonify(public_job(job)), 201

    @app.get("/api/jobs/<job_id>")
    @authenticated
    def get_job(job_id):
        return jsonify(
            public_job(require_job(job_id))
        )

    @app.post("/api/jobs/<job_id>/cancel")
    @authenticated
    def cancel_job(job_id):
        require_job(job_id)

        return jsonify(
            public_job(store.request_cancel(job_id))
        )

    @app.post("/api/jobs/<job_id>/retry")
    @authenticated
    def retry_job(job_id):
        require_job(job_id)

        return jsonify(
            public_job(store.retry(job_id))
        ), 201

    @app.get("/api/jobs/<job_id>/log")
    @authenticated
    def get_log(job_id):
        require_job(job_id)

        path = store.log_path(job_id)

        if not path.is_file() or path.is_symlink():
            abort(404)

        return Response(
            path.read_text(
                encoding="utf-8",
                errors="replace",
            ),
            mimetype="text/plain",
        )

    @app.get("/api/jobs/<job_id>/files/<name>")
    @authenticated
    def download_file(job_id, name):
        job = require_job(job_id)

        if (
            job["status"] != "completed"
            or name not in job["outputs"]
            or Path(name).name != name
        ):
            abort(404)

        path = downloads / name

        if not path.is_file() or path.is_symlink():
            abort(404)

        return send_from_directory(
            downloads,
            name,
            as_attachment=True,
        )

    return app


def main():
    parser = argparse.ArgumentParser(
        description="Configure the Video Downloader WebUI."
    )

    parser.add_argument(
        "--set-password",
        action="store_true",
        help="Set or replace the administrator password.",
    )

    args = parser.parse_args()

    if not args.set_password:
        parser.print_help()
        return

    os.umask(0o077)

    password = getpass.getpass("Administrator password: ")
    confirmation = getpass.getpass("Confirm password: ")

    if password != confirmation:
        parser.exit(1, "Passwords do not match.\n")

    try:
        configure_password(
            CONFIG_DIR / "state",
            password,
        )
    except ValueError as error:
        parser.exit(1, f"Error: {error}\n")

    print("Administrator password configured.")
    print("Restart any running web server to apply changes.")


if __name__ == "__main__":
    main()
