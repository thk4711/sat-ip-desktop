#!/usr/bin/env bash
# A synthetic local TV fixture: no SAT-IP tuner, backend or network source.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "Usage: bash scripts/make-demo.sh /path/to/new-demo.ts" >&2
    exit 2
fi
ffmpeg -hide_banner -loglevel error -n \
    -f lavfi -i testsrc2=size=640x360:rate=25 \
    -f lavfi -i sine=frequency=440:sample_rate=48000 \
    -t 60 -c:v mpeg2video -b:v 2M -c:a mp2 \
    -metadata:s:a:0 language=deu -f mpegts "$1"
