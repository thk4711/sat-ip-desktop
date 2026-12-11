# Current architecture

SAT-IP Desktop is a Linux x86-64 development application using Python,
PySide6/Qt Widgets, libmpv and an owned, bundled Tvheadend backend.
The repository includes all Python helpers; no appliance checkout, root helpers
or system Tvheadend service are required.

## Reception and ownership

Satellite → network SAT-IP tuner → bundled Tvheadend → loopback HTTP MPEG-TS
→ libmpv → Qt OpenGL video and desktop audio.

`local_backend.py` owns the private backend profile, separate random admin and
playback credentials, child process and profile lock. Administration/playback
bind to loopback ports 19981/19982. Port/profile conflicts are refused without
stopping unrelated processes. `backend_guardian.py` releases only the owned
child when its parent pipe closes. There is no external-backend fallback.

`receiver.py` handles tuner selection, Astra multiplex preparation, scanning and
ordered favourites through the internal API. Scan recovery uses a rollback
journal; cancellation waits for the current bounded request. Existing channel
mappings are not deleted. Failed preparation can leave the app-owned frontend
disabled until setup is retried. There is no general reservation against other
clients using the physical tuner.

Discovery first uses backend SSDP. `discovery.py` adds cancellable HTTP probing
of at most 254 addresses on directly attached private IPv4 subnets of /24 or
smaller, excluding local addresses, at two conventional description endpoints.
This reads metadata, not TV streams. Other networks/endpoints need an explicit URL.

## Player and interface

`player.py` owns playback state, channel generations, audio selection, a
15-second tune deadline and asynchronous libmpv commands. Stale results are
ignored after channel changes. Live startup waits for approximately one second
of selected-stream buffering; at most one native cache read runs off the GUI
thread. `video.py` uses the libmpv OpenGL render API rather than an X11 window ID.
Rendering/context destruction occur on the GUI thread, followed by asynchronous
player termination. Software decoding, stereo and deinterlacing are defaults.

`gui.py` contains viewing controls, searchable favourites, status/error states,
programme presentation and window-state persistence. `receiver_gui.py` shares
a page shell between gated first-run setup and Preferences. Backend operations
run outside the GUI thread. Disruptive operations require confirmation; local
preference saves do not stop live/paused playback. Favourite saves preserve the
current channel when possible. `widgets.py` supplies rows, drag feedback, the
seek bar and bundled symbolic icons; `appearance.py` supplies light/dark styling.

`desktop_services.py` provides best-effort MPRIS and screen inhibition. ScreenSaver
D-Bus requests are asynchronous with timeout/backoff and are released on pause,
error and exit. Portal Inhibit is not used. MPRIS supplies media actions, metadata,
volume and fullscreen, but not seeking. Offscreen sessions disable services.

## Programme data and history

`epg.py` shares a persistent cache between the programme line, Now/Next popover
and channel panel. Queries are asynchronous/read-only and do not tune extra
channels. Limits are 4 MiB, 500 channels and eight events per channel. Invalid
or expired data is ignored; valid schedules survive temporary backend failures.
Cache write failure does not stop playback. Unvisited channels may lack EPG.
Buffered viewing displays live programme information, not buffered-picture EPG.

`timeshift.py` adapts capture/playback policy to libmpv on one async worker loop.
`timeshift_storage.py` supplies private disk history and verified tmpfs storage;
`timeshift_worker.py` starts workers through exec, not fork in the Qt process.
`core/rolling.py` provides stream-copy capture, retention and continuous readers.

Live viewing uses a roughly 20-second, 64 MiB RAM prebuffer. Disk capture begins
only on Pause and continues after Resume until LIVE. History defaults to 4 GiB
(configurable 1–64 GiB), reserves 1 GiB free and has a segment-count cap. LIVE,
channel changes, approved disruptive setup and shutdown discard history. Unknown
files are preserved. Storage/capture failures fall back to live with a notice,
without repeated timed retuning. History is not permanent recording.
Linux prebuffer storage requires writable tmpfs with at least 128 MiB free and
has no disk fallback. Shared policy retains default USB paths, but desktop
playback always injects its local storage adapter. Native capture checks are
Linux-specific.

## Data and security boundaries

| Data | Default location |
|---|---|
| Preferences | `~/.config/satip-desktop/preferences.json` |
| Backend, credentials, tuner, channels, EPG | `~/.local/share/satip-desktop/backend` |
| Disk history | `~/.cache/satip-desktop/timeshift` |
| RAM history | Private tmpfs under `$XDG_RUNTIME_DIR` or `/dev/shm` |

XDG variables override these locations. `--preferences` overrides only
preferences, not backend/cache isolation. Data remains outside the AppImage.
JSON writes are private/atomic; a failed preference load blocks further writes
to that path for the session, including at exit. Repair/move the file before
relaunching. Credentials use private files, not OS-keyring encryption.
The custom libmpv stream protocol keeps credentials out of player URLs/options.
Redirects/environment proxies are disabled. Generic playback transport requires
acknowledgement for remote plain HTTP and validates HTTPS certificates, but
normal reception uses only the owned loopback backend. Logs may contain requests.

## Support and build limits

Support is Astra free-to-air HD/SD H.264/MPEG-2 television with supported normal
audio in selectable languages; radio, encrypted services and UHD/HEVC are excluded.
The maintainer reports successful AppImage acceptance on Debian 14/Wayland with
a Digibit Twin receiver. Wider distributions and other receivers, macOS/Windows
and other architectures are not qualified; retest the final release artifact.
Only the AppImage supplies native dependencies/backend; wheels need host libraries.
Packaging records hashes/inventories/checksums, but the APT repository snapshot
is not pinned and byte-identical reproducibility is not established. The build
collects and verifies dependency source/licence assets; distribution still
requires the maintainer review in [third-party licensing](../THIRD_PARTY.md).
See [packaging](../packaging/README.md) and [validation](../validation/README.md).
