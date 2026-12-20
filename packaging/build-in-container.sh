#!/usr/bin/env bash
set -euo pipefail
umask 0022
export SOURCE_DATE_EPOCH=1795737600
target_arch="${TARGET_ARCH:-$(uname -m)}"
case "$target_arch" in
    x86_64)
        requirements_source="/source/packaging/requirements-appimage.txt"
        ;;
    aarch64)
        requirements_source="/source/packaging/requirements-appimage-aarch64.txt"
        ;;
    *)
        echo "Unsupported target architecture: $target_arch" >&2
        exit 1
        ;;
esac
app=$(mktemp -d /build/AppDir-XXXXXX)
cleanup() {
    [[ -n ${app:-} ]] && rm -rf -- "$app" "$app.squashfs"
    [[ -n ${name:-} ]] && rm -f -- "/output/.$name.tmp"
}
trap cleanup EXIT
chmod 0755 "$app"
mkdir -p "$app/usr/bin" "$app/usr/lib/python3.13/site-packages" "$app/usr/share/satip-desktop" /output
curl -fL --retry 3 https://codeload.github.com/tvheadend/tvheadend/tar.gz/37453bc3fe5f9e10f3428ebb1abdc613f8b07186 -o tvheadend.tar.gz
echo '0ced1ea6ce8b78ac9bfc7e6e8cdc908a57840d25276b5248039661483faad705  tvheadend.tar.gz' | sha256sum -c -
builder_id="$(cat /etc/debian_version):${DEBIAN_SNAPSHOT:-unpinned}:$target_arch"
tvh_dir=/build/tvheadend-37453bc3fe5f9e10f3428ebb1abdc613f8b07186
if [[ -d "$tvh_dir/build.linux" && "$(cat "$tvh_dir/build.linux/.builder-id" 2>/dev/null || true)" != "$builder_id" ]]; then
    rm -rf "$tvh_dir/build.linux"
fi
tar -xf tvheadend.tar.gz
cd "$tvh_dir"
python3 /source/packaging/patch-tvheadend.py .
./configure --prefix=/usr --python=python3 --disable-linuxdvb --disable-satip_server \
    --disable-hdhomerun_client --disable-hdhomerun_server --disable-hdhomerun_static --disable-iptv --disable-tsfile \
    --disable-dvbscan --disable-timeshift --disable-avahi --disable-dbus_1 \
    --disable-libav --disable-ffmpeg_static --disable-libx264 --disable-libx265 \
    --disable-libvpx --disable-libtheora --disable-libvorbis --disable-libopus \
    --disable-cardclient --disable-cwc --disable-cccam --disable-capmt --disable-constcw \
    --disable-tvhcsa --disable-ddci --disable-pcloud_cache --enable-bundle --nowerror
make -j"${BUILD_JOBS:-4}"
printf '%s\n' "$builder_id" > build.linux/.builder-id
cp build.linux/tvheadend "$app/usr/bin/tvheadend"
cd /build
cp /opt/python3.13/bin/python3.13 "$app/usr/bin/"
cp /usr/bin/ffmpeg "$app/usr/bin/"
# libmpv's libav libraries do not provide the FFmpeg capture executable.
muxers=$(ffmpeg -hide_banner -muxers 2>/dev/null)
grep -E ' E +segment +' <<<"$muxers"
grep -E ' E +mpegts +' <<<"$muxers"
cp -a /opt/python3.13/lib/python3.13/. "$app/usr/lib/python3.13/"
rm -rf "$app/usr/lib/python3.13/site-packages" \
    "$app/usr/lib/python3.13/ensurepip" \
    "$app/usr/lib/python3.13/test" \
    "$app/usr/lib/python3.13/idlelib" \
    "$app/usr/lib/python3.13/tkinter" \
    "$app/usr/lib/python3.13/turtledemo" \
    "$app/usr/lib/python3.13"/config-3.13-*
find "$app/usr/lib/python3.13" -type d -name __pycache__ -exec rm -rf {} +
mkdir -p "$app/usr/lib/python3.13/site-packages"
mkdir -p wheels
python3 -m pip download --require-hashes --only-binary=:all: --no-deps \
    -r "$requirements_source" -d wheels
