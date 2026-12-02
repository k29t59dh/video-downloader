"""Check availability of version-specific upstream source references."""

import concurrent.futures
import json
import sys
import time
from urllib.parse import quote
from urllib.request import Request, urlopen


def fetch_json(url):
    for attempt in range(3):
        try:
            request = Request(
                url,
                headers={
                    "User-Agent": "Video-Downloader-source-audit/1.0"
                },
            )

            with urlopen(request, timeout=30) as response:
                return json.load(response)

        except Exception:
            if attempt == 2:
                raise

            time.sleep(3 * (attempt + 1))


def check_debian(package):
    name = package["name"]
    version = package["version"]

    url = (
        "https://snapshot.debian.org/mr/package/"
        f"{quote(name, safe='')}/"
        f"{quote(version, safe='')}/srcfiles"
    )

    try:
        data = fetch_json(url)

        if not data.get("result"):
            raise ValueError("No source files listed")

        return name, version, None

    except Exception as error:
        return name, version, str(error)


def main():
    with open(sys.argv[1]) as file:
        inventory = json.load(file)

    packages = inventory["debian_source_packages"]
    failures = []

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=3
    ) as executor:
        for name, version, error in executor.map(
            check_debian, packages
        ):
            if error:
                failures.append((name, version, error))
                print(f"FAILED: {name} {version}: {error}")

    print()
    print("Debian source packages:", len(packages))
    print("Available:", len(packages) - len(failures))
    print("Unverified:", len(failures))

    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
