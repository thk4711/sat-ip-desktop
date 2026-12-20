# Standalone AppImage packaging requirements

**Audience: developers and advanced administrators.** See
[third-party licensing](../THIRD_PARTY.md) before distributing binaries.

The standalone AppImage is built by the container pipeline below;
the Python wheel alone is not self-contained. The x86-64 compatibility baseline is
**Linux x86-64, Debian 12/glibc 2.36** with a pinned CPython 3.13 runtime built
from upstream source, covering distributions with glibc 2.36 or newer (such as
Debian 12+, Ubuntu 24.04 LTS+, Linux Mint 22+ and Fedora 37+). The payload includes:

- Python, the desktop frontend and self-contained core helpers.
- PySide6/Qt Widgets/OpenGL and necessary platform plugins; no WebEngine UI.
- libmpv and compatible media dependencies, leaving host graphics drivers out.
- FFmpeg executable with MPEG-TS/segment muxers for local time shifting, plus
  the rolling-buffer modules and desktop storage/worker adapters.
- A pinned Tvheadend with SAT-IP client support, DVB-S scan tables and licences/sources.
- Cantarell and DejaVu Sans fonts for the Qt interface,
  icon, desktop entry, launcher and third-party notices.

Tvheadend runs as an owned child of the logged-in user, with its database
in private user data storage outside the AppImage. Playback and administration
bind to loopback with separate random credentials, and conflicts with an
existing backend are refused. Tvheadend is never launched with `--noacl`, run
as a system service, or allowed to shut down unrelated processes. Native Qt
dialogs drive its API; browser administration is not required.

## Build

### Prerequisites

- A **Linux x86-64** (or **ARM64**) host with Bash, Python 3 and standard Unix tools.
  Python on the host is used only for staging; Python 3.13 is supplied inside Docker.
  Git is optional when building from an unpacked source archive; without Git
  the manifest records null revision/checkout metadata and still hashes sources.
- Docker with a running **Linux/amd64** (or **Linux/arm64**) daemon accessible to your normal user.
  Check `docker info` before building. Install/start Docker according to your
  distribution's instructions; do not run the build script with sudo. Docker
  access itself grants powerful host permissions; follow your security policy.
- Internet access to Docker Hub, `snapshot.debian.org`, `python.org`, PyPI and GitHub.
- Several GiB of free space for Docker images, compiled intermediates and output.

No host compiler, Qt, libmpv, FFmpeg, Tvheadend or FUSE installation is required.
All compiler/system-package installation occurs inside Docker. Both Linux x86-64
(`Dockerfile`, Debian 12 / glibc 2.36 baseline) and Linux ARM64 (`Dockerfile.aarch64`,
Debian 13 / glibc 2.41 baseline matching Qt 6.12 `manylinux_2_39_aarch64` wheels)
are supported; macOS and Windows build hosts are not supported. Set
`ALLOW_CROSS_BUILD=1` with `--arch aarch64` to cross-build via Docker emulation.
Every AppImage build also generates a verified `.AppImage.zsync` delta metadata
file with `zsyncmake`. The first build downloads dependencies and compiles
Tvheadend; subsequent builds reuse Docker layers and cache.

### Flatpak packaging

Flatpak manifests and AppStream metadata live under `packaging/flatpak/`
(`io.github.satip_desktop.SatipDesktop.yml`, `.metainfo.xml` and `.desktop`).
With `flatpak`, `flatpak-builder` and `org.freedesktop.Platform//25.08`
installed, build a local repository and single-file bundle from staged sources:

```sh
bash packaging/build-flatpak.sh
```

### One-command build

From the repository root:

```sh
bash packaging/build-appimage.sh
```

The script checks prerequisites, stages the public source allowlist, builds the
pinned Debian 12 container (including CPython 3.13), compiles the backend,
bundles its runtime and creates the AppImage. It can also be invoked by its absolute path from another directory.

```sh
bash packaging/build-appimage.sh --help
bash packaging/build-appimage.sh /absolute/path/to/output
# Optional: choose an existing writable temporary folder and compiler job count.
TMPDIR=/path/to/writable/temp BUILD_JOBS=2 bash packaging/build-appimage.sh
```

An explicit relative output path is relative to your current working directory;
the default is always the checkout's `dist/appimage/` (or `dist/appimage-aarch64/`
for ARM64). `BUILD_JOBS` must be a positive integer (default: 4). Staging uses
the system temporary directory, or `TMPDIR` when set.