python3 -m pip install --no-compile --no-deps --no-index \
    --target "$app/usr/lib/python3.13/site-packages" wheels/*.whl
cp -a /source/src/satip_desktop "$app/usr/lib/python3.13/site-packages/"
cp /source/packaging/AppRun "$app/AppRun"
chmod 0755 "$app/AppRun"
cp /source/packaging/satip-desktop.desktop "$app/"
cp /source/src/satip_desktop/assets/satip-desktop.svg "$app/"
ln -s satip-desktop.svg "$app/.DirIcon"
mkdir -p "$app/usr/share/fonts" "$app/usr/share/dvb" "$app/usr/share/licenses"
cp /usr/share/fonts/truetype/dejavu/DejaVuSans{,-Bold}.ttf "$app/usr/share/fonts/"
cp /usr/share/fonts/opentype/cantarell/Cantarell-*.otf "$app/usr/share/fonts/"
cp /source/packaging/fonts.conf "$app/usr/share/fonts/"
cp -a /usr/share/dvb/dvb-s "$app/usr/share/dvb/"
cp /source/LICENSE "$app/usr/share/licenses/satip-desktop-MIT.txt"
cp /opt/python3.13/share/licenses/python3.13/LICENSE "$app/usr/share/licenses/python3.13-PSF.txt"
cp "$tvh_dir/LICENSE.md" "$app/usr/share/licenses/tvheadend.txt"
cp /source/src/satip_desktop/assets/icons/COPYING "$app/usr/share/licenses/adwaita-icon-theme.txt"
for package in fonts-dejavu-core fonts-cantarell dtv-scan-tables ffmpeg; do
    if test -f "/usr/share/doc/$package/copyright"; then
        cp "/usr/share/doc/$package/copyright" "$app/usr/share/licenses/$package.txt"
    fi
done
cp /source/doc/architecture.md "$app/usr/share/satip-desktop/"
cp /source/source-manifest.json "$app/usr/share/satip-desktop/"
TARGET_ARCH="$target_arch" python3 /source/packaging/collect-libraries.py "$app"
dpkg-query -W > "$app/usr/share/satip-desktop/build-packages.txt"
cp "$requirements_source" "$app/usr/share/satip-desktop/requirements-appimage.txt"
cp /build/runtime-release/runtime /build/runtime
cp /build/runtime-release/runtime-sources.tar.gz /build/runtime-sources.tar.gz
python3 - <<'PY'
import hashlib, json
from pathlib import Path
expected = json.loads(Path("/build/runtime-release/runtime-build.json").read_text())["runtime_sha256"]
with Path("/build/runtime").open("rb") as stream:
    assert hashlib.file_digest(stream, "sha256").hexdigest() == expected, "Runtime checksum mismatch"
PY
echo 'e27ea3c837e9c660e1a9a2993b673ae93bbb53077330efba8654031e302d4e8e  runtime-sources.tar.gz' | sha256sum -c -
tar -xOf runtime-sources.tar.gz type2-runtime-fedfad51acc2860b2916a1eef32ba4a500ff31ef/LICENSE > "$app/usr/share/licenses/AppImage-runtime-MIT.txt"
python3 /source/packaging/collect-sources.py "$app" /source /build/dependency-sources /output
"$app/AppRun" --check-runtime
find "$app" -type f -print0 | sort -z | xargs -0 touch -d "@$SOURCE_DATE_EPOCH"
env -u SOURCE_DATE_EPOCH mksquashfs "$app" "$app.squashfs" -noappend -all-root -comp zstd \
    -processors 4 -mkfs-time "$SOURCE_DATE_EPOCH" -all-time "$SOURCE_DATE_EPOCH"
name=$(python3 /source/packaging/version.py --appimage --arch "$target_arch")
cat runtime "$app.squashfs" > "/output/.$name.tmp"
chmod 0755 "/output/.$name.tmp"
mv -f "/output/.$name.tmp" "/output/$name"
zsync_name="${name}.zsync"
zsyncmake -u "$name" -o "/output/$zsync_name" "/output/$name"
cp "$app/usr/share/satip-desktop/build-packages.txt" /output/BUILD-PACKAGES.txt
cp "$app/usr/share/satip-desktop/source-manifest.json" /output/
cp "$requirements_source" /output/requirements-appimage.txt
cp /source/THIRD_PARTY.md /output/
tar -czf /output/desktop-build-sources.tar.gz -C /source . -C /build tvheadend.tar.gz runtime-sources.tar.gz
cd /output
sha256sum "$name" "$zsync_name" desktop-build-sources.tar.gz third-party-sources.tar.gz LICENSES.tar.gz dependency-sources.json THIRD_PARTY.md BUILD-PACKAGES.txt requirements-appimage.txt source-manifest.json > SHA256SUMS
python3 /source/packaging/verify-release.py /output
chown "${OUTPUT_UID:-0}:${OUTPUT_GID:-0}" "$name" "$zsync_name" desktop-build-sources.tar.gz third-party-sources.tar.gz LICENSES.tar.gz dependency-sources.json THIRD_PARTY.md BUILD-PACKAGES.txt requirements-appimage.txt source-manifest.json SHA256SUMS
