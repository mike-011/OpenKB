# OpenKB CE with the web interface inside (#1005): docs/container.md.
#   docker build -t openkb-ce .
# Needs a clone, not a source archive: the version comes from git.

# --- 1. The web interface. It is not in git, so it is built here. ---
FROM node:22.24.0-trixie-slim@sha256:45721e27b64d8e502e2f73c1662ecc4ec1e21da6c750402cbff7b508b4e42298 AS web
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- 2. The Python environment, with the exact versions of uv.lock. ---
FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS build
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && pip install --no-cache-dir uv==0.10.2
ENV UV_PROJECT_ENVIRONMENT=/opt/openkb UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
WORKDIR /src
# The dependencies first: this step is kept until uv.lock changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-cache --no-install-project --extra web --extra s3 --extra gdrive --extra onedrive
COPY . .
COPY --from=web /src/openkb/web openkb/web
RUN python scripts/stamp_build.py \
    && uv sync --locked --no-cache --no-editable --extra web --extra s3 --extra gdrive --extra onedrive

# --- 3. What runs: no compiler, no git, no Node.js, not root. ---
FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
LABEL org.opencontainers.image.title="OpenKB CE" \
      org.opencontainers.image.source="https://github.com/mike-011/OpenKB" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=build /opt/openkb /opt/openkb
# Everything that has to survive is under /data: knowledge bases, settings, keys.
RUN useradd --uid 1000 --home-dir /data --no-create-home openkb \
    && install -d -m 700 -o openkb -g openkb /data
ENV PATH=/opt/openkb/bin:$PATH HOME=/data OPENKB_KB_ROOT=/data/kbs PYTHONUNBUFFERED=1
USER openkb
WORKDIR /data
EXPOSE 7566
# An answer below 500 is enough: with OPENKB_ALLOWED_HOSTS set, 127.0.0.1 gets a 400.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
    CMD ["python", "-c", "import http.client as h, sys; c = h.HTTPConnection('127.0.0.1', 7566, timeout=4); c.request('GET', '/'); sys.exit(c.getresponse().status >= 500)"]
# Without OPENKB_API_TOKEN the server refuses this address and says so.
CMD ["openkb-web", "--host", "0.0.0.0"]
