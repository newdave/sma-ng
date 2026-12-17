# ──────────────────────────────────────────────────────────────────────────────
# Stage 1: FFmpeg 9.x builder
#
# Produces a mostly-static FFmpeg binary. Codec libraries (x264, x265, aac,
# opus, etc.) are linked statically. GPU acceleration APIs (VAAPI, QSV via
# oneVPL, NVENC via nv-codec-headers, Vulkan Video) are linked dynamically
# because they must dlopen GPU-vendor driver backends at runtime on the host.
#
# Note: libfdk-aac is intentionally excluded — it is non-free and not
# available in Ubuntu's main repository. FFmpeg's native AAC encoder is used
# instead (--enable-encoder=aac is on by default).
# ──────────────────────────────────────────────────────────────────────────────
# Base image pinned by digest (ubuntu:26.04 multi-arch index, resolved 2026-12-06)
# and written literally in each FROM line: Renovate's dockerfile manager only
# updates literal FROM references, not ARG-substituted ones. Keep the three
# FROM lines on the same digest.

FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS ffmpeg-builder

ARG FFMPEG_VERSION=9.1
# nv-codec-headers must match the NVENC API that FFMPEG_VERSION compiles
# against. Pin it — cloning the moving default branch breaks the build when
# upstream changes the NVENC struct layout ahead of an FFmpeg release
# (e.g. post-n13.0.19.0 split NV_ENC_CLOCK_TIMESTAMP_SET.countingType into
# countingTypeLSB/countingTypeMSB). Bump in lockstep with FFMPEG_VERSION.
# n13.0.19.1 is Video Codec SDK 13.0.19: NVENC needs NVIDIA driver 570.0 or
# newer (13.1 headers would raise that to 610.0). It still defines
# CUDA_ARRAY3D_VIDEO_ENCODE_DECODE and cuMemHostAlloc, which FFmpeg 9.1's
# configure probes for the CUDA-array decode path.
ARG NV_CODEC_HEADERS_VERSION=n13.0.19.1
# Injected automatically by Docker Buildx for multi-arch builds
ARG TARGETARCH

ENV DEBIAN_FRONTEND=noninteractive

# BuildKit cache mounts keep downloaded .deb files and apt lists between
# builds (outside the image layers); stop the base image deleting them.
RUN rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache

# Intel oneVPL (QSV) is only available on amd64 — add the Intel graphics PPA
# before installing any Intel iGPU-specific packages, and skip that path on arm64.
RUN --mount=type=cache,id=apt-cache-${TARGETARCH},target=/var/cache/apt,sharing=locked \
    --mount=type=cache,id=apt-lists-ffmpeg-${TARGETARCH},target=/var/lib/apt/lists,sharing=locked \
    apt-get update \
    && apt-get install -y --no-install-recommends software-properties-common \
    && if [ "$TARGETARCH" = "amd64" ]; then \
    add-apt-repository ppa:kobuk-team/intel-graphics \
    && apt-get update; \
    fi \
    && apt-get install -y --no-install-recommends \
    # Build tools
    build-essential \
    ccache \
    clang \
    cmake \
    git \
    nasm \
    yasm \
    pkg-config \
    wget \
    ca-certificates \
    # VAAPI / DRM (dynamic — GPU driver loaded at runtime)
    libva-dev \
    libdrm-dev \
    # Vulkan Video (headers only; libvulkan is dlopened at runtime). FFmpeg
    # 9.1 needs headers >= 1.4.317 for av1_vulkan and VP9 decode, plus a GLSL
    # compiler and SPIR-V headers for the *_vulkan filters (scale_vulkan).
    libvulkan-dev \
    glslang-tools \
    spirv-headers \
    # Codec libraries (statically linked into the binary)
    libssl-dev \
    zlib1g-dev \
    libx264-dev \
    libx265-dev \
    libmp3lame-dev \
    libopus-dev \
    libvorbis-dev \
    libogg-dev \
    libvpx-dev \
    libass-dev \
    libfreetype6-dev \
    libfontconfig1-dev \
    libzimg-dev \
    libopenjp2-7-dev \
    libaom-dev \
    libdav1d-dev \
    libsvtav1enc-dev \
    # oneVPL / Intel QSV — amd64 only (not available in arm64 Ubuntu repos)
    && if [ "$TARGETARCH" = "amd64" ]; then \
    apt-get install -y --no-install-recommends libvpl-dev; \
    fi \
    && apt-get purge -y --auto-remove software-properties-common

