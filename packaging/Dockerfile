FROM debian:13-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
ENV DEBIAN_FRONTEND=noninteractive
RUN sed -i "s/^Types: deb$/Types: deb deb-src/" /etc/apt/sources.list.d/debian.sources
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential pkg-config python3 python3-dev python3-venv python3-pip \
    libssl-dev zlib1g-dev libpcre2-dev liburiparser-dev gettext curl ca-certificates \
    libmpv2 ffmpeg libxcb-cursor0 libegl1 libgl1 libglib2.0-0t64 \
    fonts-dejavu-core fonts-cantarell dtv-scan-tables squashfs-tools patchelf libxkbcommon-x11-0 \
    libxcb-icccm4 libxcb-keysyms1 libxcb-image0 libxcb-render-util0 libxcb-xinerama0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
