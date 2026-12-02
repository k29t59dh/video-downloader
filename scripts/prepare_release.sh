#!/usr/bin/env bash

set -euo pipefail

IMAGE=ghcr.io/k29t59dh/video-downloader
CANDIDATE="$IMAGE:dev"
TAG="${1:?Release tag required}"
TARGET="$IMAGE:$TAG"

if [[ ! "$TAG" =~ ^[0-9]+(\.[0-9]+)+-yt[0-9]+(\.[0-9]+)+-gdl[0-9]+(\.[0-9]+)+-r[1-9][0-9]*$ ]]; then
    echo "Invalid release tag: $TAG" >&2
    exit 1
fi

TEMP=$(mktemp -d)
trap 'rm -rf "$TEMP"' EXIT

if docker pull "$TARGET" > "$TEMP/pull.log" 2>&1; then

    echo "Permanent release already exists: $TAG"

    docker run --rm "$TARGET" \
        cat /app/dependencies.json \
        > "$TEMP/existing.json"

    docker image inspect "$TARGET" \
        --format '{{index .Config.Labels "org.opencontainers.image.version"}}' \
        > "$TEMP/label"

    test "$(cat "$TEMP/label")" = "$TAG"

    python3 scripts/compare_dependencies.py \
        "$TEMP/existing.json" \
        inventory/dependencies.json

    echo "Existing release matches candidate."
    echo "Reusing existing published image."

elif grep -Eqi "manifest unknown|${TARGET}: not found$" "$TEMP/pull.log"; then

    echo "Preparing new permanent release: $TAG"

    printf 'FROM %s\nLABEL org.opencontainers.image.version="%s"\n' \
        "$CANDIDATE" "$TAG" |
        docker build \
            --pull=false \
            --tag "$TARGET" \
            -

else

    cat "$TEMP/pull.log" >&2
    exit 1

fi

docker run --rm "$TARGET" \
    cat /app/dependencies.json \
    > inventory/dependencies.json

echo "=== Final release image ==="
docker image inspect "$TARGET" \
    --format 'ID={{.Id}} User={{.Config.User}}'

test "$(docker image inspect "$TARGET" \
    --format '{{.Config.User}}')" = "99:100"