# ── nv-codec-headers (NVENC/NVDEC — headers only, no CUDA needed at build time)
# Sources live in BuildKit cache mounts (persisted across CI runs by
# buildkit-cache-dance) so a layer-cache miss does not re-download them. Each
# checkout/tarball is keyed by version and re-fetched when it fails validation.
# An empty cache mount (plain build without a cache) just downloads.
RUN --mount=type=cache,id=ffmpeg-src-${TARGETARCH},target=/var/cache/ffmpeg-src,sharing=locked \
    src="/var/cache/ffmpeg-src/nv-codec-headers-${NV_CODEC_HEADERS_VERSION}" \
    && if ! git -C "$src" rev-parse --verify HEAD >/dev/null 2>&1; then \
    rm -rf "$src" \
    && git clone --depth 1 --branch "${NV_CODEC_HEADERS_VERSION}" \
    https://github.com/FFmpeg/nv-codec-headers "$src"; \
    fi \
    && make -C "$src" install PREFIX=/usr

# ── FFmpeg 9.x ────────────────────────────────────────────────────────────────
# SHA-256 of ffmpeg-${FFMPEG_VERSION}.tar.xz; bump FFMPEG_SHA256 with FFMPEG_VERSION.
# Declared here, next to its only use, so changing it does not bust earlier layers.
ARG FFMPEG_SHA256=1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433
RUN --mount=type=cache,id=ffmpeg-src-${TARGETARCH},target=/var/cache/ffmpeg-src,sharing=locked \
    tarball="/var/cache/ffmpeg-src/ffmpeg-${FFMPEG_VERSION}.tar.xz" \
    && if ! echo "${FFMPEG_SHA256}  $tarball" | sha256sum -c - >/dev/null 2>&1; then \
    rm -f "$tarball" \
    && wget -q "https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz" -O "$tarball.part" \
    && echo "${FFMPEG_SHA256}  $tarball.part" | sha256sum -c - \
    && xz -t "$tarball.part" \
    && mv "$tarball.part" "$tarball"; \
    fi \
    && echo "${FFMPEG_SHA256}  $tarball" | sha256sum -c - \
    && tar -xf "$tarball" -C /tmp \
    && mv /tmp/ffmpeg-${FFMPEG_VERSION} /tmp/ffmpeg

WORKDIR /tmp/ffmpeg

# Build FFmpeg; --enable-libvpl (Intel QSV) is amd64-only.
# Objects are cached by ccache in a BuildKit cache mount (persisted across CI
# runs by buildkit-cache-dance), so a layer-cache miss recompiles only what changed.
RUN --mount=type=cache,id=ffmpeg-ccache-${TARGETARCH},target=/var/cache/ccache,sharing=locked \
    export CCACHE_DIR=/var/cache/ccache CCACHE_BASEDIR=/tmp/ffmpeg CCACHE_COMPILERCHECK=content; \
    VPL_FLAG=$([ "$TARGETARCH" = "amd64" ] && echo "--enable-libvpl" || true); \
    ./configure \
    --cc="ccache gcc" \
    --cxx="ccache g++" \
    --prefix=/usr/local \
    --extra-cflags="-I/usr/local/include" \
    --extra-ldflags="-L/usr/local/lib" \
    --extra-libs="-lpthread -lm -lz -ldl" \
    --enable-static \
    --disable-shared \
    --enable-gpl \
    --enable-version3 \
    --disable-doc \
    --disable-htmlpages \
    --disable-manpages \
    --disable-podpages \
    --disable-txtpages \
    --disable-debug \
    --enable-optimizations \
    --enable-vaapi \
    --enable-libdrm \
    --enable-vulkan \
    ${VPL_FLAG} \
    --enable-ffnvcodec \
    --enable-cuda-llvm \
    --enable-libx264 \
    --enable-libx265 \
    --enable-libmp3lame \
    --enable-libopus \
    --enable-libvorbis \
    --enable-libvpx \
    --enable-libass \
    --enable-libfreetype \
    --enable-libfontconfig \
    --enable-libzimg \
    --enable-libopenjpeg \
    --enable-libaom \
    --enable-libdav1d \
    --enable-libsvtav1 \
    --enable-openssl \
    --enable-protocol=https \
    && make -j$(nproc) \
    && ccache -s \
    && make install \
    && strip /usr/local/bin/ffmpeg /usr/local/bin/ffprobe

# ──────────────────────────────────────────────────────────────────────────────
# Stage 2: Python dependency builder
# ──────────────────────────────────────────────────────────────────────────────
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS python-builder

