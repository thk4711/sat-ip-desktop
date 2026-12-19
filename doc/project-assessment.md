# SAT-IP Desktop — Assessment and Step-by-Step Action Plan

## 1. Current State Summary

**SAT-IP Desktop (`0.1.0rc1`)** is a well-engineered initial prerelease (~7,200 LOC application/packaging Python, ~4,700 LOC tests, 254 passing unit tests, clean `ruff` lint).

### Verified Strengths
- **Security & process ownership:** Private loopback-only bundled Tvheadend (`src/satip_desktop/local_backend.py`, `src/satip_desktop/backend_guardian.py`), profile lock, separate random admin/playback credentials, atomic `0o600`/`0o700` JSON storage, symlink rejection, malformed-profile write protection, and credential-free `satiptv://` playback (`src/satip_desktop/stream.py`).
- **Desktop UX:** Adwaita-style light/dark theme tracking desktop accent/fonts (`src/satip_desktop/appearance.py`), bundled symbolic icons, non-disruptive Preferences while watching/paused, fullscreen overlay controls, MPRIS integration, and RAM-first local time shifting that writes to disk only after Pause.
- **Release & licence pipeline:** Pinned source builds for Tvheadend and AppImage type-2 runtime, full ELF closure checking (`packaging/collect-libraries.py`), Debian/upstream source and licence collection (`packaging/collect-sources.py`, `packaging/verify-release.py`), clean-container runtime checks (`validation/check-appimage.sh`), and licence-gated draft GitHub releases.

### Working Method for All Steps Below
After completing any step:
1. Run `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v`
2. Run `.venv/bin/python -m ruff check src tests packaging validation`
3. For packaging changes, rebuild with `bash packaging/build-appimage.sh` and run `bash validation/check-appimage.sh`.

---

## Phase 1: Immediate Pre-Release Hygiene (Low Risk, Quick Wins)

### Step 1.1 — Restore prominent prerelease & runtime requirements in `README.md` and `pyproject.toml`
- **Why:** Uncommitted edits in `README.md` removed the top prerelease status and glibc 2.41 requirement; `pyproject.toml` still calls the project a "prototype".
- **Files:** `README.md`, `pyproject.toml`
- **Actions:**
  - [ ] Restore a concise top-of-README status & requirements callout (Linux x86-64, glibc 2.41+, Astra 19.2°E FTA HD/SD, tested config).
  - [ ] Update `pyproject.toml` `description` from `"Qt desktop SAT-IP viewing prototype"` to a release-appropriate summary.
  - [ ] Review and commit or revert the table-formatting diff in `THIRD_PARTY.md`.
- **Verification:** `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests/test_structure.py -v`

### Step 1.2 — Clean up stale build intermediates in `packaging/build-in-container.sh`
- **Why:** Repeated container builds leave old `AppDir-*` directories and `.squashfs` files in `build/appimage-cache/`, wasting gigabytes of disk space.
- **Files:** `packaging/build-in-container.sh`
- **Actions:**
  - [ ] Add a `trap` in `packaging/build-in-container.sh` to remove the temporary `$app` directory and `$app.squashfs` on exit (keeping reusable download/compile caches like `tvheadend.tar.gz` and `wheels/`).
  - [ ] Clean existing stale `AppDir-*` artifacts from `build/appimage-cache/`.
- **Verification:** Run `bash packaging/build-appimage.sh` twice and confirm `build/appimage-cache/` does not accumulate `AppDir-*` leftovers.

### Step 1.3 — Harden thread lifecycle and shutdown bounds
- **Why:** Unbounded `.join()` calls on exit can hang shutdown on stalled sockets; `player.track_thread` can be overwritten if two `loaded` events overlap.
- **Files:** `src/satip_desktop/__main__.py`, `src/satip_desktop/player.py`, `tests/test_playback.py`
- **Actions:**
  - [ ] Add bounded timeouts to `window.guide.worker.join(timeout=...)` and `window.backend_worker.join(timeout=...)` in `src/satip_desktop/__main__.py`.
  - [ ] Guard `self.track_thread` in `src/satip_desktop/player.py` (track active thread or avoid spawning/overwriting while an earlier track read is still alive, similar to `self.cache_thread`).
  - [ ] Add unit tests covering overlapping track reads and bounded shutdown.
- **Verification:** `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests/test_playback.py tests/test_startup_buffer.py -v`

---

## Phase 2: Reliability, Diagnostics and Portability (Pre-1.0 Stabilization)

