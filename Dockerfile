FROM python:3.13-slim-trixie

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/config \
    TZ=UTC

RUN echo "deb http://deb.debian.org/debian trixie-backports main" \
        > /etc/apt/sources.list.d/backports.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        ca-certificates \
        tzdata \
    && apt-get install -y --no-install-recommends \
        -t trixie-backports qjs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .

RUN python -m pip install -r requirements.txt \
    && python -m pip check

RUN mkdir -p /config /downloads \
    && chown 99:100 /config /downloads

COPY --chown=99:100 app/ /app/app/
COPY LICENSE /app/LICENSE
COPY THIRD_PARTY.md /app/THIRD_PARTY.md
COPY licenses/ /app/licenses/
COPY scripts/bundled_licenses.py scripts/bundled_licenses.LICENSE scripts/collect_licenses.py /app/scripts/

RUN set -eu; \
    v="$(python -c "from importlib.metadata import version; print(version('curl_cffi'))")"; \
    if [ ! -s "/app/licenses/curl_cffi-$v/bundled/SOURCES" ]; then \
        echo "Generating bundled license notices for curl_cffi $v"; \
        python /app/scripts/bundled_licenses.py "$v"; \
    else \
        echo "Using existing bundled license notices for curl_cffi $v"; \
    fi; \
    test -s "/app/licenses/curl_cffi-$v/bundled/SOURCES"

RUN python /app/scripts/collect_licenses.py
COPY scripts/dependency_inventory.py /app/dependency_inventory.py

USER 99:100

EXPOSE 8895

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8895/healthz', timeout=3).close()"]

CMD ["python", "-m", "app.server"]

ARG BUILD_REVISION=unknown
ENV BUILD_REVISION=${BUILD_REVISION}

LABEL org.opencontainers.image.revision="${BUILD_REVISION}" \
      org.opencontainers.image.title="Video Downloader" \
      org.opencontainers.image.description="Self-hosted video downloader" \
      org.opencontainers.image.source="https://github.com/k29t59dh/video-downloader" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

USER root
RUN python /app/dependency_inventory.py > /app/dependencies.json
USER 99:100