# Python comes from mise, not apt: `mise install python` reads the repo's
# mise.toml, so the image runs the same interpreter version as dev and CI.
# MISE_DATA_DIR is fixed so the runtime stage can copy the install to the
# same path the /venv interpreter symlink points at.
ARG MISE_VERSION=v2026.12.1
# SHA-256 of the mise release tarballs (GitHub release asset digests).
# Bump both with MISE_VERSION.
ARG MISE_SHA256_AMD64=30df70ba1573f1a904d34ca07f2004a48f7ceb134b4d4fc2b716d33bca6ccaa6
ARG MISE_SHA256_ARM64=59cdec694a1d3f51106732c914740b79e8505c9f003e340f2e3af09757cc70b5
ENV DEBIAN_FRONTEND=noninteractive \
    MISE_DATA_DIR=/opt/mise \
    MISE_CACHE_DIR=/root/.cache/mise \
    MISE_PYTHON_COMPILE=0 \
    MISE_YES=1
ARG TARGETARCH

# BuildKit cache mounts keep downloaded .deb files and apt lists between
# builds (outside the image layers); stop the base image deleting them.
RUN rm -f /etc/apt/apt.conf.d/docker-clean \
    && echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache

RUN --mount=type=cache,id=apt-cache-${TARGETARCH},target=/var/cache/apt,sharing=locked \
    --mount=type=cache,id=apt-lists-python-${TARGETARCH},target=/var/lib/apt/lists,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl

# Pinned release tarball, verified against a hard-coded SHA-256 before install.
RUN case "$TARGETARCH" in \
    amd64) mise_arch=x64; mise_sha="$MISE_SHA256_AMD64" ;; \
    arm64) mise_arch=arm64; mise_sha="$MISE_SHA256_ARM64" ;; \
    *) echo "unsupported TARGETARCH: $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && mise_tar="mise-${MISE_VERSION}-linux-${mise_arch}.tar.gz" \
    && curl -fsSL -o "/tmp/$mise_tar" "https://github.com/jdx/mise/releases/download/${MISE_VERSION}/${mise_tar}" \
    && echo "${mise_sha}  /tmp/${mise_tar}" | sha256sum -c - \
    && tar -xzf "/tmp/$mise_tar" -C /tmp mise/bin/mise \
    && install -m 0755 /tmp/mise/bin/mise /usr/local/bin/mise \
    && rm -rf "/tmp/$mise_tar" /tmp/mise \
    && mise --version

WORKDIR /build

COPY mise.toml ./
RUN --mount=type=cache,id=mise-${TARGETARCH},target=/root/.cache/mise,sharing=locked \
    mise trust /build/mise.toml \
    && mise install python \
    && ln -s "$(mise where python)" /opt/mise/python

COPY setup/requirements.lock setup/requirements-build.lock ./
COPY pyproject.toml ./
COPY README.md ./

RUN --mount=type=cache,id=pip-${TARGETARCH},target=/root/.cache/pip,sharing=locked \
    /opt/mise/python/bin/python3 -m venv /venv \
    && /venv/bin/pip install --require-hashes --no-deps -r requirements-build.lock \
    && /venv/bin/pip install --require-hashes --no-warn-script-location -r requirements.lock

# ──────────────────────────────────────────────────────────────────────────────
# Stage 3: Runtime image
# ──────────────────────────────────────────────────────────────────────────────
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS runtime

# Injected automatically by Docker Buildx for multi-arch builds
ARG TARGETARCH

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VIRTUAL_ENV=/venv \
    PATH="/venv/bin:/usr/local/bin:$PATH"

