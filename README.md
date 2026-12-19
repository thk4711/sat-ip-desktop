# SAT-IP Desktop for Linux

Watch live satellite TV on your Linux computer using a SAT-IP tuner on your
network. The AppImage includes everything needed for TV setup and playback.

**Status: initial prerelease.** Tested by the maintainer on **Debian 14, native
Wayland, with a Digibit Twin SAT-IP receiver**; other configurations are not yet
qualified (see [validation](validation/README.md)). Requires **Linux x86-64**
with **glibc 2.36 or newer** (Debian 12 baseline) and a working desktop
graphics/audio stack. Reception supports free-to-air DVB-S/S2 HD/SD channels
across the bundled satellite scan tables (defaulting to Astra 19.2°E, with
per-DiSEqC-input satellite selection) in any audio language.
Scan first, choose one or more discovered audio languages (or all languages),
then arrange your favourites.

## Launch the AppImage

For a published release, download the AppImage and `SHA256SUMS` from GitHub
Releases into the same directory, then run:

```sh
sha256sum --ignore-missing -c SHA256SUMS
chmod +x SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage
./SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage
```

The other assets contain dependency licences and corresponding sources; keep
them available alongside the binary when redistributing it.

The build command produces this artifact:

`dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage`

If your file manager asks, allow the file to run as a program, then open it.
From a terminal:


```sh
dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage
```

If FUSE is unavailable, add `--appimage-extract-and-run` when launching.
See [packaging](packaging/README.md) for build instructions and
[validation](validation/README.md) for the tested environments.

Normal startup filters only the known Qt duplicate portal-registration warning.
Portal integration remains enabled, and other warnings/errors remain visible.
For unfiltered Qt diagnostics, launch with `SATIP_DESKTOP_VERBOSE_QT=1`:

```sh
SATIP_DESKTOP_VERBOSE_QT=1 dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage
```

### Application icon and desktop launcher

The app includes its own TV icon for the window and X11 taskbar. For an
application-menu launcher and reliable Wayland taskbar matching, optionally run:

```sh
dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage --install-desktop-entry
```

Add `--appimage-extract-and-run` before `--install-desktop-entry` if FUSE is
unavailable. This command does not start TV or connect to a tuner. It installs
only a launcher and icon under `$XDG_DATA_HOME` (normally `~/.local/share`),
without sudo. It never replaces a differing existing launcher or icon.
Launch **SAT-IP Desktop** from your application menu, then pin it if desired.
Desktop icon updates may require reopening the app or signing in again.

Keep the AppImage at the same path after installing the launcher. If you move
it, edit the launcher's `Exec` path or remove only the generated
`~/.local/share/applications/satip-desktop.desktop` and run the command again.
To uninstall integration, remove that launcher and
`~/.local/share/icons/hicolor/scalable/apps/satip-desktop.svg` (adjust for a
custom `$XDG_DATA_HOME`). Preferences and channel data are unaffected.

## First-time TV setup


**Set Up TV** opens automatically on first launch. Complete each step before
continuing; Back keeps your draft choices.

1. **Tuner:** choose **Search** to find SAT-IP receivers on your network, then
   select the satellite tuner, DiSEqC input (1–4) and satellite orbital position
   (defaulting to Astra 19.2°E; each input remembers its own satellite). When
   several receivers are found, select one and connect. **Manual connection**
   accepts a full device-description address, such as
   `http://192.168.1.20:38400/description.xml`.
2. **Search channels:** choose **Full search** or **Quick search** (major
   frequencies), optionally enable **Use additional tuners** on multi-tuner
   SAT-IP receivers, and choose **Search**. The progress bar, live channel
   count and channel names show the search advancing. **Stop Search** keeps
   partial results, but setup requires a completed search before continuing.
3. **Languages:** choose one or more audio languages, or **All languages**.
   The arrow icons order playback preferences, first choice at the top.
   Multilingual channels appear once, and **Unknown / unspecified** covers
   missing language tags. **Continue** saves these preferences.