### Step 2.1 — Dynamic loopback ports for the bundled backend
- **Why:** Hardcoded ports `19981`/`19982` cause startup failure whenever another process uses either port, even though the backend is strictly private and loopback-only.
- **Files:** `src/satip_desktop/local_backend.py`, `src/satip_desktop/__main__.py`, `tests/test_local_backend.py`
- **Actions:**
  - [ ] Try the default ports (`19981`/`19982`) first, and if occupied, pick free ephemeral loopback ports (`bind(("127.0.0.1", 0))`)—or allocate free ports directly on start.
  - [ ] Pass the chosen ports to `tvheadend`, `API`, and `playback()`.
  - [ ] Update error messages and `--check-backend` output accordingly.
  - [ ] Add unit tests verifying startup succeeds when `19981` or `19982` is already bound.
- **Verification:** `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests/test_local_backend.py -v`

### Step 2.2 — Add opt-in debug diagnostics
- **Why:** Tvheadend (`--nosyslog --nostderr`, `DEVNULL`) and mpv (`msg_level="all=no"`) currently suppress all runtime logs, making remote troubleshooting on other Linux distributions very difficult.
- **Files:** `src/satip_desktop/__main__.py`, `src/satip_desktop/local_backend.py`, `src/satip_desktop/player.py`, `src/satip_desktop/gui.py`
- **Actions:**
  - [ ] Add a `--debug` CLI flag (and/or `SATIP_DESKTOP_DEBUG=1` env var) that enables bounded ring-buffer logging for mpv warnings/errors and Tvheadend stderr, with credentials automatically redacted.
  - [ ] Add a **Copy Diagnostics** button in `AboutDialog` (app version, OS/session type X11 vs Wayland, Qt/mpv versions, OpenGL vendor/renderer, discovered tuner model/capabilities, and recent redacted error lines).
  - [ ] Add unit tests confirming credentials/passwords never appear in diagnostic output.
- **Verification:** Launch demo mode with `--debug` and verify diagnostic output contains renderer/player info and zero secrets.

### Step 2.3 — Bounded automatic playback recovery
- **Why:** Transient LAN/Wi-Fi or SAT-IP hiccups currently drop directly to an error page requiring a manual click on **Retry playback**.
- **Files:** `src/satip_desktop/player.py`, `src/satip_desktop/gui.py`, `tests/test_playback.py`, `tests/test_gui.py`
- **Actions:**
  - [ ] Implement bounded automatic retry (e.g., up to 3 attempts with 1s → 2s → 4s backoff) when live playback drops unexpectedly while not shutting down or switching channels.
  - [ ] Show a non-intrusive status/toast message (`"Reconnecting to channel (attempt 1 of 3)…"`) and allow immediate cancellation via channel switch, Preferences, or close.
  - [ ] Fall back to the existing error page and **Retry playback** button after retries are exhausted.
  - [ ] Add unit tests covering transient failure recovery, retry exhaustion, and cancellation during backoff.
- **Verification:** `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests/test_playback.py tests/test_gui.py -v`

### Step 2.4 — Reconcile SAT-IP discovery endpoints and manual URL validation
- **Why:** `core/discovery.py` restricts ports to `(80, 8080, 38400)` and rejects hostnames, while `discovery.py` only probes ports `38400` and `80`. Devices like Fritz!Box (port `49000`) or custom `minisatip` setups fail validation or discovery.
- **Files:** `src/satip_desktop/core/discovery.py`, `src/satip_desktop/discovery.py`, `src/satip_desktop/local_backend.py`, `tests/test_discovery.py`
- **Actions:**
  - [ ] Expand HTTP fallback probe list in `src/satip_desktop/discovery.py` to include common endpoints (e.g., `(8080, "/desc.xml")`, `(49000, "/satipdesc.xml")`) while keeping the overall scan deadline bounded.
  - [ ] Align `description_url()` in `core/discovery.py` with `source_url()` in `local_backend.py` so valid private-LAN custom ports (1–65535) are accepted for manual connection without relaxing SSRF/credential/redirect protections.
  - [ ] Add unit tests for Fritz!Box-style and custom-port description URLs.
- **Verification:** `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests/test_discovery.py -v`

