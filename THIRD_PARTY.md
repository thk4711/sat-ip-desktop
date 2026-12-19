# Third-party licences and source distribution

Original SAT-IP Desktop code is distributed under [MIT](LICENSE). This licence
does not relicense any dependency. The AppImage is a collection containing
components under several licences, including GPL and LGPL; it is not an
MIT-only binary. There is no warranty.

## Components

| Component | Copyright / upstream | Distribution terms |
|---|---|---|
| SAT-IP Desktop, including desktop controller helpers | SAT-IP contributors | MIT; retain original notices for any adapted MIT code |
| Adwaita symbolic icons 48.0 | GNOME Project, https://gitlab.gnome.org/GNOME/adwaita-icon-theme | We elect LGPLv3 from the upstream dual-licence offer; the SVGs are unchanged, colours are changed only in memory |
| Qt, PySide6 Essentials, shiboken6 | The Qt Company and contributors, https://www.qt.io/qt-for-python | LGPLv3/GPL alternatives and component-specific terms; see upstream source notices, including third-party code embedded in Qt |
| python-mpv | jaseg and contributors, https://github.com/jaseg/python-mpv | We elect LGPLv2.1-or-later from its LGPL/GPL alternative |
| mpv / libmpv | mpv contributors, https://mpv.io | Debian build-dependent GPL/LGPL terms; use the shipped Debian copyright notice, not an assumed LGPL-only label |
| FFmpeg / libav and codec libraries | FFmpeg and respective library contributors, https://ffmpeg.org | Debian build-dependent GPL/LGPL and individual dependency terms |
| Tvheadend | Tvheadend contributors, https://tvheadend.org | GPLv3; exact pinned source and the desktop discovery patch are supplied |
| Python 3.13 | Python Software Foundation and contributors, https://www.python.org | PSF and incorporated third-party licences; built from pinned upstream source archive |
| ICU bundled by the Qt wheels | Unicode, Inc. and contributors, https://icu.unicode.org | Unicode licence and incorporated third-party notices |
| Cantarell | Dave Crossland and contributors | SIL Open Font License 1.1 |
| DejaVu Sans | Bitstream, DejaVu contributors | Bitstream Vera / DejaVu terms |
| DVB scan tables | dtv-scan-tables contributors | See the exact Debian package copyright notice |
| AppImage type-2 runtime | AppImage contributors | MIT runtime, with statically linked libfuse, squashfuse, musl, zlib, zstd and mimalloc under their respective terms; all collected source notices apply |
| Other copied native libraries | Respective contributors | Exact Debian copyright files and sources are collected from the native inventory |

Optional TV station logos are **not** bundled in the repository or AppImage.
When a user explicitly triggers **Preferences → Logos → Download logos**, the
app downloads logo packs on demand from `https://github.com/picons/picons`
into the user's cache folder; broadcaster logos remain the property of their
respective rights holders.

Full GPL/LGPL texts for source-checkout users are in [licenses](licenses/README.md).
For the AppImage, the authoritative per-component notices are inside
`usr/share/licenses/` and in the release asset `LICENSES.tar.gz`. Debian notices
that refer to `/usr/share/common-licenses` can be read using the included
`licenses/common/` directory. Upstream source notices are included without
discarding notices for embedded third-party code.

## Release source assets

Always distribute the following **together**, from the same successful build:

- The AppImage and `SHA256SUMS`.
- `desktop-build-sources.tar.gz`: allowlisted application source, build scripts,
  source manifest, exact Tvheadend archive, discovery patch and runtime source.
- `third-party-sources.tar.gz`: exact Debian source packages (`.dsc`, original
  archives and Debian changes/patches) fetched from the pinned
  `snapshot.debian.org` timestamp recorded in `dependency-sources.json`, pinned
  CPython 3.13, Qt module/PySide6, python-mpv, ICU and Adwaita source archives,
  plus a nested `runtime-build-sources.tar.gz`
  containing launcher sources, matching Alpine recipes/patches, verified
  static-library source downloads and `runtime-build.json`.
- `dependency-sources.json`, `source-manifest.json`, `BUILD-PACKAGES.txt`,
  `requirements-appimage.txt`, `LICENSES.tar.gz` and this guide.

The source collector checks installed Debian source versions, Debian source
checksums, upstream SHA256 pins, required package notices and known Qt library
source mappings. A missing exact source version fails the build rather than
substituting a newer version. This is a mechanical source-coverage check, not a
legal certification or proof of byte-identical reproducibility.
The launcher is compiled locally so its static-library package versions and
collected sources describe that actual binary rather than an upstream asset
whose build inventory is unknown.

## Rebuilding and replacing LGPL components

Extract `desktop-build-sources.tar.gz`, then run `bash packaging/build-appimage.sh`
as described in [packaging](packaging/README.md). For Debian components, unpack
the corresponding `.dsc` with `dpkg-source -x` and use its `debian/rules` and
build dependencies (`apt-get build-dep` / `dpkg-buildpackage`). The archive
contains the Debian patches, not just upstream releases. For Qt/PySide6, use
the supplied upstream build instructions and wheel-building scripts. ICU and
the other upstream archives likewise retain their build instructions.

The app uses dynamically loaded shared libraries. You may extract the AppImage
with `--appimage-extract`, replace compatible libraries/Python bindings in
`squashfs-root/usr/lib/`, and run `squashfs-root/AppRun`. No signature check
prevents running this modified copy. Rebuild the AppImage with the supplied
packaging scripts if desired. Reverse engineering for debugging modifications
to LGPL components is not prohibited. Library/API compatibility remains your
responsibility; do not replace the host graphics drivers inside the package.

## Maintainer review before publishing

The release workflow requires an explicit review acknowledgement and creates
only a **draft prerelease**. Before making that draft public:

1. Confirm copyright ownership/permission for original code and retain upstream
   MIT notices for the helpers adapted from the Pi receiver. The generic project
   copyright is not a substitute for an omitted upstream notice.
2. Review the actual bundled Debian and Qt notices, including GPL-only libraries,
   embedded third-party code, source/build coverage and LGPL replacement rights.
   MIT application source can remain MIT, but redistribution of a linked
   combination must also satisfy applicable GPL terms.
3. Check that the exact wheel binaries are covered by the pinned upstream
   sources/build instructions; collect any additional upstream patches if needed.
4. Attach all assets, verify checksums/source identities, and retest the final
   release artifact on the tested desktop/tuner configuration.
5. Keep corresponding sources available alongside every published binary. Do
   not use this guide as a written source offer or rely on temporary CI artifacts
   instead of publishing the source assets.

This guide does not assess jurisdiction-specific codec/patent rights. Seek
appropriate advice if you need a legal assurance for distribution.
