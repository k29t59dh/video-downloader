"""Determine whether a candidate warrants a new stable release."""

import argparse
import copy
import json
import re
from pathlib import Path

from compare_dependencies import components


def plan(candidate, version, previous=None):
    packages = {
        p["name"].lower().replace("_", "-"): p["version"]
        for p in candidate["python_packages"]
    }

    yt = packages["yt-dlp"]
    gdl = packages["gallery-dl"]

    for value in (version, yt, gdl):
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", value):
            raise ValueError(f"Unexpected version format: {value}")

    revision = 1

    if previous is not None:
        same_version = previous["version"] == version

        if same_version:
            revision = previous["revision"] + 1

            if components(previous["inventory"]) == components(candidate):
                return {
                    "publish": False,
                    "reason": "Software unchanged",
                    "tag": previous["tag"],
                }

    tag = f"{version}-yt{yt}-gdl{gdl}-r{revision}"

    return {
        "publish": True,
        "version": version,
        "revision": revision,
        "tag": tag,
        "yt_dlp": yt,
        "gallery_dl": gdl,
        "inventory": copy.deepcopy(candidate),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--version-file", type=Path,
                        default=Path("VERSION"))
    args = parser.parse_args()

    candidate = json.loads(args.candidate.read_text())
    version = args.version_file.read_text().strip()

    previous = None

    if args.previous is not None:
        previous = json.loads(args.previous.read_text())

    result = plan(candidate, version, previous)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