### Step 2.5 — Pin APT snapshots and evaluate a broader compatibility baseline
- **Why:** `debian:13-slim` requires glibc 2.41+, excluding Ubuntu 24.04 LTS, Debian 12, and Linux Mint 22. Unpinned APT mirrors also cause silent build drift.
- **Files:** `packaging/Dockerfile`, `packaging/README.md`, `packaging/collect-sources.py`
- **Actions:**
  - [ ] Pin Debian APT repositories in `packaging/Dockerfile` to a specific `snapshot.debian.org` timestamp (documenting the update procedure in `packaging/README.md`).
  - [ ] Evaluate and select the portability strategy:
    - **Option A:** Move AppImage builder to an older glibc baseline (e.g., Debian 12 / glibc 2.36 or Ubuntu 22.04 / glibc 2.35) with bundled Python 3.12/3.13.
    - **Option B:** Add a **Flatpak** manifest (Freedesktop/KDE runtime) to deliver broad distro compatibility, native portal integration, and Flathub discoverability alongside the AppImage.
  - [ ] Test the resulting artifact on at least 2 additional target environments (e.g., Ubuntu 24.04 X11/Wayland, KDE Plasma, PipeWire) and record results against artifact checksums.
- **Verification:** `bash packaging/build-appimage.sh && bash validation/check-appimage.sh ...` plus clean-VM launch test on target distros.

---

## Phase 3: Codebase Cleanup and Maintainability

### Step 3.1 — Remove Raspberry Pi / USB-appliance leftovers from `core/`
- **Why:** `core/timeshift.py` and `core/rolling.py` still carry Pi-only `/run/satip-timeshift`, `/media/satip-timeshift`, and `USB` wording that `timeshift.py` patches around via string replacement (`desktop_notice()`).
- **Files:** `src/satip_desktop/core/timeshift.py`, `src/satip_desktop/core/rolling.py`, `src/satip_desktop/timeshift.py`, `tests/test_timeshift.py`
- **Actions:**
  - [ ] Remove unused Pi USB mount detection (`/run/satip-timeshift/storage.json`, `/media/satip-timeshift/buffer`, `/sys/dev/block` checks) from `core/timeshift.py`.
  - [ ] Replace `"USB ..."` notices and exceptions directly in `core/timeshift.py` and `core/rolling.py` with desktop local-storage wording, and remove `desktop_notice()` string-patching.
  - [ ] Clean remaining Pi-specific comments/docstrings.
- **Verification:** `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests/test_timeshift.py -v` and `validation/smoke_timeshift.py`.

### Step 3.2 — Decompose the largest modules
- **Why:** `gui.py` (1,226 LOC), `receiver_gui.py` (1,036 LOC), and `core/rolling.py` (1,155 LOC) are growing monolithic, which slows down feature additions and UI testing.
- **Files:** `src/satip_desktop/gui.py`, `src/satip_desktop/receiver_gui.py`, `src/satip_desktop/core/rolling.py`, `packaging/stage-source.py`
- **Actions:**
  - [ ] Extract `AboutDialog`, `ProgrammePopover`, `StatusPage`, `Fader`, and shortcuts dialog out of `gui.py` into `src/satip_desktop/dialogs.py` (or `ui_components.py`).
  - [ ] Extract Preferences pages (`LanguagesPage`, `TimeshiftPage`, `PreferenceGroup`) out of `receiver_gui.py` into `src/satip_desktop/preferences_pages.py`.
  - [ ] Split `core/rolling.py` into focused modules (e.g., TS/PTS utilities, disk/RAM retention, HTTP segment server).
  - [ ] Update `DESKTOP` / `SHARED` allowlists in `packaging/stage-source.py` whenever adding new modules.
- **Verification:** Full test suite + `python3 packaging/stage-source.py` test (`tests/test_packaging.py`).

### Step 3.3 — Expand linting and static type checking
- **Why:** `pyproject.toml` only enables `ruff` rules `["E9", "F"]`, missing common Python bug patterns and type mismatches.
- **Files:** `pyproject.toml`, `scripts/check.sh`, `.github/workflows/checks.yml`
- **Actions:**
  - [ ] Enable `ruff` rule sets `["E9", "F", "B", "UP"]` (and fix any flagged issues).
  - [ ] Add type annotations and `mypy` (or `pyright`) checks starting with `config.py`, `receiver.py`, `epg.py`, and `core/`.
- **Verification:** `bash scripts/check.sh` passes cleanly.

### Step 3.4 — Upgrade desktop integration (Portal Inhibit & MPRIS seeking)
- **Why:** GNOME/Wayland desktops prefer `org.freedesktop.portal.Inhibit`; MPRIS currently reports `CanSeek = False` and `Position = 0` even during time shifting.
- **Files:** `src/satip_desktop/desktop_services.py`, `tests/test_desktop_services.py`
- **Actions:**
  - [ ] Add `org.freedesktop.portal.Inhibit` support (with fallback to `org.freedesktop.ScreenSaver`).
  - [ ] Expose time-shift position/seek via MPRIS (`CanSeek`, `Position`, `Seek`) when local time shifting is active.
