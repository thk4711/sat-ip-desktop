"""Atomic JSON storage and boot identity for temporary playback history."""
import json
import subprocess
import sys
from functools import lru_cache

import os
import tempfile
from pathlib import Path
from typing import Any


def atomic_json(path: Path, data: dict[str, Any], mode: int = 0o600, *, durable: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            os.fchmod(out.fileno(), mode)
            json.dump(data, out, ensure_ascii=False, allow_nan=False)
            out.write("\n")
            out.flush()
            if durable:
                os.fsync(out.fileno())
        os.replace(name, path)
        if durable:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_json(path: Path) -> Any:
    with path.open() as src:
        return json.load(src)


@lru_cache(maxsize=1)
def boot_id() -> str:
    if sys.platform == "darwin":
        # Host-side development only; supported playback uses Linux boot_id.
        return subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.boottime"], text=True).strip()
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
