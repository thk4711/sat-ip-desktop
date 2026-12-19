# Validation procedures and current limits

SAT-IP Desktop is being prepared for an initial prerelease. Automated tests
alone do not establish physical reception, audible sound or desktop portability.

## User-reported physical acceptance

| Item | Reported result |
|---|---|
| Artifact | AppImage, tested before the release-preparation changes |
| Operating system | Debian 14 |
| Desktop session | Native Wayland |
| SAT-IP receiver | Commercial Digibit Twin |
| Outcome | Maintainer reports all their tests passed |

This report establishes a successfully tested hardware/desktop combination.
It is not an independently reproduced result, nor a per-case test log. The
artifact checksum, exact Debian build, compositor/GPU and individual acceptance
cases were not supplied. Do not infer qualification of other configurations.
Retest the final release AppImage and record its checksum/source identity before
publishing the draft. The physical checklist below remains the regression scope.

## Source checks

From the repository root after installing development dependencies:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m ruff check src tests packaging validation
PYTHON=.venv/bin/python bash scripts/check.sh
```

Install `build` and `ruff` before using `scripts/check.sh`; it also builds wheel
and source archives. Tests use fakes and temporary profiles, never a physical
tuner or actual Tvheadend. Offscreen GUI tests cannot establish compositor/OpenGL
rendering. Desktop services use fake D-Bus calls. CI additionally runs synthetic
Qt/libmpv playback under Xvfb.

## Tuner-free integration checks

Install FFmpeg for checkout tests and generate a fixture; the script refuses
to overwrite an existing file:

```sh
bash scripts/make-demo.sh /tmp/opencode/satip-desktop-demo.ts
.venv/bin/python validation/smoke_playback.py /tmp/opencode/satip-desktop-demo.ts --null-audio --check-epg
.venv/bin/python validation/smoke_timeshift.py /tmp/opencode/satip-desktop-demo.ts --qt-player --startup-jitter
```

`smoke_playback.py` needs a working display/OpenGL session. It checks advancing
playback, rendered colour samples, media policy, EPG, resize, fullscreen and
shutdown using local media and actual Qt/libmpv. Audio is muted/null, not an
audible-sound test. Set `QT_QPA_PLATFORM=wayland` for native Wayland or `xcb` for
X11/XWayland. Xvfb/XWayland do not qualify a native X11 desktop session.

`smoke_timeshift.py` is headless and uses paced local media, temporary disk/tmpfs,
FFmpeg and null audio. `--qt-player` checks callbacks, paused Preferences, reader
handover, LIVE and storage-loss recovery. `--startup-jitter` inserts a delivery
gap. It does not establish rendered delayed picture, audible transitions,
long-session retention or real network/tuner behaviour. Tmpfs must have enough
space; the container check allocates 256 MiB.

Both smoke tools accept `--audio-languages eng deu` for multilingual fixtures.
Include non-German and unspecified-language fixtures when testing audio policy;
the default fixture is not a multilingual qualification.

## UI and desktop checks

```sh
QT_QPA_PLATFORM=wayland .venv/bin/python validation/check_preferences.py /tmp/opencode/preferences-wayland
QT_QPA_PLATFORM=wayland .venv/bin/python validation/check_gui_redesign.py /tmp/opencode/satip-desktop-demo.ts /tmp/opencode/gui-wayland
.venv/bin/python validation/check_theme.py
```

Use `xcb` for X11/XWayland. Preferences captures use synthetic connection/search
results and a disposable backend without a network API. They exercise setup,
light/dark themes and narrow layouts. Viewing captures use local media/null audio;
the paused layout fixture is synthetic, not delayed-playback qualification.
Forced themes affect only the test process. `check_theme.py` needs a working
settings portal. Inspect actual scaling/DPR: platform scale and `QT_SCALE_FACTOR`
multiply. These checks do not qualify physical reception or audible playback.

On an actual desktop also check screen inhibition/release, missing-service
behaviour, MPRIS Play/Pause/channel/volume/fullscreen, window-state restoration,
title-bar appearance and taskbar matching. Fake-bus tests do not qualify these
optional integrations on every desktop.

## Packaged checks

Build using [packaging](../packaging/README.md). Verify `SHA256SUMS` and compare
`source-manifest.json` with the intended checkout before attributing results
to that source. Old artifact directories/shared versions are not a source match.

```sh
dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage --appimage-extract-and-run --check-runtime
dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage --appimage-extract-and-run --check-backend
bash validation/check-appimage.sh dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage /tmp/opencode/satip-desktop-demo.ts
```

The runtime check loads bundled dependencies. Backend checks use a temporary
profile with discovery disabled. The combined Docker check uses clean Debian 12
(glibc 2.36 baseline), no network, local media and no host
Python/Qt/mpv/backend/FFmpeg. Set `RUNTIME_IMAGE` to run the same isolated
suite against another prepared clean-runtime image (for example Ubuntu 24.04
LTS, Debian 13 or Fedora 41). It exercises backend startup/auth/cleanup,
synthetic receiver API operations, rendered playback/EPG and headless time
shifting. It does not qualify FUSE/file-manager launch, physical reception,
audible PipeWire output or native Wayland.

For extracted-AppImage UI checks set `root` to the absolute `squashfs-root`
path and use bundled Python:

```sh
export SATIP_APPDIR="$root" PYTHONHOME="$root/usr"
export PYTHONPATH="$root/usr/lib/python3.13/site-packages"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export LD_LIBRARY_PATH="$root/usr/lib:$PYTHONPATH/PySide6/Qt/lib"
export QT_PLUGIN_PATH="$PYTHONPATH/PySide6/Qt/plugins"
export QT_QPA_PLATFORMTHEME=xdgdesktopportal QT_QPA_FONTDIR="$root/usr/share/fonts"
QT_QPA_PLATFORM=wayland "$root/usr/bin/python3.13" validation/check_preferences.py /tmp/opencode/preferences-packaged
```

## Physical acceptance scope

Use a dedicated profile and free tuner, never another client's tuner without
permission. Record build identity, checksum, runtime versions, distribution,
GPU/driver, session and scaling with results outside maintained documentation.
Acceptance covers:

- H.264 HD and MPEG-2 SD/interlaced moving picture, deinterlacing/aspect ratios,
  audible normal/multilingual audio and lip sync.
- Discovery/manual setup, scan completion/cancellation/recovery, favourites and
  filters, persistence, changed receiver addresses and tuner/backend conflicts.
- Resize/multiple displays/high-DPI, native X11 and native Wayland, fullscreen,
  Escape/Tab focus, narrow controls, themes and desktop integration.
- Seeking both directions, paused frame updates, resume/LIVE, expired history,
  full/readonly/lost storage and long sessions.
- EPG rollover/cache/unavailability and rapid channel switching.
- Preferences safety, approved interruptions, failed setup, malformed-profile
  protection and retained settings after artifact replacement.
- Network/stream/backend failures, bounded shutdown, owned-process cleanup and
  no interference with other services.
- Clean-desktop FUSE/extraction/file-manager launch and launcher integration
  without separately installed app dependencies on each declared distribution.

macOS/Windows and other architectures are not qualified. Functional checks do
not establish complete corresponding-source collection or distribution licence
compliance; see packaging for those current limitations.