- **Verification:** `QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests/test_desktop_services.py -v` plus manual desktop check on GNOME/Wayland.

---

## Phase 4: High-Value Feature Enhancements (v0.2 Milestone)

### Step 4.1 — Multi-satellite support (using bundled DVB-S scan tables)
- **Why:** All `/usr/share/dvb/dvb-s` tables are already bundled in the AppImage, yet `core/astra.py` and `receiver.py` hardcode Astra 19.2°E.
- **Files:** `src/satip_desktop/core/astra.py` (generalize to `satellites.py`), `src/satip_desktop/receiver.py`, `src/satip_desktop/receiver_gui.py`, `tests/test_receiver.py`, `tests/test_receiver_gui.py`
- **Actions:**
  - [ ] Index available orbital positions from `/usr/share/dvb/dvb-s` (e.g., Astra 19.2°E, Hotbird 13.0°E, Astra 28.2°E, Astra 23.5°E, etc.) with sensible display names.
  - [ ] Add a satellite selector per DiSEqC input (1–4) in the Tuner setup page, defaulting to Astra 19.2°E for backwards compatibility.
  - [ ] Persist selected satellite per input in `source.json` and create/select the matching Tvheadend `dvb_network_dvbs`.
- **Verification:** Unit tests with multiple scan tables + physical scan check on Astra 19.2°E (and secondary satellite if available).

### Step 4.2 — On-the-fly audio track, multichannel & subtitle switching
- **Why:** Users cannot currently switch audio tracks (e.g., original vs. dubbed, Dolby 5.1 vs. stereo), enable DVB/teletext subtitles, or opt into accessibility tracks (audio description / hearing-impaired audio).
- **Files:** `src/satip_desktop/player.py`, `src/satip_desktop/playback.py`, `src/satip_desktop/core/audio.py`, `src/satip_desktop/gui.py`, `src/satip_desktop/config.py`
- **Actions:**
  - [ ] Emit available audio and subtitle tracks from `Player` on `file-loaded`.
  - [ ] Add a compact **Audio & Subtitles** menu/popover button to the control bar allowing runtime switching of `aid` and `sid` without retuning.
  - [ ] Add Preferences options for **Prefer surround sound (5.1)** (wiring the existing `multichannel` logic in `core/audio.py`) and **Include accessibility audio tracks**.
- **Verification:** Unit tests + multilingual fixture test with `validation/smoke_playback.py --audio-languages eng deu`.

### Step 4.3 — Optional hardware video decoding
- **Why:** Software decoding (`hwdec="no"`) increases CPU usage and battery drain on laptops for 1080i/1080p streams.
- **Files:** `src/satip_desktop/config.py`, `src/satip_desktop/player.py`, `src/satip_desktop/receiver_gui.py`, `tests/test_config.py`, `tests/test_playback.py`
- **Actions:**
  - [ ] Add a `hardware_decoding` preference (default `False` initially for maximum driver safety, or `auto-safe` after testing).
  - [ ] When enabled, configure libmpv with `hwdec="auto-safe"` and compatible OpenGL interop, with automatic fallback to software decode on render failure.
  - [ ] Expose the toggle in Preferences (under a new **Playback** page or **Time shifting / Playback**).
- **Verification:** Test VA-API playback and fallback on Intel/AMD/NVIDIA GPUs under Wayland and X11.

### Step 4.4 — Faster channel scanning
- **Why:** Sequential scanning with 60s timeouts and full-grid polling every second makes full scans slow.
- **Files:** `src/satip_desktop/receiver.py`, `tests/test_receiver.py`
- **Actions:**
  - [ ] Replace full `mpegts/mux/grid` polling inside the 1s wait loop with a targeted single-node query (`idnode/load` for the active mux UUID).
  - [ ] Add an optional **Quick scan** (major/known transponders first or user-selected frequency) alongside **Full scan**.
  - [ ] Investigate parallel scanning across multiple free frontends on multi-tuner SAT-IP servers (opt-in or automatic when idle).
- **Verification:** Unit tests + timed physical scan comparison before/after.

