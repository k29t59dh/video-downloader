# Video Downloader

A lightweight, self-hosted web application for downloading video and audio
using yt-dlp and gallery-dl.

Designed for Docker, Unraid and other home servers, Video Downloader
provides a simple interface for downloading individual media items without
requiring command-line interaction.

![Video Downloader interface](docs/screenshots/main.png)

## Features

- Responsive WebUI with light and dark appearance.
- Automatic selection between yt-dlp and gallery-dl.
- YouTube, Twitter/X, Mixcloud and other supported media sites.
- Optional custom output filenames.
- Persistent download queue and history.
- Download progress, transfer speed and estimated completion time.
- Job cancellation, retry and diagnostic logs.
- Direct download links for completed files.
- Optional authentication cookies for YouTube and Twitter/X.
- Manual and automatic daily cookie authentication testing.
- Apprise notifications for cookie failures and recovery.
- Browser-based notification configuration.
- Optional WebUI password authentication.
- Non-root container operation.
- No external database, separate worker container or notification server required.

## Media handling

Video Downloader prioritizes broadly compatible media formats without
unnecessarily re-encoding downloaded content.

For yt-dlp downloads:

- MP4 video using H.265 or H.264 is preferred.
- AV1 video is excluded.
- AAC audio is preferred where available.
- Available English subtitles are included where supported.
- AAC and ALAC audio can be remuxed into M4A without re-encoding.
- Other supported audio formats retain their native encoding.

Twitter/X video posts are handled by gallery-dl.

The application is designed for individual media items rather than entire
playlists or accounts. Availability depends on the underlying download
engines and the remote service.

## Installation

### Docker

Create persistent directories for configuration and downloaded media:

~~~sh
sudo mkdir -p /srv/video-downloader/config
sudo mkdir -p /srv/video-downloader/downloads

sudo chown 99:100 /srv/video-downloader/config
sudo chown 99:100 /srv/video-downloader/downloads

sudo chmod 700 /srv/video-downloader/config
~~~

Start the container:

~~~sh
docker run -d \
    --name video-downloader \
    --init \
    --restart=unless-stopped \
    --stop-timeout=30 \
    --cap-drop=ALL \
    --security-opt=no-new-privileges:true \
    -e TZ=UTC \
    -p 8895:8895 \
    -v /srv/video-downloader/config:/config \
    -v /srv/video-downloader/downloads:/downloads \
    ghcr.io/k29t59dh/video-downloader:latest
~~~

Open `http://SERVER-IP:8895/` in your browser.

The `dev` image is the development build. Stable release tags will be
documented when available.

### Persistent storage

| Container path | Purpose |
| --- | --- |
| `/config` | Configuration, cookies, database, notification settings and diagnostic logs |
| `/downloads` | Completed media files and temporary download staging |

The container runs as UID 99 and GID 100. Both mounted directories
must be writable by that user.

Temporary downloads are staged beneath the download directory by default,
allowing completed files to be published without overwriting existing files.

Keep configuration and media directories separate. The configuration
directory may contain sensitive authentication credentials.

### Unraid

An Unraid Docker installation template is provided in the `templates`
directory.

The template uses bridge networking and does not require privileged mode,
additional Linux capabilities or host networking.

Choose an appropriate persistent appdata directory and a writable share
for downloaded media.

## Configuration

All environment variables are optional.

| Variable | Default | Description |
| --- | --- | --- |
| `TZ` | `UTC` | Container timezone, including automatic cookie testing |
| `AUTH_REQUIRED` | `false` | Require a WebUI administrator password |
| `SECURE_COOKIE` | `0` | Set to `1` when accessing the WebUI exclusively through trusted HTTPS |
| `TRUSTED_HOSTS` | Unrestricted | Comma-separated allowed HTTP Host names or addresses |
| `ALLOW_COOKIE_MANAGEMENT` | `false` | Allow authentication cookie modification through the WebUI |
| `COOKIE_TEST_ENABLED` | `false` | Enable automatic daily authentication testing |
| `COOKIE_TEST_TIME` | `09:00` | Daily testing time in 24-hour local time |
| `JOB_TIMEOUT` | `21600` | Maximum download job duration in seconds |
| `STAGING_DIR` | `/downloads/.tmp/video-downloader` | Temporary download staging directory |

