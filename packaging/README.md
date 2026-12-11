# Standalone AppImage packaging requirements

**Audience: developers and advanced administrators.**

The standalone development AppImage is built by the container pipeline below;
the Python wheel alone is not self-contained. The provisional baseline is
**Linux x86-64, Debian 13/glibc 2.41**. A lower baseline and wider compatibility
matrix are not qualified. The payload includes:

- Python, the desktop frontend and reviewed portable controller helpers.
- PySide6/Qt Widgets/OpenGL and necessary platform plugins; no WebEngine UI.
- libmpv and compatible media dependencies, leaving host graphics drivers out.
- FFmpeg executable with MPEG-TS/segment muxers for local time shifting, plus
  the rolling-buffer modules and desktop-only storage/worker adapters.
- A pinned Tvheadend with SAT-IP client support, scan tables and licences/sources.
- Cantarell and DejaVu Sans fonts for the Qt interface,
  icon, desktop entry, launcher and third-party notices.

Tvheadend must run as an owned child of the logged-in user, with its database
in private user data storage outside the AppImage. Bind playback/admin to
loopback, separate their credentials and refuse conflicts with an existing
backend. Do not launch it with unauthenticated `--noacl` access, run a system
service, reuse Pi Buildroot output or shut down unrelated processes. Native Qt
setup must drive its API; browser administration is not a required user step.

## Build

The host needs Docker and Python for source staging, not a native Tvheadend
installation. All compiler/system-package installation occurs in a container.
From the repository root:

```sh
bash packaging/build-appimage.sh
```

Output is under `dist/appimage/`: the executable AppImage, SHA256SUMS,
source hash manifest, exact installed Debian package inventory, hashed Python
requirements and a development source archive. Compiled intermediates remain
under `build/appimage-cache/`. Public staged source is retained under
`/tmp/opencode/satip-appimage-source-*` for inspection. The full checkout, its
private files and Pi artifacts are never mounted into the build container.

`source-manifest.json` includes a hash-based `source_id`, per-file hashes, a
Git revision when available and whether the checkout was dirty. The source ID
identifies staged inputs even without a commit; version labels alone do not.
Compare the manifest against the intended source before attributing validation
results to it. Old artifacts may not match the checkout.

The container base digest, Tvheadend revision/archive hash, Qt/Python binding
wheel hashes and AppImage runtime/source hashes are pinned. Debian binary
versions are recorded, but its APT repository snapshot is **not pinned yet**.
The current pipeline is repeatable development tooling, not a promise of
byte-identical reproducible release builds.

Tvheadend is compiled with SAT-IP client support and without DVB device access,
SAT-IP server, transcoding, recording helpers or external static-media downloads.
Its browser assets are embedded for the API backend, but configuration uses
native Qt dialogs. The desktop scanner imports the bundled DVBv5 Astra tables
directly; the backend's own scan-table downloader is disabled. The mux-grace
patch is not included; switching performance is not qualified.

The desktop-only `patch-tvheadend.py` decouples UPnP/SSDP from the HTTP/HTSP
bind address. Administration and playback stay on `127.0.0.1`; the discovery
reply socket uses the normal LAN route instead of loopback. The patch fails
if the pinned initialization changes, and is included in the staged source
manifest/archive. It does not change the Pi backend or enable a SAT-IP server.
Receiver setup explicitly retriggers discovery on every connect/retry.

The HTTP subnet fallback uses the self-contained stdlib-only description and
interface helpers in `src/satip_desktop/core/discovery.py`. No appliance packages,
services or dependencies are included. Parallel probing, deadline/cancellation
and native server selection live in `src/satip_desktop/discovery.py` and
`receiver_gui.py`.

Native dependency closure is checked for every retained ELF module/plugin.
Only the Qt Widgets/OpenGL module set and required platform/image plugins are
retained; QML, WebEngine and designer plugins are not shipped. Packaging requires
both X11 (`libqxcb.so`) and the pinned Qt 6.12 Wayland plugin (`libqwayland.so`);
missing either fails the build. Host glibc and
graphics-stack interfaces/drivers remain external. `native-inventory.json`
inside `usr/share/satip-desktop` records copied libraries and exclusions.
The FFmpeg executable is included in that ELF closure. Packaged capture resolves
it inside the AppImage and never uses a host FFmpeg fallback. Its Debian notice
is included; complete FFmpeg/libav corresponding-source collection remains part
of the distribution limitations below.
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
launch; differing existing files are preserved. See the desktop viewing guide
for installation and removal instructions.

```sh
dist/appimage/SAT-IP-Desktop-0.1.0-dev-x86_64.AppImage --appimage-extract-and-run --check-runtime
dist/appimage/SAT-IP-Desktop-0.1.0-dev-x86_64.AppImage --appimage-extract-and-run --check-backend
```

The second command starts/authenticates/stops the **bundled** backend using a
temporary profile with SAT-IP discovery disabled. It does not scan or occupy a
tuner. Actual viewing/setup starts only through the normal desktop app.
`--appimage-extract-and-run` avoids a FUSE mount; extraction needs writable
temporary storage with execution allowed. Normal file-manager/FUSE launch must
also be tested on target machines.

## Current distribution limitations

This is a **development testing artifact**, not a qualified public release.
Bundled components retain their own licences. Licence notices, source identities,
the frontend source, Tvheadend source and runtime source are collected, but
`desktop-build-sources.tar.gz` is **not yet the complete corresponding-source
bundle** for Qt, libmpv and all media/system dependencies. Complete
collection and a licence/security review are required for public distribution.

Qualification includes clean-desktop launch without separately installed
Python/Qt/mpv/Tvheadend, file-manager/FUSE and extraction launch, preferences
retained after replacement, cancelled/interrupted scan restoration, shutdown,
port conflicts, physical free-to-air playback and native Wayland. Successful
builds and synthetic checks are not evidence of physical tuner/picture/audio
acceptance.
