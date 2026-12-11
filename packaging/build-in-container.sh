#!/usr/bin/env bash
set -euo pipefail
umask 0022
export SOURCE_DATE_EPOCH=1795737600
app=$(mktemp -d /build/AppDir-XXXXXX)
chmod 0755 "$app"
mkdir -p "$app/usr/bin" "$app/usr/lib/python3.13/site-packages" "$app/usr/share/satip-desktop" /output
curl -fL --retry 3 https://codeload.github.com/tvheadend/tvheadend/tar.gz/37453bc3fe5f9e10f3428ebb1abdc613f8b07186 -o tvheadend.tar.gz
echo '0ced1ea6ce8b78ac9bfc7e6e8cdc908a57840d25276b5248039661483faad705  tvheadend.tar.gz' | sha256sum -c -
tar -xf tvheadend.tar.gz
cd /build/tvheadend-37453bc3fe5f9e10f3428ebb1abdc613f8b07186
python3 /source/packaging/patch-tvheadend.py .
./configure --prefix=/usr --python=python3 --disable-linuxdvb --disable-satip_server \
    --disable-hdhomerun_client --disable-hdhomerun_server --disable-hdhomerun_static --disable-iptv --disable-tsfile \
    --disable-dvbscan --disable-timeshift --disable-avahi --disable-dbus_1 \
    --disable-libav --disable-ffmpeg_static --disable-libx264 --disable-libx265 \
    --disable-libvpx --disable-libtheora --disable-libvorbis --disable-libopus \
    --disable-cardclient --disable-cwc --disable-cccam --disable-capmt --disable-constcw \
    --disable-tvhcsa --disable-ddci --disable-pcloud_cache --enable-bundle --nowerror
make -j"${BUILD_JOBS:-4}"
cp build.linux/tvheadend "$app/usr/bin/tvheadend"
cd /build
mkdir -p wheels
python3 -m pip download --require-hashes --only-binary=:all: --no-deps \
    -r /source/packaging/requirements-appimage.txt -d wheels
python3 -m pip install --break-system-packages --no-compile --no-deps --no-index \
    --target "$app/usr/lib/python3.13/site-packages" wheels/*.whl
cp /usr/bin/python3.13 "$app/usr/bin/"
cp /usr/bin/ffmpeg "$app/usr/bin/"
# libmpv's libav libraries do not provide the FFmpeg capture executable.
muxers=$(ffmpeg -hide_banner -muxers 2>/dev/null)
grep -E ' E +segment +' <<<"$muxers"
grep -E ' E +mpegts +' <<<"$muxers"
cp -a /usr/lib/python3.13/. "$app/usr/lib/python3.13/"
cp -a /source/src/satip_desktop "$app/usr/lib/python3.13/site-packages/"
cp /source/packaging/AppRun "$app/AppRun"
chmod 0755 "$app/AppRun"
cp /source/packaging/satip-desktop.desktop "$app/"
cp /source/src/satip_desktop/assets/satip-desktop.svg "$app/"
ln -s satip-desktop.svg "$app/.DirIcon"
mkdir -p "$app/usr/share/fonts" "$app/usr/share/dvb" "$app/usr/share/licenses"
cp /usr/share/fonts/truetype/dejavu/DejaVuSans{,-Bold}.ttf "$app/usr/share/fonts/"
cp /usr/share/fonts/opentype/cantarell/Cantarell-VF.otf "$app/usr/share/fonts/"
cp /source/packaging/fonts.conf "$app/usr/share/fonts/"
cp -a /usr/share/dvb/dvb-s "$app/usr/share/dvb/"
cp /source/LICENSE "$app/usr/share/licenses/satip-desktop-MIT.txt"
cp /build/tvheadend-37453bc3fe5f9e10f3428ebb1abdc613f8b07186/LICENSE.md "$app/usr/share/licenses/tvheadend.txt"
cp /source/src/satip_desktop/assets/icons/COPYING "$app/usr/share/licenses/adwaita-icon-theme.txt"
for package in fonts-dejavu-core fonts-cantarell dtv-scan-tables python3.13 python3.13-minimal libpython3.13-stdlib ffmpeg; do
    if test -f "/usr/share/doc/$package/copyright"; then
        cp "/usr/share/doc/$package/copyright" "$app/usr/share/licenses/$package.txt"
    fi
done
cp /source/doc/architecture.md "$app/usr/share/satip-desktop/"
cp /source/source-manifest.json "$app/usr/share/satip-desktop/"
python3 /source/packaging/collect-libraries.py "$app"
dpkg-query -W > "$app/usr/share/satip-desktop/build-packages.txt"
cp /source/packaging/requirements-appimage.txt "$app/usr/share/satip-desktop/"
curl -fL --retry 3 https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64 -o runtime
echo '617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46  runtime' | sha256sum -c -
curl -fL --retry 3 https://codeload.github.com/AppImage/type2-runtime/tar.gz/fedfad51acc2860b2916a1eef32ba4a500ff31ef -o runtime-sources.tar.gz
echo 'e27ea3c837e9c660e1a9a2993b673ae93bbb53077330efba8654031e302d4e8e  runtime-sources.tar.gz' | sha256sum -c -
tar -xOf runtime-sources.tar.gz type2-runtime-fedfad51acc2860b2916a1eef32ba4a500ff31ef/LICENSE > "$app/usr/share/licenses/AppImage-runtime-MIT.txt"
"$app/AppRun" --check-runtime
find "$app" -type f -print0 | sort -z | xargs -0 touch -d "@$SOURCE_DATE_EPOCH"
env -u SOURCE_DATE_EPOCH mksquashfs "$app" "$app.squashfs" -noappend -all-root -comp zstd \
    -processors 4 -mkfs-time "$SOURCE_DATE_EPOCH" -all-time "$SOURCE_DATE_EPOCH"
name=SAT-IP-Desktop-0.1.0-dev-x86_64.AppImage
cat runtime "$app.squashfs" > "/output/$name"
chmod 0755 "/output/$name"
cp "$app/usr/share/satip-desktop/build-packages.txt" /output/BUILD-PACKAGES.txt
cp "$app/usr/share/satip-desktop/source-manifest.json" /output/
cp /source/packaging/requirements-appimage.txt /output/
tar -czf /output/desktop-build-sources.tar.gz -C /source . -C /build tvheadend.tar.gz runtime-sources.tar.gz
cd /output
sha256sum "$name" desktop-build-sources.tar.gz BUILD-PACKAGES.txt requirements-appimage.txt source-manifest.json > SHA256SUMS
chown "${OUTPUT_UID:-0}:${OUTPUT_GID:-0}" "$name" desktop-build-sources.tar.gz BUILD-PACKAGES.txt requirements-appimage.txt source-manifest.json SHA256SUMS
