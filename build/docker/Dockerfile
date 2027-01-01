# syntax=docker/dockerfile:1
#
# Multi-stage build. The final image is a plain debian:trixie-slim with a
# pruned Python runtime + venv copied in as a single layer: no pip, no
# curl, no build tools, and the server runs as an unprivileged user
# (see server/src/vacuula_server/entrypoint.py).
#
# Base images are pinned by digest for reproducible builds; Dependabot
# (docker ecosystem, daily) proposes digest updates.

# ---------------------------------------------------------------- frontend
FROM --platform=$BUILDPLATFORM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS frontend

WORKDIR /app

RUN corepack enable && pnpm config set store-dir /pnpm-store

COPY app/package.json app/pnpm-lock.yaml ./
RUN pnpm approve-builds @parcel/watcher
RUN --mount=type=cache,target=/pnpm-store \
    pnpm install --frozen-lockfile

COPY app/ ./

RUN pnpm vite build


# ------------------------------------------------------------ python build
FROM python:3.14-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS python-build

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /uvx /bin/

WORKDIR /server

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY server/pyproject.toml server/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --no-install-project

COPY server/src ./src

RUN version="$(sed -nE 's/^version = "(.*)"/\1/p' pyproject.toml | head -1)" \
    && printf 'APP_VERSION = "%s"\n' "${version:-0.0.0-dev}" > src/vacuula_server/_build_version.py

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# Assemble the complete runtime rootfs here so the final stage needs a
# single COPY. Prune everything the server does not need at runtime:
# pip/ensurepip (no package installer in the shipped image), idle/turtle/
# pydoc data, test suites, C headers and static libs; strip native code.
COPY server/ssl/vacuula.cnf /rootfs/server/ssl/vacuula.cnf
COPY server/alembic.ini /rootfs/server/alembic.ini
COPY server/migrations /rootfs/server/migrations
COPY --from=frontend /app/dist /rootfs/server/web

# Base is digest-pinned; apt versions float so rebuilds pick up security updates.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends binutils \
    && mkdir -p /rootfs/server/data /rootfs/usr \
    && cp -a /server/.venv /rootfs/server/.venv \
    && cp -a /usr/local /rootfs/usr/local \
    && rm -rf \
        /rootfs/server/.venv/bin/activate* \
        /rootfs/server/.venv/bin/deactivate.bat \
        /rootfs/usr/local/include \
        /rootfs/usr/local/share/man \
        /rootfs/usr/local/lib/libpython*.a \
        /rootfs/usr/local/lib/python3.14/config-* \
        /rootfs/usr/local/lib/python3.14/ensurepip \
        /rootfs/usr/local/lib/python3.14/idlelib \
        /rootfs/usr/local/lib/python3.14/turtledemo \
        /rootfs/usr/local/lib/python3.14/pydoc_data \
        /rootfs/usr/local/lib/python3.14/test \
        /rootfs/usr/local/lib/python3.14/site-packages/pip \
        /rootfs/usr/local/lib/python3.14/site-packages/pip-*.dist-info \
        /rootfs/usr/local/lib/python3.14/site-packages/setuptools \
        /rootfs/usr/local/lib/python3.14/site-packages/setuptools-*.dist-info \
        /rootfs/usr/local/bin/pip* \
        /rootfs/usr/local/bin/idle* \
    && find /rootfs -type d \( -name tests -o -name idle_test \) \
        -path '*/site-packages/*' -prune -exec rm -rf {} + \
    && find /rootfs -type f \( -name '*.so' -o -name '*.so.*' \) \
        -exec strip --strip-unneeded {} + \
    && strip --strip-unneeded /rootfs/usr/local/bin/python3.14 \
    && chown -R 10001:10001 /rootfs/server/data


# ------------------------------------------------------------- final image
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979

# Only the shared libraries the copied Python runtime and wheels link
# against, plus the openssl binary (used at runtime to generate the
# robot-facing TLS certificate) and CA certificates. No curl: the
# healthcheck below uses Python. libcap2-bin is only needed to set the
# bind capability and is purged again after the COPY.
# Base is digest-pinned; apt versions float so rebuilds pick up security updates.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libbz2-1.0 \
        libcap2-bin \
        libexpat1 \
        libffi8 \
        liblzma5 \
        libncursesw6 \
        libreadline8t64 \
        libsqlite3-0 \
        libssl3t64 \
        libstdc++6 \
        libtinfo6 \
        libuuid1 \
        netbase \
        openssl \
        tzdata \
        zlib1g \
    && groupadd --gid 10001 vacuula \
    && useradd --uid 10001 --gid vacuula --no-create-home \
        --home-dir /server --shell /usr/sbin/nologin vacuula \
    && rm -rf /var/lib/apt/lists/*

# Python runtime + venv + app + frontend, one layer.
COPY --from=python-build /rootfs/ /

# Allow the unprivileged server user to bind the privileged Gen3 port
# (335) without running as root. Note: this needs NET_BIND_SERVICE in
# the container's capability bounding set, so do not cap_drop it away.
RUN setcap cap_net_bind_service=+ep /usr/local/bin/python3.14 \
    && apt-get purge -y libcap2-bin \
    && apt-get autoremove -y --purge \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/*

ENV PATH="/server/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/server

WORKDIR /server

# Default ports (GEN3_PORT / GEN4_PORT / VACUULA_PORT); informational
# only, the official compose file uses host networking.
EXPOSE 335 3443 8050

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["/server/.venv/bin/python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/server' % os.environ.get('VACUULA_PORT', '8050'), timeout=4)"]

# The entrypoint starts as root only to fix data-volume ownership, then
# drops to uid/gid 10001 (PUID/PGID) before migrating and serving.
# To run fully unprivileged, chown the data volume once and set
# user: "10001:10001" in compose.
CMD ["/server/.venv/bin/python", "-m", "vacuula_server.entrypoint"]
