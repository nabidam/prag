# syntax=docker/dockerfile:1.7
#
# Single-service image (ARCHITECTURE.md §9): FastAPI backend serves both the
# REST/WS API and the built frontend static assets. No nginx sidecar.
# amd64 only — no multi-arch builds (TASKS.md T28 "Not doing").

# ---- frontend build --------------------------------------------------------
FROM node:20-alpine AS frontend
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- xray-core binary -------------------------------------------------------
# Pinned release, fetched at build time rather than vendored in git (keeps
# a 30MB+ binary out of repo history; FILE_STRUCTURE.md's assets/ describes
# what ends up baked into the image, not what's checked into source).
FROM debian:bookworm-slim AS xray
ARG XRAY_VERSION=v26.3.27
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl unzip \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL -o /tmp/xray.zip \
      "https://github.com/XTLS/Xray-core/releases/download/${XRAY_VERSION}/Xray-linux-64.zip" \
 && unzip -q /tmp/xray.zip -d /tmp/xray \
 && install -m 0755 /tmp/xray/xray /xray-core

# ---- GeoLite2-Country.mmdb --------------------------------------------------
# MaxMind's EULA forbids redistributing the raw db, so it's fetched at build
# time from a free MaxMind account's license key (same pattern as
# TELEGRAM_API_ID/HASH in .env.example — a credential only the operator can
# supply) rather than committed to git. Without a key, an empty placeholder
# ships instead: geo/lookup.py already treats an unopenable mmdb as a
# geo-miss (neutral flag, ARCHITECTURE.md §7 EC-10) rather than raising, so
# the app still runs — only real country flags are deferred until a key is
# supplied and the image rebuilt.
FROM debian:bookworm-slim AS geolite
ARG MAXMIND_LICENSE_KEY=
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl tar \
 && rm -rf /var/lib/apt/lists/* \
 && if [ -n "$MAXMIND_LICENSE_KEY" ]; then \
      curl -fsSL -o /tmp/geolite.tar.gz \
        "https://download.maxmind.com/app/geoip_download?edition_id=GeoLite2-Country&license_key=${MAXMIND_LICENSE_KEY}&suffix=tar.gz" \
      && mkdir /tmp/geolite \
      && tar -xzf /tmp/geolite.tar.gz -C /tmp/geolite --strip-components=1 \
      && cp /tmp/geolite/GeoLite2-Country.mmdb /GeoLite2-Country.mmdb; \
    else \
      echo "MAXMIND_LICENSE_KEY not set at build time -- shipping without the real GeoLite2 db (geo lookups degrade to neutral flag, ARCHITECTURE.md section 7 EC-10)"; \
      : > /GeoLite2-Country.mmdb; \
    fi

# ---- backend runtime ---------------------------------------------------------
FROM python:3.12-slim AS runtime
WORKDIR /app
ENV PYTHONPATH=/app/backend \
    PYTHONUNBUFFERED=1 \
    PORT=8000

COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/app backend/app
RUN pip install --no-cache-dir ./backend

COPY --from=frontend /fe/dist frontend/dist
COPY --from=xray /xray-core assets/xray-core
COPY --from=geolite /GeoLite2-Country.mmdb assets/GeoLite2-Country.mmdb

EXPOSE 8000
CMD ["python", "-m", "app.main"]
