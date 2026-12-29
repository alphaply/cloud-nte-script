# syntax=docker/dockerfile:1
FROM node:24.23.0-bookworm-slim AS playwright-node
FROM node:22.14.0-bookworm-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.8.14 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_HTTP_TIMEOUT=180 UV_HTTP_RETRIES=5 \
    CLOUD_NTE_DATA_DIR=/data CLOUD_NTE_RUNTIME_DIR=/app/.runtime \
    CLOUD_NTE_FRONTEND_DIR=/app/frontend/dist CLOUD_NTE_HOST=0.0.0.0 \
    CLOUD_NTE_RUNTIME=docker
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 ca-certificates
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --extra vision --no-dev --no-install-project && \
    if [ "$(dpkg --print-architecture)" = arm64 ]; then \
        apt-get install -y --no-install-recommends chromium fonts-liberation fonts-noto-color-emoji; \
    else \
        .venv/bin/playwright install-deps chromium && \
        apt-get install -y --no-install-recommends libva2 libva-drm2 intel-media-va-driver mesa-va-drivers; \
    fi && \
    apt-get update && apt-get install -y --no-install-recommends fonts-wqy-zenhei && \
    rm -rf /var/lib/apt/lists/*
COPY runtime-manifest.json ./
COPY scripts/prepare_runtime.py ./scripts/prepare_runtime.py
RUN .venv/bin/python scripts/prepare_runtime.py && \
    groupadd -g 10001 cloudnte && useradd -u 10001 -g cloudnte -m cloudnte && \
    mkdir /data && chown cloudnte:cloudnte /data
COPY scripts/inspect_game_ui.py scripts/record_game_video.py ./scripts/
# The editable install reads this tree as cloudnte, even with a private build context.
COPY --chmod=u=rwX,go=rX src ./src
COPY README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --extra vision --no-dev
# Validate the installed models before a deployment mounts its persistent data volume.
RUN .venv/bin/python -c "from cloud_nte.game.modules.overworld_v2.vision import yolo_vehicle_model_available; from cloud_nte.game.modules.stamina.weekly_reward import detector; assert yolo_vehicle_model_available(), 'missing or invalid bundled police vehicle model'; detector()"
RUN .venv/bin/python -c "from cloud_nte.game.modules.auction.templates import descriptors; assert {'出价', '确认出价', 'regular', 'italic'} <= descriptors().keys(), 'missing auction descriptors'"
COPY --from=web /web/dist ./frontend/dist
# The Python Playwright driver runs in its own Node process. Pin the runtime
# independently of its protocol package and the project's full Chrome binary.
COPY --from=playwright-node /usr/local/bin/node /opt/playwright/bin/node
COPY --chmod=755 packaging/docker/playwright-node.sh /opt/playwright/bin/driver-node
ENV PLAYWRIGHT_NODEJS_PATH=/opt/playwright/bin/driver-node
# Bound glibc's per-thread free lists and avoid a second BLAS worker pool
# beside Chromium, OpenCV and ONNX Runtime on small hosts.
ENV MALLOC_ARENA_MAX=2 OPENBLAS_NUM_THREADS=1
RUN .venv/bin/playwright --version
ARG BUILD_SHA=development
ARG APP_VERSION=1.0.3
ENV CLOUD_NTE_APP_VERSION=${APP_VERSION} CLOUD_NTE_BUILD_SHA=${BUILD_SHA} PYTHONFAULTHANDLER=1 \
    PATH="/app/.venv/bin:${PATH}"
LABEL org.opencontainers.image.title="Cloud NTE" \
      org.opencontainers.image.version=${APP_VERSION} \
      org.opencontainers.image.revision=${BUILD_SHA}
USER cloudnte
RUN /app/.venv/bin/cloud-nte --help > /dev/null
EXPOSE 8765
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s CMD ["/app/.venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/v1/health', timeout=2)"]
CMD ["/app/.venv/bin/cloud-nte"]