4. **Pick favourites:** use **Add** in Available channels. Drag favourites by
   their handles, or select a favourite and press **Alt+↑/↓** to reorder it.
   Each card shows its viewing number, name and remove button. Dragging keeps
   the animated **Drop here** gap; Escape cancels the move. **Continue** saves
   your lineup and starts TV. Closing asks before discarding unsaved choices.

The selected tuner, per-input satellites, audio languages, playback options and
favourite order are remembered across restarts. Reopening **Preferences** from
the main menu opens your saved favourites when available. Its pages are
**Tuner**, **Channels**, **Languages**, **Playback**, **Time shifting** and
**Logos**.
Use **Export…** and **Import…** on **Channels** to back up or restore your
favourites and portable settings as credential-free JSON.
The main action stays at the bottom right. **Search** discovers tuners;
**Save and Close** applies favourites and closes Preferences. **Save** on
Languages, Playback or Time shifting applies that page without closing
Preferences. **Playback** offers optional hardware video decoding
(`auto-safe` with automatic software fallback), surround sound (5.1) preference
and accessibility audio track inclusion.
Local history settings do not require another channel search.
Searching again keeps existing favourites and adds new discoveries to available
channels. Your viewing list changes only when you choose **Save**.
Changing languages filters the saved scan catalogue without another search and
never removes existing favourites. Language settings are saved independently of
favourites; saving does not interrupt playback or discard time-shift history.
New playback preferences apply on the next channel change or restart.
Older profiles retain German as their default preference. Their old scan catalogue
contains only German-audio channels; search again to discover the other languages.
After saving, the previously selected channel is retained if it is still a
favourite; otherwise the first favourite is selected.

## Watching TV

TV starts automatically on your last selected favourite once the tuner is ready.
On first launch, complete TV setup and save favourites to start watching.
There are no separate Watch/Stop controls. If live playback drops unexpectedly,
the app automatically retries up to three times with bounded backoff before
showing the contextual **Retry playback** button; switching channels, opening
Preferences or closing cancels reconnection immediately.

Live TV startup waits for approximately one second of buffered media after
selecting audio. This adds a small startup delay to reduce interruptions just
after switching channels; the window remains responsive while buffering.

Choose saved channels from the searchable side panel (**F9**, or **Ctrl+F** to
search). Each row shows the viewing number, channel and current programme.
Long names are shortened without changing your selection.

The bottom bar has **Pause/Resume**, **Back/Forward 30 seconds**, **Tracks**
(on-the-fly audio track and DVB/teletext subtitle switching), **Mute/Unmute**,
a volume slider, **Fullscreen** and the main menu. Time shifting adds a seek
bar, a behind-live label and the **LIVE** button. Below 640 px the volume slider
is hidden. Fullscreen floats the same controls over the video; mouse movement
reveals them, and they hide after three seconds of inactivity. The bundled
GNOME symbolic icons follow the desktop palette and do not require an icon theme.

Open **Preferences** from the main menu, or press **Ctrl+,**.

Preferences can be opened while watching, including when paused.
Opening or cancelling Preferences does not reload TV or discard the buffer.
Editing and saving favourites preserves playback when the current channel remains
in the lineup. Connecting to a tuner, changing the satellite input or searching
for channels asks before stopping TV and discarding history. After an approved
operation, closing Preferences resumes live TV; failed tuner setup is reported rather
than pretending playback can resume safely.

A single line below the picture shows the current programme title and scheduled
start/end times in your desktop's local timezone. Hover anywhere on the line
for the next programme and its times. Broadcast EPG may take a minute or more
after tuning; absent data is labelled unavailable. Information refreshes without
interrupting playback and rolls over when the next programme starts. Fullscreen
hides this line together with the controls.

Channel and programme information stays in the compact playback controls;
clicking the video or switching channels does not show a separate banner in
windowed or fullscreen mode. Move the pointer in fullscreen to reveal the
controls. In fullscreen, volume changes and time-shift actions also reveal the
floating controls instead of drawing separate panels over the video.
Double-click the video with the left mouse button to enter or leave fullscreen.
This does not reload the picture or retune the channel.

### Local time shifting

