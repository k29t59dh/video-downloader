"""Reconstruct release state from a published container image."""

import json
import re
import sys


def previous_release(inventory, labels):
    tag = labels["org.opencontainers.image.version"]

    match = re.fullmatch(
        r"(?P<version>\d+(?:\.\d+)+)"
        r"-yt(?P<yt>\d+(?:\.\d+)+)"
        r"-gdl(?P<gdl>\d+(?:\.\d+)+)"
        r"-r(?P<revision>[1-9]\d*)",
        tag,
    )

    if not match:
        raise ValueError(f"Invalid release label: {tag}")

    return {
        "version": match["version"],
        "revision": int(match["revision"]),
        "tag": tag,
        "yt_dlp": match["yt"],
        "gallery_dl": match["gdl"],
        "inventory": inventory,
    }


def main():
    with open(sys.argv[1]) as file:
        inventory = json.load(file)

    with open(sys.argv[2]) as file:
        labels = json.load(file)

    print(json.dumps(previous_release(inventory, labels), indent=2))


if __name__ == "__main__":
    main()