# Runtime shared libraries required by the FFmpeg binary.
# Each entry maps to a --enable-* flag used at build time.
#
# GPU / hardware acceleration (dynamic — GPU driver on host at runtime):
#   libva2        — VAAPI dispatcher          (--enable-vaapi)
#   libva-drm2    — VAAPI DRM backend         (--enable-vaapi)
#   mesa-va-drivers — Generic VAAPI userspace drivers (AMD/Intel fallback)
#   intel-media-va-driver-non-free / i965-va-driver-shaders — Intel VAAPI userspace drivers
#   vainfo       — VAAPI capability/debug utility
#   libdrm2       — DRM/KMS                   (--enable-libdrm)
#   libvulkan1    — Vulkan loader, dlopened   (--enable-vulkan)
#   mesa-vulkan-drivers — Intel ANV / AMD RADV Vulkan Video drivers. The
#                   lavapipe CPU ICD is removed: FFmpeg selects Vulkan devices
#                   by index, and a CPU device has no video queues.
#   NVIDIA Vulkan: ICD provided by the host driver (NVIDIA_DRIVER_CAPABILITIES
#                   must include graphics,video)
#   libvpl2       — Intel oneVPL dispatcher    (--enable-libvpl)
#   libmfx-gen1*  — Intel oneVPL GPU runtime   (QSV implementation backend)
#   intel-opencl-icd — Intel OpenCL userspace runtime (compute dependency)
#   intel-gpu-tools — Intel GPU diagnostics    (intel_gpu_top, intel_gpu_time)
# NVENC: no runtime lib — provided by the NVIDIA host driver
#         (--enable-ffnvcodec, run with --gpus / --runtime=nvidia)
#
# Video codecs:
#   libx264-165   — H.264 encoder             (--enable-libx264)
#   libx265-215   — H.265/HEVC encoder        (--enable-libx265)
#   libvpx12      — VP8/VP9                   (--enable-libvpx)
#   libaom3       — AV1 encoder/decoder       (--enable-libaom)
#   libdav1d7     — AV1 decoder               (--enable-libdav1d)
#   libsvtav1enc2 — AV1 encoder (SVT)        (--enable-libsvtav1)
#   libopenjp2-7  — JPEG2000                  (--enable-libopenjpeg)
#
# Audio codecs:
#   libmp3lame0   — MP3 encoder               (--enable-libmp3lame)
#   libopus0      — Opus encoder/decoder      (--enable-libopus)
#   libvorbis0a   — Vorbis decoder            (--enable-libvorbis)
#   libvorbisenc2 — Vorbis encoder            (--enable-libvorbis)
#
# Filters / rendering:
#   libass9       — ASS/SSA subtitle rendering (--enable-libass)
#   libfreetype6  — Font rendering             (--enable-libfreetype)
#   libfontconfig1— Font configuration         (--enable-libfontconfig)
#   libzimg2      — zscale filter              (--enable-libzimg)
#
# Network / TLS:
#   libssl3t64    — OpenSSL TLS               (--enable-openssl)
# Intel oneVPL and Intel VA userspace packages are only available/useful on
# amd64 here — add the Intel graphics PPA before installing any Intel iGPU
# runtime packages and skip that path on arm64.
# Cache mounts as in the builder stages; the image keeps Ubuntu's docker-clean
# apt behaviour, so it is only set aside for this step.
RUN --mount=type=cache,id=apt-cache-${TARGETARCH},target=/var/cache/apt,sharing=locked \
    --mount=type=cache,id=apt-lists-runtime-${TARGETARCH},target=/var/lib/apt/lists,sharing=locked \
    mv /etc/apt/apt.conf.d/docker-clean /tmp/docker-clean \
    && apt-get update \
    && apt-get install -y --no-install-recommends software-properties-common \
    && if [ "$TARGETARCH" = "amd64" ]; then \
    add-apt-repository ppa:kobuk-team/intel-graphics \
    && apt-get update; \
    fi \
    && apt-get install -y --no-install-recommends \
    libva2 \
    libva-drm2 \
    mesa-va-drivers \
    vainfo \
    libdrm2 \
    libvulkan1 \
    mesa-vulkan-drivers \
    libx264-165 \
    libx265-215 \
    libvpx12 \
    libaom3 \
    libdav1d7 \
    libsvtav1enc2 \
    libopenjp2-7 \
    libmp3lame0 \
    libopus0 \
    libvorbis0a \
    libvorbisenc2 \
    libass9 \
    libfreetype6 \
    libfontconfig1 \
    libzimg2 \
    libssl3t64 \
    ca-certificates \
    util-linux \
    tini \
    # oneVPL / Intel QSV runtime, MFX compatibility libs, and Intel VA userspace drivers — amd64 only
    && if [ "$TARGETARCH" = "amd64" ]; then \
    if apt-cache show libmfx-gen1 >/dev/null 2>&1; then MFX_GEN_PKG=libmfx-gen1; else MFX_GEN_PKG=libmfx-gen1.2; fi; \
    apt-get install -y --no-install-recommends \
    libvpl2 \
    "$MFX_GEN_PKG" \
    intel-media-va-driver-non-free \
    i965-va-driver-shaders \
    intel-opencl-icd \
    intel-gpu-tools; \
    fi \
    && apt-get purge -y --auto-remove software-properties-common \
    && rm -f /usr/share/vulkan/icd.d/lvp_icd*.json \
    && mv /tmp/docker-clean /etc/apt/apt.conf.d/docker-clean

# Copy FFmpeg binaries from builder
COPY --from=ffmpeg-builder /usr/local/bin/ffmpeg  /usr/local/bin/ffmpeg
COPY --from=ffmpeg-builder /usr/local/bin/ffprobe /usr/local/bin/ffprobe

