#!/usr/bin/env bash
# A network-isolated clean runtime test; the only TV source is a local fixture.
set -euo pipefail
if [[ $# != 2 ]]; then
    echo "Usage: bash validation/check-appimage.sh IMAGE.AppImage DEMO.ts" >&2
    exit 2
fi
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
image=$(realpath -- "$1")
demo=$(realpath -- "$2")
runtime_image=${RUNTIME_IMAGE:-satip-desktop-clean-runtime:debian12}
if [[ -z ${RUNTIME_IMAGE:-} ]]; then
    docker build -t "$runtime_image" \
        -f "$root/validation/Dockerfile.clean-runtime" "$root/validation"
fi
docker run --rm --network=none --shm-size=256m \
    -v "$image:/artifact/image.AppImage:ro" -v "$demo:/fixture/demo.ts:ro" \
    -v "$root/validation:/tests:ro" \
    "$runtime_image" bash -eu -c '
        test ! -e /usr/bin/python3
        test ! -e /usr/lib/x86_64-linux-gnu/libmpv.so.2
        test ! -e /usr/bin/tvheadend
        test ! -e /usr/bin/ffmpeg
        mkdir /tmp/appimage-test
        cd /tmp/appimage-test
        /artifact/image.AppImage --appimage-extract > /dev/null
        root=/tmp/appimage-test/squashfs-root
        export SATIP_APPDIR=$root PYTHONHOME=$root/usr
        export PYTHONPATH=$root/usr/lib/python3.13/site-packages
        export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
        export LD_LIBRARY_PATH=$root/usr/lib:$root/usr/lib/python3.13/site-packages/PySide6/Qt/lib
        for fallback_dir in "$root"/usr/lib/fallback/*; do
            [ -d "$fallback_dir" ] && LD_LIBRARY_PATH="$LD_LIBRARY_PATH:$fallback_dir"
        done
        export QT_PLUGIN_PATH=$root/usr/lib/python3.13/site-packages/PySide6/Qt/plugins
        export QT_QPA_FONTDIR=$root/usr/share/fonts
        export FONTCONFIG_FILE=$root/usr/share/fonts/fonts.conf FONTCONFIG_PATH=$root/usr/share/fonts
        $root/AppRun --check-runtime
        $root/usr/bin/python3.13 -c "import ctypes, os, sys; [ctypes.CDLL(n, mode=os.RTLD_NOW) for n in sys.argv[1:]]" libEGL_mesa.so.0 libGLX_mesa.so.0
        $root/AppRun --check-backend
        $root/usr/bin/python3.13 /tests/check_receiver_api.py
        xvfb-run -a -s "-screen 0 1280x720x24" \
            $root/usr/bin/python3.13 /tests/smoke_playback.py --null-audio --check-epg /fixture/demo.ts
        $root/usr/bin/python3.13 /tests/smoke_timeshift.py /fixture/demo.ts --qt-player --startup-jitter
    '