Time shifting is enabled by default and uses your computer's local storage;
no USB drive, formatting or administrator permissions are needed. Open
**Preferences** from the main menu, then **Time shifting** while watching, where you can disable it or
change the history limit from **1 to 64 GiB**. The default is **4 GiB**.
Choose **Save** to apply your preferences without closing
Preferences. Saving does not interrupt the current programme: changes apply on the next
channel change or app restart. Closing asks before discarding unsaved changes.

- **Pause / Resume** freezes the current picture, then continues from that point.
- **Back / Forward 30 seconds** seeks within retained history. Seeking while
  paused shows the selected frame without resuming playback.
- **LIVE** stops disk capture, clears history and resumes live TV.

Live viewing keeps a short RAM-only prebuffer (approximately 20 seconds, bounded
to 64 MiB). **Programme data is written to disk only after Pause.** Resume keeps
capturing until you return to live. Reader transitions do not retune the source
or transcode the programme. First resume or an uncached seek may briefly change
the local reader; if the buffer is still building, wait and retry.

History lives in `$XDG_CACHE_HOME/satip-desktop/timeshift`, normally
`~/.cache/satip-desktop/timeshift`, outside the AppImage. A rolling limit removes
oldest segments, reserves at least 1 GiB free disk space and caps the segment
count (roughly 2.3 hours at two-second segments). Available minutes depend on
bitrate and free space, not just the selected limit. If a paused position expires,
it moves to the oldest retained picture and stays paused.

The controls show delay and retained history; in fullscreen the floating
controls appear on pause, seek or LIVE and stay visible while paused. Programme information is labelled
**Live programme information** while paused/delayed: it describes the current
broadcast, not the buffered picture.

History is temporary, not a recording: LIVE, channel changes, approved tuner/search
operations and closing discard it. Capture/storage failures show a notice and fall back
to live TV without repeated timed retunes. Restart playback after correcting
an unavailable buffer. Unfamiliar files are not removed during cleanup.
If Pause is unavailable, a persistent message in the playback controls explains
why. An existing application cache parent may have normal/shared permissions;
the dedicated history folder is still private (0700), without changing other
cache files or their permissions.

The prebuffer requires verified writable tmpfs with at least 128 MiB free,
using `$XDG_RUNTIME_DIR` or `/dev/shm`; there is no disk fallback for it.
The AppImage bundles FFmpeg. Checkout users need an installed FFmpeg executable.
The synthetic checks exercise local buffering and playback, not physical
SAT-IP picture/sound or a qualified public release.

### Programme information and appearance

Received EPG schedules (up to 48 hours per favourite, including programme
subtitles, descriptions and DVB genres) are saved in the private desktop backend
data folder as **epg-cache.json** and restored after an app restart. The TV
Guide, Now/Next popover, side panel and programme line all share that cache.
Valid cached information remains visible through temporary backend failures;
expired programmes are not shown as current. Metadata refreshes in the
background without tuning extra channels. Unvisited channels may have no EPG
until broadcast data is received.

Click the programme line for a Now/Next popover with a short synopsis, or press
**G** (or click the **TV Guide** button in the control bar or main menu) to open
the multi-channel **TV Guide** window with horizontal Now/Next/Later timelines,
full programme descriptions, genre filtering, programme search and one-click
tuning. Optional TV station logos for the sidebar channel list and TV Guide can
be downloaded on demand from **Preferences → Logos** (stored in
`$XDG_CACHE_HOME/satip-desktop/logos`, with light and dark theme variants and
no automatic background downloads).

The application follows the desktop's light/dark preference, including changes
while running, and uses the desktop font settings when available. The interface
ships with English and German translations (`Preferences → Languages → Interface language`,
`--language en|de|system`, or `SATIP_DESKTOP_LANGUAGE`), defaulting to your desktop
locale. Window size, maximized state and sidebar visibility are remembered;
position is restored only on X11, not Wayland. Tab reveals and focuses
fullscreen controls. An on-demand **Check for Updates** button in **About SAT-IP Desktop**
(or `--check-updates`) checks the configured HTTPS release feed and reports
`.zsync` delta update URLs when available; no automatic background checks run.