If overriding `STAGING_DIR`, keep it on the same filesystem as the
download destination.

## Authentication cookies

Some media requires authentication or age verification.

Video Downloader accepts Netscape-format cookie files at:

- `/config/cookies/youtube.txt`
- `/config/cookies/twitter.txt`

Export cookies from your own authenticated browser session using a
trusted cookie-export mechanism.

When installing cookies manually, ensure that the files are readable by
container UID 99 and GID 100. Private file permissions such as `0600`
are recommended.

The application uses temporary copies of installed cookie files when
downloading or testing authentication.

### Browser cookie management

Browser-based cookie uploads, replacement, removal and restoration
are disabled by default.

To enable these operations:

~~~text
ALLOW_COOKIE_MANAGEMENT=true
~~~

**Enable this setting only when accessing the WebUI through trusted HTTPS.**

Authentication cookies uploaded over HTTP are transmitted unencrypted
and could be intercepted, potentially allowing unauthorized access
to your accounts.

Manual cookie installation and authentication testing remain available
when browser cookie management is disabled.

### Authentication monitoring

Open **Settings > Cookies** to inspect installed cookies and run manual
authentication tests.

Automatic daily testing can be enabled with:

~~~text
COOKIE_TEST_ENABLED=true
COOKIE_TEST_TIME=09:00
~~~

The scheduled time uses the container's configured timezone.

Authentication testing does not download media. Tests use
authentication-dependent resources and compare authenticated access
with anonymous access.

Persistent failures requiring intervention suspend automatic testing
independently for each service:

- Authentication rejection.
- Malformed cookie files.
- Unreadable cookie files.

Transient failures, including connection problems, timeouts and rate
limiting, do not initiate suspension.

After suspension, a successful manual test or container restart allows
automatic testing to resume. A restart also permits a fresh failure
notification.

The Settings button displays a warning or error indicator when cookie
health requires attention.

Authentication tests are best-effort checks. Changes to remote services,
access restrictions or test resources may produce inconclusive results.
A successful test does not guarantee access to every media item.

## Notifications

Open **Settings > Notifications** to configure one or more Apprise
notification destinations.

Apprise supports numerous notification services, including SMTP email,
Pushover, Telegram and Discord.

