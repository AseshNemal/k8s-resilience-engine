# One image for both uses. Build from the repository root:
#   docker build -f extension_v2/Dockerfile -t k8s-resilience-v2:dev .
# As a plain container it serves on TCP port 8000 (CMD). As a Docker Desktop extension, Docker reads
# metadata.json at the image root and extension/compose.yaml runs extension/entrypoint.sh instead.

# Host helper: one static binary per operating system, for this image's own architecture. Docker Desktop
# copies the one for the user's system onto their computer; metadata.json has no architecture field.
FROM --platform=$BUILDPLATFORM golang:1.26.12 AS helper
WORKDIR /src
COPY extension_v2/helper/go.mod extension_v2/helper/go.sum ./
RUN go mod download
COPY extension_v2/helper ./
ARG TARGETARCH
ENV CGO_ENABLED=0
RUN for os in darwin linux windows; do \
        ext=""; [ "$os" = "windows" ] && ext=".exe"; \
        GOOS="$os" GOARCH="$TARGETARCH" go build -trimpath -ldflags "-s -w" -o "/out/$os/resilience-v2-helper$ext" . || exit 1; \
    done

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY extension_v2/requirements.txt /tmp/requirements.txt
RUN pip install --only-binary :all: -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin app

# Code stays root-owned so the runtime user cannot modify it. Tests and dev files are not needed at runtime.
COPY extension_v2 ./extension_v2
RUN rm -rf extension_v2/tests extension_v2/.nexa extension_v2/scripts extension_v2/helper \
    && chmod 0755 extension_v2/extension/entrypoint.sh

# Docker Desktop extension layout: metadata, compose file and icon at the root, UI files under /ui.
COPY extension_v2/extension/metadata.json extension_v2/extension/compose.yaml extension_v2/extension/icon.svg /
COPY extension_v2/ui /ui
# Design prototypes are for local comparison only.
RUN rm -rf /ui/prototype extension_v2/ui/prototype
COPY --from=helper --chmod=0755 /out/darwin/resilience-v2-helper /darwin/resilience-v2-helper
COPY --from=helper --chmod=0755 /out/linux/resilience-v2-helper /linux/resilience-v2-helper
COPY --from=helper --chmod=0755 /out/windows/resilience-v2-helper.exe /windows/resilience-v2-helper.exe

LABEL org.opencontainers.image.title="Resilience Engine v2" \
      org.opencontainers.image.description="Connects to a local Kubernetes cluster and its traces. Development build of the v2 rebuild." \
      org.opencontainers.image.vendor="K8s Resilience Engine" \
      org.opencontainers.image.licenses="Apache-2.0" \
      com.docker.desktop.extension.api.version=">= 0.2.3" \
      com.docker.desktop.extension.icon="https://raw.githubusercontent.com/AseshNemal/k8s-resilience-engine/main/extension/icon.svg" \
      com.docker.extension.categories="kubernetes"

USER app
EXPOSE 8000
CMD ["uvicorn", "extension_v2.main:app", "--host", "0.0.0.0", "--port", "8000"]