On a supported session bus, best-effort MPRIS supplies desktop media controls,
channel/programme metadata, volume, fullscreen and time-shift seeking while local
time shifting is active. The app requests screen-blank inhibition through the
XDG Desktop Portal (`org.freedesktop.portal.Inhibit`), falling back to the
ScreenSaver D-Bus service while playing, and releases it on pause, error and
exit. If neither service is available, TV continues without inhibition. Services
are disabled in offscreen tests.

### If your tuner is unavailable

Your saved tuner remains visible in **Preferences → Tuner**. Check that it is powered on
and connected to the same network, then choose **Retry connection**. If its
address has changed, the app tries to find the same receiver again. **Search**
also lets you choose a different receiver. Manual connection is
available for networks where automatic discovery does not work.

A search that finds no channels should be retried after checking the satellite
input and the tuner's satellite connection. A cancelled search can be started
again from **Preferences → Channels**.

## Developer documentation

See [current architecture](doc/architecture.md), [packaging](packaging/README.md)
and [validation procedures and limits](validation/README.md). Older artifacts
in other `dist/` directories may not match this checkout; compare source manifests
before attributing packaged results to the current source.

## Build the standalone AppImage

On Linux x86-64 with Python 3 and an accessible Linux/amd64 Docker daemon, run
from the repository root:

```sh
bash packaging/build-appimage.sh
(cd dist/appimage && sha256sum -c SHA256SUMS)
```

Docker supplies the compiler and TV backend; no host installation of them is
needed. Output is `dist/appimage/SAT-IP-Desktop-0.1.0-rc1-x86_64.AppImage`
alongside its `.AppImage.zsync` delta file. For Linux ARM64 (`aarch64`) AppImages
or Flatpak bundles:

```sh
bash packaging/build-appimage.sh --arch aarch64
bash packaging/build-flatpak.sh
```

To preserve earlier builds, supply a separate output directory:

```sh
bash packaging/build-appimage.sh /absolute/path/to/output
```

