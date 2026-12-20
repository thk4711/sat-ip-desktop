# Current architecture

SAT-IP Desktop is a Linux desktop application (targeting x86-64 and ARM64
AppImages plus Flatpak) built with Python, PySide6/Qt Widgets, libmpv and an
owned, bundled Tvheadend backend. All Python helpers live inside this repository;
no root helpers or system Tvheadend service are required.

## Reception and ownership

Satellite → network SAT-IP tuner → bundled Tvheadend → loopback HTTP MPEG-TS
→ libmpv → Qt OpenGL video and desktop audio.

`local_backend.py` owns the private backend profile, separate random admin and
playback credentials, child process and profile lock. Administration/playback
bind to loopback ports 19981/19982. Port/profile conflicts are refused without
stopping unrelated processes. `backend_guardian.py` releases only the owned
child when its parent pipe closes. There is no external-backend fallback.

`receiver.py` and `core/satellites.py` handle tuner selection, multi-satellite
DVB-S/S2 multiplex preparation across DiSEqC inputs 1–4, targeted `idnode/load`
scanning (Full, Quick and opt-in multi-frontend parallel modes) and ordered
favourites through the internal API. Scan recovery uses a single- or multi-node
rollback journal; cancellation waits for the current bounded request. Existing channel
mappings are not deleted. Failed preparation can leave the app-owned frontend
disabled until setup is retried. There is no general reservation against other
clients using the physical tuner.

Discovery first uses backend SSDP. `discovery.py` adds cancellable HTTP probing
of at most 254 addresses on directly attached private IPv4 subnets of /24 or
smaller, excluding local addresses, at common description endpoints.
This reads metadata, not TV streams. Other networks/endpoints need an explicit URL.

## Player and interface

`player.py` owns playback state, channel generations, audio/subtitle track
discovery and live switching, playback telemetry, a 15-second tune deadline,
bounded automatic playback recovery and asynchronous libmpv commands. Stale
results are ignored after channel changes. Live startup waits for approximately
one second of selected-stream buffering; at most one native cache read runs off
the GUI thread. `video.py` uses the libmpv OpenGL render API, falling back
automatically to software decoding if opt-in `auto-safe` hardware decoding fails
to initialize. Rendering and context destruction occur on the GUI thread,
followed by asynchronous player termination. Software decoding, stereo and
deinterlacing are defaults.

`gui.py` contains viewing controls, searchable favourites, numeric zapping,
last-channel switching, programme presentation and window-state persistence,
with secondary dialogs, popovers, stream/signal info overlay, status page and
fader helpers in `dialogs.py` and the modeless multi-channel TV Guide window
in `guide_dialog.py`. `receiver_gui.py` shares a modeless Preferences shell
with gated first-run setup, using reusable preference groups and independent
local pages (Languages, Playback, Time shifting, Logos) in
`preferences_pages.py`, optional station logo download/lookup in `logos.py`,
and credential-free JSON backup/restore in `backup.py`.
Backend operations run outside the GUI thread. Disruptive operations require
confirmation; local preference saves do not stop live/paused playback.
Favourite saves preserve the current channel when possible. `widgets.py`
supplies rows, drag feedback, the seek bar and bundled symbolic icons;
`appearance.py` supplies light/dark styling. `i18n.py` loads bundled Qt
`.qm` catalogs (English and German, managed via `scripts/translations.py`)
alongside Qt's `qtbase` translations, respecting `SATIP_DESKTOP_LANGUAGE`,
`--language`, `Preferences.ui_language` and the desktop locale. `updates.py`
provides strictly on-demand, HTTPS-only release checks with `.zsync` delta
discovery (never called automatically on startup).

`desktop_services.py` provides best-effort MPRIS and screen inhibition.
Inhibition prefers `org.freedesktop.portal.Inhibit` with automatic fallback to
`org.freedesktop.ScreenSaver`; requests are asynchronous with timeout/backoff
and are released on pause, error and exit. MPRIS supplies media actions,
metadata, volume, fullscreen, and time-shift position/seeking when local time
shifting is active. Offscreen sessions disable services.

