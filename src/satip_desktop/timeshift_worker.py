"""Exec-based rolling-buffer children; never fork the Qt/libmpv process."""
import argparse
import json
from pathlib import Path
import sys
from urllib.request import build_opener, ProxyHandler

from satip_desktop.core.capture import capture, copy_disk
from .resources import ffmpeg_binary
from .stream import NoRedirect
from .timeshift_storage import LocalStorage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--storage", required=True, type=Path)
    parser.add_argument("--budget", required=True, type=int)
    parser.add_argument("--disk", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("arguments", nargs="+")
    args = parser.parse_args()
    values = args.arguments
    if args.disk:
        storage = LocalStorage(args.storage, args.budget)
        storage.prepare()
        position = json.loads(sys.stdin.buffer.read())
        copy_disk(Path(values[0]), Path(values[1]), Path(values[2]), Path(values[3]),
                  int(values[4]), position, storage_provider=storage, storage_directory=storage.directory)
    else:
        ffmpeg = ffmpeg_binary()
        if ffmpeg is None:
            raise OSError("FFmpeg capture executable is unavailable")
        upstream, header = json.loads(sys.stdin.buffer.read())
        capture(Path(values[0]), Path(values[1]), int(values[2]), int(values[3]), upstream, header,
                ffmpeg=ffmpeg, opener=build_opener(ProxyHandler({}), NoRedirect()))


if __name__ == "__main__":
    main()