See [the build guide](packaging/README.md#build) for prerequisites, options,
troubleshooting, CI and verification. Building on a different host through Docker
does not change the artifact's runtime requirement (glibc 2.36+ on x86-64, glibc 2.41+ on ARM64).

## Run from a checkout

Use Linux x86-64 with Python 3.13+, a working desktop OpenGL driver and libmpv
with the render API. On Debian-like systems the native library is typically
provided by `libmpv2`; the package name varies by distribution. The AppImage bundles its fonts.

From this repository's root, create a virtual environment:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/satip-desktop
```

Alternatively, `bash scripts/setup.sh` creates the environment and
installs this project. This does not install system libraries or run sudo.
Check native dependencies with `.venv/bin/satip-desktop --check-runtime`.
On Debian/Ubuntu, a developer machine typically needs `libmpv2`,
and `libxcb-cursor0` (for Qt X11). Install system packages
through your distribution's package manager for source development only; the
AppImage supplies these application dependencies.

All required playback, audio and discovery helpers are included under
`src/satip_desktop/core/`. This repository does not depend on the Raspberry Pi
project or its Python packages. The wheel includes these helpers, but still needs
native libraries; only the AppImage bundles the application runtime and backend.

TV reception uses only the AppImage’s bundled backend. A checkout without bundled
resources can run the demo and tests, but cannot fall back to an external
Tvheadend server. For checkout testing with an extracted AppDir, set
`SATIP_APPDIR=/absolute/path/to/AppDir` so the app can find the bundled backend,
scan tables and fonts. Never point this at a Pi installation or a host backend.
Existing preferences are retained; old remote connection details are not used
for normal TV playback.

## Test picture and sound without a tuner

Install `ffmpeg` on the development machine, then create a synthetic 60-second
MPEG-2 transport stream (the script refuses to overwrite an existing file):

```sh
bash scripts/make-demo.sh /tmp/satip-desktop-demo.ts
.venv/bin/satip-desktop --demo-file /tmp/satip-desktop-demo.ts
```

Run this in a normal desktop terminal, **without** `QT_QPA_PLATFORM=offscreen`.
You should see a moving test pattern and hear a 440 Hz test tone. Volume, mute,
resize and fullscreen use the real player. The demo opens only a temporary
loopback file server, never a SAT-IP tuner or Tvheadend. Demo settings are not
saved over the user's normal connection preferences. Playback ends at EOF;
restart the demo to replay. This is synthetic functionality testing, not broadcast
reception or picture-quality qualification.

For an automatically closing, **muted** native smoke test:

```sh
.venv/bin/python validation/smoke_playback.py /tmp/satip-desktop-demo.ts
```

It checks advancing playback time, media policy and resize/fullscreen/shutdown
through actual Qt/libmpv. This smoke test still needs a working display/OpenGL
session and does not establish audible sound or native Wayland support.

### Keyboard controls

Click the video area to give it keyboard focus.

| Key | Action |
|---|---|
| F / F11 | Toggle fullscreen |
| Esc | Close the fullscreen channel panel first, otherwise leave fullscreen |
| Left / Right | Adjust volume by 5 percentage points |
| M | Toggle mute |
| Up / Down | Previous/next saved channel (bundled receiver) |
| 0–9 (Enter / Esc) | Jump directly to a favourite channel number |
| Backspace / L | Switch back to the previously watched channel |
| Space / Pause / multimedia Play/Pause | Pause/resume time shifting |
| Page Up / Page Down | Back/forward 30 seconds in retained history |
| Home | Return to live and discard history |
| F9 | Show or hide the channel side panel |
| G | Show or hide the TV Guide |
| I | Toggle the stream and tuner signal info overlay |
| Ctrl+F | Search channels (or programmes in the TV Guide) |
| Ctrl+, | Open Preferences |
| Ctrl+? | Show keyboard shortcuts |
| Ctrl+Q / Ctrl+W | Quit |
| Tab | Reveal/focus fullscreen controls |
| Alt+Up / Alt+Down | Reorder the selected favourite in Preferences/setup |

Unmodified playback shortcuts require focus in the active video window.
MPRIS media commands are separate desktop integration. Setup fields and focused
desktop controls keep native key handling. Fullscreen controls hide automatically;
errors appear as toasts over the video or a centred error page.

Preferences default to `$XDG_CONFIG_HOME/satip-desktop/preferences.json`
(`~/.config` when unset). macOS and Windows user-path conventions are also
implemented, but application support on those platforms is not established.
Use `--preferences /absolute/path/preferences.json` to isolate preferences only.
Use temporary XDG data/cache directories as well to isolate backend/history.
These files remain outside the artifact when replacing an AppImage.
Malformed existing preferences are reported; all writes to that file are blocked
for the session, including settings saves and exit. Close the app, back up the
file, and repair it or move it aside before relaunching.

## Tests

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
```

These tests use fakes and temporary files; they do not connect to a tuner, start
Tvheadend or prove picture/audio quality. Follow the separate
[physical acceptance checklist](validation/README.md).
This repository's GitHub checks workflow runs `scripts/check.sh` and synthetic
Qt/libmpv playback. No Raspberry Pi checkout or appliance packages are required.

## Support and distribution limits

The maintainer reports successful AppImage testing with a Digibit Twin on
Debian 14/Wayland. The wider distribution/receiver matrix is not qualified,
and the final release artifact still needs a regression check. Radio, UHD/HEVC and encrypted channels
are excluded. OS credential-store integration is not implemented.
macOS/Windows and non-x86-64 builds are not qualified.
Debian APT repositories are pinned to a `snapshot.debian.org` timestamp,
though byte-identical reproducibility is not established. The build now collects dependency source/licence assets
and verifies their integrity; the maintainer must review redistribution terms
and source/build coverage before publishing a binary.

Original code uses the [MIT licence](LICENSE); bundled dependencies retain their
own licences. See [third-party licensing](THIRD_PARTY.md), packaging and
validation for requirements and limits.

## Preparing a GitHub release

See [the release procedure](packaging/README.md#github-release). Ordinary pushes
run checks but do not upload binaries. The manually dispatched release workflow
builds a clean version tag, verifies the licence/source assets, runs isolated
playback checks, and creates only a draft prerelease after explicit licence
review acknowledgement.