See the [Apprise notification service documentation](https://github.com/caronc/apprise/wiki)
for supported URL formats.

For example, an unauthenticated local SMTP relay might use:

~~~text
mailto://smtp.example.org:25?smtp=smtp.example.org&from=downloader@example.org&to=alerts@example.org
~~~

Save the configuration and select **Test notification** to verify delivery.

Notifications are sent for persistent cookie failures and authentication
recovery. Duplicate failure notifications are suppressed until successful
verification or container restart.

Notification delivery errors are displayed in Settings.

Notification URLs are stored in the private application database and
remain visible and editable through Settings. They may contain passwords
or access tokens. Protect access to the WebUI and configuration directory
accordingly.

## Optional WebUI authentication

Create an administrator password:

~~~sh
docker exec -it video-downloader \
    python -m app.web --set-password
~~~

Recreate the container with:

~~~text
AUTH_REQUIRED=true
~~~

The password must contain at least 12 characters.

The same command can be used to replace the administrator password.
Restart the application afterward.

Password authentication controls access to the entire application,
including notification settings, download history and downloaded files.

## Security considerations

Video Downloader is intended for trusted local networks or access
through a trusted VPN.

**Do not expose the default, unauthenticated WebUI directly to the Internet.**

- Use trusted HTTPS when transmitting sensitive credentials.
- Consider optional password authentication for shared networks.
- Restrict accepted Host headers using `TRUSTED_HOSTS`.
- Protect the persistent configuration directory and its backups.
- Keep the container and download engines updated.
- Do not run the container in privileged mode.

The application rejects unsupported URL schemes, embedded URL credentials
and initial media URLs resolving to private or otherwise non-public addresses.

This validation is not a comprehensive network isolation mechanism.
Redirects, secondary requests made by download engines, DNS changes and
other network behavior are not fully constrained by the application's
initial URL validation.

Explicitly configured notification destinations may access local network
services, such as SMTP relays.

For stronger isolation, enforce appropriate network restrictions outside
the application.

## Browser integration

The WebUI supports prefilling its media URL field:

~~~text
http://SERVER-IP:8895/?url=ENCODED_MEDIA_URL
~~~

The URL must be percent-encoded.

This allows browser extensions, bookmarks and shortcuts to open
Video Downloader with the current page ready for submission.

Opening a prefilled URL does not automatically start a download.

## Download history

Completed downloads remain in the mounted download directory.

Removing individual history entries or clearing history does not delete
downloaded media files.

Active downloads are not removed by clearing history.

## Updating

Pull the desired image tag and recreate the container using the same
persistent volume mappings and configuration.

Back up the configuration directory before upgrading, preferably with
the container stopped.

Download history, authentication cookies and notification settings
are stored outside the container image.

## Development

The application uses Python, Flask, Gunicorn, SQLite, yt-dlp,
gallery-dl, FFmpeg and Apprise.

Create a Python virtual environment and install the dependencies:

~~~sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
~~~

Run the offline regression suite:

~~~sh
.venv/bin/python -m unittest discover -s tests -v
~~~

Build the Docker image locally:

~~~sh
docker build -t video-downloader:local .
~~~

## License

Video Downloader's original application code is licensed under the
GNU Affero General Public License, version 3.

See [LICENSE](LICENSE).

Source code:
https://github.com/k29t59dh/video-downloader

Bundled third-party software is distributed under its respective licenses.
The application license does not replace the licenses of these components.

See [Third-party software](THIRD_PARTY.md) for dependency information,
license notices and upstream source references.

Build-specific dependency inventories are available in the
[dependency-inventory branch](https://github.com/k29t59dh/video-downloader/tree/dependency-inventory).

Each new container image also includes its dependency inventory at
`/app/dependencies.json`.

## Responsible use

Download only media that you are authorized to access and retain.
Respect applicable laws, copyright restrictions and service terms.

Video Downloader is an independent project and is not affiliated with
YouTube, Twitter/X or other supported media services.

### Host directory permissions

The container runs entirely as UID 99 and GID 100 by default.
It does not require root initialization or elevated capabilities.

Unraid's Docker Manager automatically assigns this ownership
to newly created mapped directories.

For manual Docker or Docker Compose installations, create the
host directories before starting the container and ensure
they are writable by UID 99 and GID 100.

For example:

    sudo mkdir -p /path/to/config /path/to/downloads
    sudo chown 99:100 /path/to/config /path/to/downloads
    sudo chmod 700 /path/to/config
    sudo chmod 755 /path/to/downloads

Use a dedicated configuration directory. The application
restricts its permissions to 700 at startup.

### Multiple instances on the same hostname

HTTP session cookies are shared across ports on the same hostname.

If running multiple Video Downloader instances on one hostname,
assign each instance a distinct SESSION_COOKIE_NAME environment
variable to prevent session and CSRF token collisions.

The default is video_downloader_session.

## Settings interface

Optional authentication cookies allow access to restricted media.
Authentication can be monitored automatically, with failure and
recovery notifications delivered through Apprise.

<p align="center">
  <img src="docs/screenshots/cookies.png" width="48%" alt="Cookie settings">
  <img src="docs/screenshots/notifications.png" width="48%" alt="Notification settings">
</p>