## Programme data and history

`epg.py` shares a persistent cache between the TV Guide, programme line,
Now/Next popover and channel panel. Queries are asynchronous/read-only and do
not tune extra channels. Limits are 8 MiB, 500 channels and 96 events per
channel across a 48-hour horizon, retaining sanitized subtitles, descriptions and
DVB genre codes. Invalid or expired data is ignored; valid schedules survive
temporary backend failures.
Cache write failure does not stop playback. Unvisited channels may lack EPG.
Buffered viewing displays live programme information, not buffered-picture EPG.

`timeshift.py` adapts capture/playback policy to libmpv on one async worker loop.
`timeshift_storage.py` supplies private disk history and verified tmpfs storage;
`timeshift_worker.py` starts workers through exec, not fork in the Qt process.
`core/ts_utils.py`, `core/capture.py` and `core/rolling.py` provide TS/PTS
utilities, stream-copy capture, retention and continuous loopback readers.

Live viewing uses a roughly 20-second, 64 MiB RAM prebuffer. Disk capture begins
only on Pause and continues after Resume until LIVE. History defaults to 4 GiB
(configurable 1–64 GiB), reserves 1 GiB free and has a segment-count cap. LIVE,
channel changes, approved disruptive setup and shutdown discard history. Unknown
files are preserved. Storage/capture failures fall back to live with a notice,
without repeated timed retuning. History is not permanent recording.
Linux prebuffer storage requires writable tmpfs with at least 128 MiB free and
has no disk fallback. Time-shift policy uses the injected desktop local storage
adapter. Native capture checks are Linux-specific.

## Data and security boundaries

| Data | Default location |
|---|---|
| Preferences | `~/.config/satip-desktop/preferences.json` |
| Backend, credentials, tuner, channels, EPG | `~/.local/share/satip-desktop/backend` |
| Disk history | `~/.cache/satip-desktop/timeshift` |
| Optional TV station logos | `~/.cache/satip-desktop/logos` |
| RAM history | Private tmpfs under `$XDG_RUNTIME_DIR` or `/dev/shm` |

XDG variables override these locations. `--preferences` overrides only
preferences, not backend/cache isolation. Data remains outside the AppImage.
JSON writes are private/atomic; a failed preference load blocks further writes
to that path for the session, including at exit. Repair/move the file before
relaunching. Credentials use private files, not OS-keyring encryption.
The custom libmpv stream protocol keeps credentials out of player URLs/options.
Redirects/environment proxies are disabled. Generic playback transport requires
acknowledgement for remote plain HTTP and validates HTTPS certificates, and
normal reception uses only the owned loopback backend. Logs may contain requests.

## Support and build limits

Support is free-to-air DVB-S/S2 HD/SD H.264/MPEG-2 television across the bundled
satellite tables with selectable languages, optional surround/accessibility audio
and DVB/teletext subtitles; radio, encrypted services and UHD/HEVC are excluded.
The maintainer reports successful AppImage acceptance on Debian 14/Wayland with
a Digibit Twin receiver. Wider distributions, other receivers, macOS/Windows and
ARM64/Flatpak artifacts are not physically qualified; retest the final release
artifact before publishing.
Only the AppImage and Flatpak supply native dependencies and the bundled backend;
Python wheels need host libraries.
Packaging pins container base images, the Debian `snapshot.debian.org` APT
timestamp, CPython 3.13, Tvheadend, wheel hashes and upstream source archives,
and verifies dependency source/licence assets; byte-identical reproducibility is
not established, and binary distribution requires the maintainer review in
[third-party licensing](../THIRD_PARTY.md).
See [packaging](../packaging/README.md) and [validation](../validation/README.md).