### Outputs and rebuilding

Output is under `dist/appimage/`: the executable AppImage, `.AppImage.zsync`,
`SHA256SUMS`, source hash manifest, exact installed Debian package inventory,
hashed Python requirements and a source archive. Compiled intermediates remain
under `build/appimage-cache/`. Public staged source is retained in the printed
`satip-appimage-source-*` temporary directory for inspection, including after a
failure. Remove that directory manually when no longer needed. The full
checkout and untracked files are never mounted into the container.

Re-running the command overwrites the named output files. Use a separate output
directory to keep multiple builds side by side. Failed builds can leave partial
outputs; only use artifacts from a successful build and verify their checksums:

```sh
(cd dist/appimage && sha256sum -c SHA256SUMS)
```

The outputs are `SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage`,
`SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage.zsync`, `SHA256SUMS`,
`source-manifest.json`, `BUILD-PACKAGES.txt`, `requirements-appimage.txt` and
`desktop-build-sources.tar.gz`, plus `third-party-sources.tar.gz`,
`dependency-sources.json`, `LICENSES.tar.gz` and `THIRD_PARTY.md`. Both `build/`
and `dist/` are ignored by Git. The dependency collector adds downloads and
storage requirements; allow several more GiB and up to 90 minutes for CI.

`src/satip_desktop/__init__.py` is the single version authority for setuptools,
the UI, AppImage filename and version tag. `python3 packaging/version.py --tag`
prints the tag expected by the release workflow.

`source-manifest.json` includes a hash-based `source_id`, per-file hashes, a
Git revision when available and whether the checkout was dirty. The source ID
identifies staged inputs even without a commit; version labels alone do not.
Compare the manifest against the intended source before attributing validation
results to it.

The Debian/Alpine container base digests, Debian APT snapshot timestamp
(`snapshot.debian.org`), CPython 3.13 source archive hash, Tvheadend
revision/archive hash, Qt/Python binding wheel hashes and upstream source hashes
are pinned. `dependency-sources.json` records the exact `debian_snapshot`
timestamp and URIs used during the build, and `collect-sources.py` fails
closed if APT sources are unpinned. Alpine package versions are verified
against pinned `aports` recipes without an Alpine repository snapshot.
The pipeline is repeatable tooling, not a promise of byte-identical
reproducible release builds.

### Updating the Debian APT snapshot pin

1. Pull the current `debian:12-slim` (and `debian:13-slim` for ARM64) image,
   record each `@sha256:...` digest, and read its snapshot timestamp from
   `/etc/apt/sources.list.d/debian.sources` (a `YYYYMMDDTHHMMSSZ` timestamp
   served by `snapshot.debian.org`).
2. Update the `FROM ...@sha256:...` digest and `ARG DEBIAN_SNAPSHOT`
   together in `packaging/Dockerfile`, `packaging/Dockerfile.aarch64` and
   `validation/Dockerfile.clean-runtime`. Keep `Acquire::Check-Valid-Until "false"`
   configured in `/etc/apt/apt.conf.d/99snapshot` so aged snapshot `InRelease`
   metadata remains usable after its short validity window.
3. If updating the bundled CPython patch release, update `PYTHON_VERSION` and
   `PYTHON_SHA256` in `packaging/Dockerfile` and `packaging/Dockerfile.aarch64`
   together with `python_version` and the `Python-*.tar.xz` entry in
   `packaging/source-pins.json`.
4. Rebuild with `bash packaging/build-appimage.sh`, verify `SHA256SUMS` and
   `python3 packaging/verify-release.py dist/appimage --checkout "$PWD"`, and
   run `bash validation/check-appimage.sh`.

The AppImage launcher is built locally from pinned type-2 runtime sources,
libfuse and squashfuse. Its musl, zlib, zstd and mimalloc static dependencies
come from the Alpine builder. Matching pinned aports recipes and SHA512-verified
source downloads are collected; a package/recipe version mismatch fails the
build. `runtime-build.json` inside the dependency-source archive records the
launcher checksum, package inventory and source hashes. No moving prebuilt
runtime binary is downloaded. Update the Alpine base/recipe pins together if
package versions change.

### Troubleshooting

- **Missing Python/Docker or inaccessible daemon:** install the prerequisite,
  start Docker and run `docker info` as your normal user.