### Step 4.5 — Viewing UX polish: numeric zapping, last-channel jump, stream info overlay & backup/export
- **Why:** High-frequency daily-driver conveniences expected in any TV viewer.
- **Files:** `src/satip_desktop/gui.py`, `src/satip_desktop/player.py`, `src/satip_desktop/receiver.py`, `src/satip_desktop/config.py`
- **Actions:**
  - [ ] **Numeric channel entry:** Typing digits (`0`–`9`) while video has focus opens a brief number OSD and tunes the matching favourite after ~1.2s (or immediately on `Enter`).
  - [ ] **Last channel toggle:** `Backspace` (or `L`) switches back to the previously watched favourite.
  - [ ] **Stream & signal info overlay (`I` key):** Toggle a compact OSD showing video/audio codec, resolution, fps, bitrate, dropped frames (from mpv), and live tuner **Signal Strength / SNR** (from Tvheadend `status/inputs`).
  - [ ] **Export / Import favourites & settings:** Add JSON backup/restore buttons in Preferences → Channels so users can migrate or recover profiles easily.
- **Verification:** Unit tests in `tests/test_gui.py` + interactive demo verification.

---

## Phase 5: Major Capability Expansions (v0.3+ Roadmap)

### Step 5.1 — Full EPG Guide and programme descriptions
- **Files:** `src/satip_desktop/epg.py`, `src/satip_desktop/gui.py`, new `src/satip_desktop/guide_dialog.py`
- **Actions:**
  - [ ] Extend `epg.py` to capture programme `description` / `subtitle` / `genre` and a larger event window (e.g., 24–48 hours per favourite, within bounded cache limits).
  - [ ] Add a **TV Guide** window/drawer (`G` shortcut) showing multi-channel Now/Next/Later timelines, full programme synopses, and programme search with one-click tuning.

### Step 5.2 — One-click DVR recording and "Save Time-Shift Buffer"
- **Files:** `src/satip_desktop/core/rolling.py`, `src/satip_desktop/timeshift.py`, `src/satip_desktop/gui.py`, `src/satip_desktop/config.py`
- **Actions:**
  - [ ] Reuse the existing lossless FFmpeg MPEG-TS capture pipeline to record the current channel to a user-chosen folder (default `~/Videos/SAT-IP Desktop`) with sanitized channel + programme filenames.
  - [ ] Add **Record** toggle in the control bar (with recording indicator and duration) and an option to **Save buffered history** when pausing/rewinding.

### Step 5.3 — Mini-Player / Always-on-Top mode
- **Files:** `src/satip_desktop/gui.py`, `src/satip_desktop/config.py`
- **Actions:**
  - [ ] Add a compact **Mini-Player** mode (`P` shortcut) that hides the sidebar, switches to minimal hover controls, locks aspect ratio, and enables `WindowStaysOnTopHint` (where supported by the compositor).

### Step 5.4 — Support FTA Radio and HEVC / UHD channels
- **Files:** `src/satip_desktop/core/backend.py`, `src/satip_desktop/playback.py`, `src/satip_desktop/gui.py`, `src/satip_desktop/receiver_gui.py`
- **Actions:**
  - [ ] Relax H.264/MPEG-2 ≤1080p filtering to allow HEVC/UHD channels (ideally paired with Step 4.3 hardware decoding).
  - [ ] Support audio-only FTA radio services (displaying station name, EPG Now/Next, and audio controls instead of a blank video surface), with a TV/Radio filter toggle in Channels.

### Step 5.5 — DVB-C and DVB-T2 SAT-IP tuner support
- **Files:** `src/satip_desktop/receiver.py`, `src/satip_desktop/receiver_gui.py`, `src/satip_desktop/core/discovery.py`, `packaging/build-in-container.sh`
- **Actions:**
  - [ ] Bundle `/usr/share/dvb/dvb-c` and `/usr/share/dvb/dvb-t` scan tables alongside `dvb-s`.
  - [ ] Recognize `DVBC`/`DVBT`/`DVBT2` capabilities in `X_SATIPCAP` and `satip_frontend_dvbc`/`satip_frontend_dvbt` frontends in `receiver.py`.
  - [ ] Add cable/terrestrial region/table selection in setup (unlocking Fritz!Box Cable and multi-standard SAT-IP servers).

### Step 5.6 — Internationalization (i18n), Channel Logos (Picons) and Ecosystem
- **Actions:**
  - [ ] **i18n:** Wrap user-facing strings in Qt `tr()`, add translation tooling (`.ts`/`.qm`), and ship German + English translations first.
  - [ ] **Picons & Aspect/Crop:** Support optional user-supplied channel logos in the sidebar and MPRIS (`mpris:artUrl`), plus aspect-ratio/crop controls for 4:3 or letterboxed broadcasts.
  - [ ] **Distribution expansion:** Add Flatpak packaging, Linux ARM64 AppImage builds, and optional update-check / `.zsync` delta updates.
