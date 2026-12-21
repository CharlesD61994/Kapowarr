ARG DISTRO=bookworm
ARG PYTHON=3.13

FROM rust:slim-${DISTRO} AS rust

# --- Build Stage ---
FROM python:${PYTHON}-slim-${DISTRO} AS builder
WORKDIR /wheels

# Install Build Dependencies
RUN --mount=target=/var/lib/apt/lists,type=cache,sharing=private \
    --mount=target=/var/cache/apt,type=cache,sharing=private \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential libssl-dev libffi-dev pkg-config

# Use the Rust toolchain only while building source distributions.
COPY requirements.txt .
RUN --mount=from=rust,source=/usr/local,target=/opt/rust \
    --mount=type=secret,id=build_ca,target=/etc/ssl/certs/ca-certificates.crt \
    RUSTUP_HOME=/opt/rust/rustup PATH="/opt/rust/cargo/bin:$PATH" \
    pip3 wheel --wheel-dir=/wheels -r requirements.txt

# --- Runtime Stage ---
FROM python:${PYTHON}-slim-${DISTRO} AS runtime
WORKDIR /app

# Install Runtime Dependencies
RUN --mount=target=/var/lib/apt/lists,type=cache,sharing=private \
    --mount=target=/var/cache/apt,type=cache,sharing=private \
    apt-get update && \
    apt-get full-upgrade -y && \
    apt-get install -y --no-install-recommends libarchive13 tzdata && \
    apt-get autoremove -y
COPY --from=tianon/gosu /gosu /usr/local/bin/

# Install Compiled Wheels
RUN --mount=from=builder,source=/wheels,target=/wheels \
    --mount=type=cache,target=/root/.cache/pip,sharing=private \
    pip3 install --no-index --find-links=/wheels -r /wheels/requirements.txt

RUN groupadd -g 1000 kapowarr && \
    useradd -u 1000 -g kapowarr -d /nonexistent -M -s /bin/bash kapowarr && \
    mkdir -p /app/db /app/logs /app/temp_downloads

COPY --chmod=755 . .

ARG KAPOWARR_COMMIT=local
ENV KAPOWARR_COMMIT=${KAPOWARR_COMMIT}
LABEL org.opencontainers.image.revision="${KAPOWARR_COMMIT}"

ENV PUID=0 \
    PGID=0 \
    TZ=UTC

EXPOSE 5656

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["python3", "/app/Kapowarr.py", "--LogFolder", "/app/logs"]