- **Unsupported architecture:** use Linux x86-64 or ARM64 with a matching Docker
  daemon (or set `ALLOW_CROSS_BUILD=1`).
- **Staging failure:** ensure `TMPDIR` exists and is writable, or unset it to
  use the system default. Check free disk space.
- **Download/checksum failure:** check network access. Do not disable checksum
  validation or replace a pinned dependency with a latest download. A deleted
  source or changed Alpine package/recipe requires a reviewed pin update.
- **Build killed/out of memory:** retry with `BUILD_JOBS=1` and more free memory.
- **Runtime glibc errors:** the x86-64 artifact needs glibc 2.36 or newer
  (Debian 12 baseline) and the ARM64 artifact needs glibc 2.41 or newer
  (Debian 13 baseline), even if built on a different host through Docker.

### Continuous integration

`.github/workflows/checks.yml` builds both x86-64 and ARM64 AppImages in a
matrix job on pushes and pull requests, verifies checksums and `.zsync`
metadata, and checks the bundled runtime and backend inside the builder
container with networking disabled. It does not upload binaries on ordinary
pushes/PRs. These checks do not prove physical TV reception, picture/audio
quality, clean-desktop dependency independence or Wayland support. See the
artifact tests below and `validation/README.md`.

### Python packages and source checks

For a Python wheel/source archive instead of the standalone AppImage, use a
Python 3.13+ development environment as described in the main README:

```sh
bash scripts/setup.sh
.venv/bin/python -m pip install build ruff mypy
PYTHON=.venv/bin/python bash scripts/check.sh
```

This runs the offscreen unit tests, translation checks, `ruff`, `mypy` and
Python package build, producing `dist/satip_desktop-0.1.0rc1-py3-none-any.whl`
and `dist/satip_desktop-0.1.0rc1.tar.gz`. To build only those packages:

```sh
.venv/bin/python -m build
```

The wheel is **not standalone**: checkout/wheel users need native libraries,
and TV reception needs the bundled backend resources. Use the AppImage or
Flatpak pipeline for the self-contained desktop artifact.

### Bundled backend and native dependencies

Tvheadend is compiled with SAT-IP client support and without DVB device access,
SAT-IP server, transcoding, recording helpers or external static-media downloads.
Its browser assets are embedded for the API backend, and configuration uses
native Qt dialogs. The desktop scanner imports the bundled DVBv5 satellite scan
tables directly; the backend's own scan-table downloader is disabled.

`patch-tvheadend.py` decouples UPnP/SSDP from the HTTP/HTSP bind address.
Administration and playback stay on `127.0.0.1`; the discovery reply socket
uses the normal LAN route instead of loopback. The patch fails if the pinned
initialization changes, and is included in the staged source manifest/archive.
Receiver setup explicitly retriggers discovery on every connect/retry.

The HTTP subnet fallback uses the stdlib-only description and interface helpers
in `src/satip_desktop/core/discovery.py`. Parallel probing, deadline/cancellation
and native server selection live in `src/satip_desktop/discovery.py` and
`receiver_gui.py`.

Native dependency closure is checked for every retained ELF module/plugin.
Only the Qt Widgets/OpenGL module set and required platform/image plugins are
retained; QML, WebEngine and designer plugins are not shipped. Packaging requires
both X11 (`libqxcb.so`) and the pinned Qt 6.12 Wayland plugin (`libqwayland.so`);
missing either fails the build. Host glibc, `libstdc++`, `libgcc_s`, core X11/XCB/Wayland
client/server protocol libraries (`libwayland-client`, `libxcb-dri3`, `libX11`, etc.) and
graphics-stack interfaces/drivers remain external so host Mesa/OpenGL/Wayland
drivers on newer distributions do not clash with bundled libraries.
Hardware-decoding loader libraries (`libva*`, `libvdpau`, `libvulkan`) are placed
under `usr/lib/fallback/<soname>/` so `AppRun` prefers the host's matching 64-bit
loaders for VA-API/VDPAU/Vulkan drivers while falling back to the bundled copies on
minimal systems that lack them. `collect-libraries.py` also checks every
retained ELF inside the AppDir against the architecture's glibc ceiling and records
`max_glibc`, copied libraries, fallback libraries and host exclusions in `native-inventory.json`
inside `usr/share/satip-desktop`.
The FFmpeg executable is included in that ELF closure. Packaged capture resolves
it inside the AppImage and never uses a host FFmpeg fallback. Its Debian notice
is included; its exact Debian source package and those of copied libav/codec
libraries are collected by `collect-sources.py`.
Fonts and application resources are resolved inside the package, independent
of the current working directory. Preferences/backend data remain outside it.

