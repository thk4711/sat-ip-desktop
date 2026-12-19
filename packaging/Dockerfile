FROM debian:12-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
ARG DEBIAN_SNAPSHOT=20261218T000000Z
ARG PYTHON_VERSION=3.13.18
ARG PYTHON_SHA256=abb0102e6d4ae027509bcb82327d9dd85515b44a3ba8ad538cfc5e9847029f68
ARG BUILD_JOBS=4
ENV DEBIAN_FRONTEND=noninteractive
ENV DEBIAN_SNAPSHOT=${DEBIAN_SNAPSHOT}
RUN printf 'Acquire::Check-Valid-Until "false";\nAcquire::Retries "5";\n' > /etc/apt/apt.conf.d/99snapshot \
    && printf 'Types: deb deb-src\nURIs: http://snapshot.debian.org/archive/debian/%s\nSuites: bookworm bookworm-updates\nComponents: main\nSigned-By: /usr/share/keyrings/debian-archive-keyring.gpg\n\nTypes: deb deb-src\nURIs: http://snapshot.debian.org/archive/debian-security/%s\nSuites: bookworm-security\nComponents: main\nSigned-By: /usr/share/keyrings/debian-archive-keyring.gpg\n' "${DEBIAN_SNAPSHOT}" "${DEBIAN_SNAPSHOT}" > /etc/apt/sources.list.d/debian.sources
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential pkg-config python3 \
    libssl-dev zlib1g-dev libpcre2-dev liburiparser-dev gettext curl ca-certificates xz-utils \
    libffi-dev libsqlite3-dev liblzma-dev libbz2-dev libexpat1-dev uuid-dev libncursesw5-dev libreadline-dev \
    libmpv2 ffmpeg libxcb-cursor0 libegl1 libgl1 libglib2.0-0 \
    fonts-dejavu-core fonts-cantarell dtv-scan-tables squashfs-tools patchelf zsync libxkbcommon-x11-0 \
    libxcb-icccm4 libxcb-keysyms1 libxcb-image0 libxcb-render-util0 libxcb-xinerama0 \
    && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    curl -fL --retry 3 "https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tar.xz" -o /tmp/python.tar.xz; \
    echo "${PYTHON_SHA256}  /tmp/python.tar.xz" | sha256sum -c -; \
    tar -xf /tmp/python.tar.xz -C /tmp; \
    cd "/tmp/Python-${PYTHON_VERSION}"; \
    ./configure --prefix=/opt/python3.13 --with-system-expat --with-ensurepip=install; \
    make -j"${BUILD_JOBS}"; \
    make install; \
    install -Dm644 LICENSE /opt/python3.13/share/licenses/python3.13/LICENSE; \
    /opt/python3.13/bin/python3.13 -c "import ssl, sqlite3, ctypes, zlib, lzma, bz2, xml.parsers.expat, hashlib, uuid"; \
    rm -rf "/tmp/Python-${PYTHON_VERSION}" /tmp/python.tar.xz
ENV PATH="/opt/python3.13/bin:${PATH}"
WORKDIR /build
