"""Compare software inventories independently of build metadata.

Exit codes:
    0: identical
    1: software changed
    2: comparison failed
"""

import json
import sys


def components(inventory):
    result = {
        "Application": inventory["application"]["revision"],
        "Architecture": inventory["architecture"],
        "Python": inventory["python"]["version"],
    }

    for package in inventory["debian_source_packages"]:
        for binary in package["binaries"]:
            result[f"Debian: {binary['name']}"] = (
                binary["version"],
                package["version"],
            )

    for package in inventory["python_packages"]:
        name = package["name"].lower().replace("_", "-")
        result[f"PyPI: {name}"] = package["version"]

    for name, value in inventory["native_components"].items():
        result[f"Native: {name}"] = value

    return result


def main():
    try:
        if len(sys.argv) != 3:
            raise ValueError(
                "Usage: compare_dependencies.py OLD.json NEW.json"
            )

        with open(sys.argv[1]) as file:
            old = components(json.load(file))

        with open(sys.argv[2]) as file:
            new = components(json.load(file))

        changes = 0

        for name in sorted(old.keys() | new.keys()):
            if old.get(name) == new.get(name):
                continue

            changes += 1

            if name not in old:
                print(f"ADDED: {name}: {new[name]}")
            elif name not in new:
                print(f"REMOVED: {name}: {old[name]}")
            elif name.startswith("Native:"):
                print(f"CHANGED: {name}")
            else:
                print(f"UPDATED: {name}: {old[name]} -> {new[name]}")

        print()
        print(f"Changed components: {changes}")

        return int(changes > 0)

    except Exception as error:
        print(f"Comparison failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