## Test the artifact

The canonical application icon is `src/satip_desktop/assets/satip-desktop.svg`
(relative to the repository root). It is included in wheels and staged AppImage source,
copied to the AppDir root and exposed as `.DirIcon`. Qt sets the window icon
and the `satip-desktop` desktop identity before creating windows. SVG image
and icon-engine plugins remain in the packaged native dependency closure.
The optional `--install-desktop-entry` command writes a per-user launcher
pointing to the persistent AppImage path, not its temporary extraction folder,
and installs the icon into the hicolor theme. Nothing is installed on normal
launch; differing existing files are preserved. See the main README
for installation and removal instructions.

```sh
dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage --appimage-extract-and-run --check-runtime
dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage --appimage-extract-and-run --check-backend
```

The second command starts/authenticates/stops the **bundled** backend using a
temporary profile with SAT-IP discovery disabled. It does not scan or occupy a
tuner. Actual viewing/setup starts only through the normal desktop app.
`--appimage-extract-and-run` avoids a FUSE mount; extraction needs writable
temporary storage with execution allowed. Normal file-manager/FUSE launch must
also be tested on target machines.

## Current distribution limitations

This is an **initial prerelease candidate**. The maintainer reports successful
AppImage testing on Debian 14/Wayland with a Digibit Twin; other distributions,
desktop environments, receivers and ARM64/Flatpak artifacts are not yet qualified.

Bundled components retain their own licences. `desktop-build-sources.tar.gz`
and `third-party-sources.tar.gz` together provide the collected application,
backend/runtime and dependency sources. `LICENSES.tar.gz` exports notices from
the same AppDir. Mechanical source coverage does not replace the ownership,
licence and source/build review in `THIRD_PARTY.md`; acknowledge that review only
after completing it. Unknown Qt source mappings, missing notices, unavailable
exact Debian sources and checksum mismatches fail the build.

Qualification includes clean-desktop launch without separately installed
Python/Qt/mpv/Tvheadend, file-manager/FUSE and extraction launch, preferences
retained after replacement, cancelled/interrupted scan restoration, shutdown,
port conflicts, physical free-to-air playback and native Wayland. Successful
builds and synthetic checks are not evidence of physical tuner/picture/audio
acceptance.

## GitHub release

1. Review `THIRD_PARTY.md`, commit the intended source changes and run
   `PYTHON=.venv/bin/python bash scripts/check.sh`. Confirm the public commit
   metadata and files contain only what you intend to publish.
2. Create/push the version tag printed by `python3 packaging/version.py --tag`
   (`v0.1.0rc1`), after configuring the intended GitHub remote. Push
   the workflow to the default branch as well so it can be dispatched.
3. In GitHub Actions, run **Draft AppImage release**, selecting that existing
   tag. Acknowledge licence review only after the maintainer review is complete.
   The workflow never runs from arbitrary pushes/tags and never automatically
   makes the release public.
4. It builds the tagged source, checks that its source manifest matches the
   clean commit, collects/verifies licence/source assets, runs clean-runtime
   synthetic playback/backend/time-shift checks, and creates a draft prerelease.
5. Download the draft’s complete asset set, check `SHA256SUMS`, and repeat the
   physical/Wayland regression checks on the final AppImage. Record the result
   against its checksum. Adjust the draft notes to describe this final test.
6. Publish the draft only when the review and regression results are acceptable.
   Keep **both source archives and licence assets attached** for as long as the
   binary is distributed. Do not attach AppImages to Git commits.

Local builds are also checked with:

```sh
python3 packaging/verify-release.py dist/appimage --checkout "$PWD"
# For a release, additionally require clean committed source identity:
python3 packaging/verify-release.py dist/appimage --checkout "$PWD" --release
```

Use a new empty output directory when assembling a release manually. Failed
builds may leave partial outputs; upload only the files covered by
the new successful build’s `SHA256SUMS`. The workflow uses a fresh runner and
uploads the explicit release asset list, not all files in `dist/`.
