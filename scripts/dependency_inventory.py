"""Generate an inventory of software distributed in the Docker image."""

import json
import os
import platform
import subprocess
from importlib.metadata import distributions
from pathlib import Path
from urllib.parse import quote


def command(*args):
    return subprocess.check_output(
        args,
        text=True,
    ).strip()


def debian_packages():
    output = command(
        "dpkg-query",
        "-W",
        "-f=${binary:Package}\t${Version}\t"
        "${source:Package}\t${source:Version}\n",
    )

    sources = {}

    for line in output.splitlines():
        binary, version, source, source_version = line.split("\t")

        key = (source, source_version)

        if key not in sources:
            sources[key] = {
                "name": source,
                "version": source_version,
                "source_url": (
                    "https://snapshot.debian.org/package/"
                    f"{quote(source, safe='')}/"
                    f"{quote(source_version, safe='')}/"
                ),
                "binaries": [],
            }

        sources[key]["binaries"].append({
            "name": binary,
            "version": version,
        })

    return [
        sources[key]
        for key in sorted(sources)
    ]


def python_packages():
    packages = []

    for dist in sorted(
        distributions(),
        key=lambda d: d.metadata["Name"].lower(),
    ):
        meta = dist.metadata
        name = meta["Name"]

        notices = []
        native_files = []

        for file in dist.files or []:
            filename = str(file)
            basename = Path(filename).name.lower()

            if any(
                word in basename
                for word in ("license", "copying", "notice")
            ):
                notices.append(filename)

            if (
                filename.endswith(
                    (".so", ".a", ".dll", ".dylib")
                )
                or ".so." in filename
            ):
                native_files.append(filename)

        packages.append({
            "name": name,
            "version": dist.version,
            "license": (
                meta.get("License-Expression")
                or meta.get("License")
            ),
            "license_classifiers": [
                value
                for value in meta.get_all("Classifier", [])
                if value.startswith("License ::")
            ],
            "distribution_url": (
                f"https://pypi.org/project/"
                f"{quote(name, safe='')}/{dist.version}/"
            ),
            "license_files": sorted(notices),
            "native_files": sorted(native_files),
        })

    return packages


def main():
    revision = os.environ.get("BUILD_REVISION", "unknown")
    python_version = platform.python_version()

    inventory = {
        "schema_version": 1,
        "application": {
            "name": "Video Downloader",
            "license": "AGPL-3.0-only",
            "revision": revision,
            "source_url": (
                "https://github.com/k29t59dh/"
                f"video-downloader/tree/{revision}"
            ),
        },
        "architecture": platform.machine(),
        "python": {
            "version": python_version,
            "source_url": (
                "https://www.python.org/ftp/python/"
                f"{python_version}/"
            ),
        },
        "debian_source_packages": debian_packages(),
        "python_packages": python_packages(),
        "native_components": {
            "ffmpeg": command("ffmpeg", "-version"),
            "curl_cffi": command(
                "python",
                "-c",
                "import curl_cffi; "
                "print(curl_cffi.Curl().version().decode())",
            ),
        },
        "notes": [
            "Package license metadata is informational.",
            "Native extensions may bundle additional software.",
            "Source references do not themselves establish "
            "redistribution compliance.",
            "Third-party components retain their own licenses.",
        ],
    }

    print(json.dumps(inventory, indent=2))


if __name__ == "__main__":
    main()
