# SAT-IP Desktop 0.1.0

Live free-to-air DVB-S/S2 satellite TV through a network SAT-IP receiver, with
native Qt setup, multi-satellite support, channel favourites, multilingual audio
and subtitle switching, a 48-hour TV Guide, optional hardware video decoding,
local RAM-first time shifting, optional station logos, credential-free backup
and restore, and English/German interface translations.

## Tested configuration

The maintainer reports that the AppImage passed acceptance testing on
**Debian 14, native Wayland, with a commercial Digibit Twin SAT-IP receiver**.
Other distributions, graphics stacks, receivers and ARM64/Flatpak builds remain
unqualified.

## Requirements and installation

- **AppImage:** Linux x86-64 (glibc 2.36 or newer; ARM64 glibc 2.41+ build
  pipeline also included in the repository), working desktop graphics/audio and
  a network-connected SAT-IP tuner for free-to-air DVB-S/S2 HD/SD TV across the
  bundled satellite scan tables.
  - Download `SAT-IP-Desktop-0.1.0-x86_64.AppImage` and `SHA256SUMS` (plus
    optional `.zsync` delta metadata). Verify with
    `sha256sum --ignore-missing -c SHA256SUMS`, make the AppImage executable
    with `chmod +x`, then launch it.
  - If FUSE is unavailable, pass `--appimage-extract-and-run`.
  - Optional: pass `--install-desktop-entry` to install a per-user launcher;
    keep the AppImage at that path afterwards.
- **Flatpak (unqualified):** requires `flatpak` and the
  `org.freedesktop.Platform//25.08` runtime (for example from Flathub).
  - Download `SAT-IP-Desktop-0.1.0-x86_64.flatpak` and `SHA256SUMS`, verify
    with `sha256sum --ignore-missing -c SHA256SUMS`, then install and run:
    `flatpak install --user SAT-IP-Desktop-0.1.0-x86_64.flatpak` and
    `flatpak run io.github.satip_desktop.SatipDesktop`.
- Preferences and channel data remain outside the AppImage/Flatpak bundle.
  Close the app before replacing the file; existing settings are retained.

## Limitations

Radio, UHD/HEVC, encrypted channels and macOS/Windows are
not supported. The x86-64 AppImage uses a Debian 12 baseline (glibc 2.36) and
the ARM64 AppImage uses a Debian 13 baseline (glibc 2.41); building with Docker
does not change those glibc runtime requirements. Byte-identical reproducibility
and a broad desktop compatibility matrix are not established. See the repository
README and validation guide for details.

## Licences and source

Original code is MIT-licensed; bundled dependencies retain their own terms,
including GPL/LGPL. Download the licence and both source archives supplied with
this release. See `THIRD_PARTY.md` and `dependency-sources.json` for notices,
source identities and rebuilding/replacement instructions.