# Copy Python venv from builder
COPY --from=python-builder /opt/mise /opt/mise
COPY --from=python-builder /venv /venv

# Copy application code
# ubuntu:26.04 ships 'ubuntu' at UID/GID 1000 — use it as-is, but ensure it
# can access Intel render nodes in environments where the container relies on a
# fixed supplemental render group.
RUN if ! getent group render >/dev/null; then \
    groupadd -g 992 render; \
    fi \
    && usermod -aG render ubuntu

WORKDIR /app
COPY --chown=ubuntu:ubuntu . .

# Rewrite repo entry-script shebangs for the container venv location.
# Source checkouts use /opt/sma/venv/bin/python3 for bare-metal installs,
# while the Docker image builds and runs its virtualenv at /venv.
RUN find /app -maxdepth 1 -type f \( \
    -name 'daemon.py' -o \
    -name 'manual.py' -o \
    -name 'rename.py' \
    \) -exec sed -i '1s|^#!/opt/sma/venv/bin/python3$|#!/venv/bin/python3|' {} + \
    -exec chown ubuntu:ubuntu {} +

# Register the sma-ng package metadata in the venv so
# importlib.metadata.version("sma-ng") at runtime returns the real version
# (otherwise the daemon reports version="unknown" via /status, which makes
# the admin UI's per-node version column useless and hides image lag from
# operators). --no-deps avoids reinstalling anything from requirements.txt;
# --no-build-isolation reuses the already-installed setuptools.
# The build leaves root-owned build/ and *.egg-info in /app; the metadata now
# lives in the venv, so remove them rather than re-chowning the whole tree.
RUN /venv/bin/pip install --no-cache-dir --no-deps --no-build-isolation /app \
    && rm -rf /app/build /app/*.egg-info

# Bake the source commit into the image so the running daemon can report it
# via /health and /status. The semver alone (importlib.metadata) can't
# distinguish commits within a release, so operators need the SHA to tell
# whether a given fix is actually deployed. Passed by the docker.yml workflow
# as build-arg SMA_GIT_SHA=${{ github.sha }}; defaults to "unknown" for local
# builds that don't set it.
ARG SMA_GIT_SHA=unknown
ENV SMA_GIT_SHA=${SMA_GIT_SHA}

# Install entrypoint script (root-owned, world-executable)
COPY docker/docker-entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

# Host CLI bootstrap: install-smang.sh and `sma upgrade` copy it out of the image
# as /usr/local/bin/sma (see docs/docker-quickstart.md). The build SHA is
# substituted so `sma version` shows which image it came from.
COPY setup/sma-host.sh /usr/local/bin/sma-host
RUN sed "s|@SMA_GIT_SHA@|${SMA_GIT_SHA}|" /usr/local/bin/sma-host > /tmp/sma-host \
    && mv /tmp/sma-host /usr/local/bin/sma-host \
    && chmod 755 /usr/local/bin/sma-host

# Runtime directories (seeded at startup via entrypoint; override with volume mounts)
RUN mkdir -p /config /logs /data /mnt /transcode \
    && chown -R ubuntu:ubuntu /config /logs /data

# /app stays root-owned; resources.log creates these two at import time as the runtime user.
RUN mkdir -p /app/config /app/logs \
    && chown ubuntu:ubuntu /app/config /app/logs

VOLUME ["/config", "/logs", "/data", "/mnt", "/transcode"]

EXPOSE 8585

# Entrypoint runs as root so it can reconcile /dev/dri device GIDs with
# the in-container `ubuntu` user before dropping privileges via setpriv.
# This makes QSV/VAAPI work without requiring the operator to set
# RENDER_GID/VIDEO_GID in .env to match their host.

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD ["/venv/bin/python3", "/app/scripts/docker_healthcheck.py"]

# tini as PID 1 → entrypoint seeds /app/config → daemon starts
# Daemon options are passed explicitly; persistent settings live in
# /config/sma-ng.yml.
#
# Worker count resolution (highest precedence first):
#   1. SMA_WORKERS env var (injected as --workers via the shell shim below)
#   2. daemon.workers in /config/sma-ng.yml
#   3. Schema default (4)
# The ${SMA_WORKERS:+--workers "$SMA_WORKERS"} form only emits the flag when
# the variable is set and non-empty — otherwise the daemon falls through to
# the config file value.
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["sh", "-c", "exec python3 daemon.py \
    --host 0.0.0.0 \
    --port 8585 \
    ${SMA_WORKERS:+--workers \"$SMA_WORKERS\"} \
    --daemon-config /config/sma-ng.yml \
    --logs-dir /logs"]
