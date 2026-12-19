# SAT-IP Desktop — initial prerelease

Live free-to-air satellite TV through a network SAT-IP receiver, with native Qt
setup, channel favourites, multilingual audio selection, programme information
and local time shifting.

## Tested configuration

The maintainer reports that the AppImage passed all their tests on **Debian 14,
native Wayland, with a commercial Digibit Twin SAT-IP receiver**. This is
user-reported acceptance of an earlier development artifact, not an independent
test of this release build. Retest the final release AppImage before publishing
the draft. Other distributions, graphics stacks and receivers remain unqualified.

## Requirements and installation

- Linux x86-64, glibc 2.36 or newer, working desktop graphics/audio and a
  network-connected SAT-IP tuner; supported Astra 19.2°E free-to-air HD/SD TV.
- Download the AppImage and `SHA256SUMS`. Verify with `sha256sum --ignore-missing
  -c SHA256SUMS`, make the AppImage executable with `chmod +x`, then launch it.
- If FUSE is unavailable, pass `--appimage-extract-and-run`.
- Optional: pass `--install-desktop-entry` to install a per-user launcher; keep
  the AppImage at that path afterwards.
- Preferences and channel data remain outside the AppImage. Close the app
  before replacing the file; existing settings are retained.

## Limitations

This is a prerelease. Radio, UHD/HEVC, encrypted channels, macOS/Windows and
other CPU architectures are not supported/qualified. The build uses a Debian 12
baseline (glibc 2.36); building with Docker does not change its glibc runtime requirement.
Byte-identical reproducibility and a broad desktop compatibility matrix are
not established. See the repository README and validation guide for details.

## Licences and source

Original code is MIT-licensed; bundled dependencies retain their own terms,
including GPL/LGPL. Download the licence and both source archives supplied with
this release. See `THIRD_PARTY.md` and `dependency-sources.json` for notices,
source identities and rebuilding/replacement instructions.
