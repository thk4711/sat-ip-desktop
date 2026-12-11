"""Stage an explicit public source payload, never private repository artifacts."""
from pathlib import Path
import shutil
import sys
import hashlib
import json
import subprocess


SHARED = ("__init__", "audio", "backend", "astra", "errors",
          "state", "timeshift", "rolling", "lifecycle", "discovery")
DESKTOP = ("__init__", "__main__", "config", "gui", "playback", "player", "stream",
           "video", "backend", "demo", "resources", "local_backend", "backend_guardian",
           "receiver", "receiver_gui", "languages", "discovery", "appearance", "epg", "widgets",
           "timeshift", "timeshift_storage", "timeshift_worker", "desktop_entry", "desktop_services", "qt_messages")
PACKAGING = ("AppRun", "Dockerfile", "README.md", "requirements-appimage.txt", "fonts.conf",
             "satip-desktop.desktop", "build-appimage.sh",
             "build-in-container.sh", "stage-source.py", "collect-libraries.py", "patch-tvheadend.py")


def stage(root, target):
    files = [root / "LICENSE"]
    files += [root / "src/satip_desktop/core" / f"{module}.py" for module in SHARED]
    files += [root / "src/satip_desktop" / (module + ".py") for module in DESKTOP]
    files += [root / "src/satip_desktop/assets/satip-desktop.svg"]
    files += sorted((root / "src/satip_desktop/assets/icons").iterdir())
    files += [root / "packaging" / name for name in PACKAGING]
    files += [root / "doc/architecture.md"]
    files += [root / "validation" / name for name in
              ("smoke_playback.py", "smoke_timeshift.py", "check_receiver_api.py", "check_theme.py",
               "check_gui_redesign.py", "check_preferences.py", "check-appimage.sh",
               "Dockerfile.clean-runtime", "README.md")]
    files += [root / name for name in ("README.md", "LICENSE", "pyproject.toml")]
    hashes = {}
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing or linked source file")
        dest = target / path.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        hashes[path.relative_to(root).as_posix()] = hashlib.sha256(dest.read_bytes()).hexdigest()
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True)
    status = subprocess.run(["git", "status", "--porcelain"], cwd=root, text=True, capture_output=True)
    source_id = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    (target / "source-manifest.json").write_text(json.dumps({
        "revision": revision.stdout.strip() if revision.returncode == 0 else None,
        "checkout_dirty": bool(status.stdout.strip()) if status.returncode == 0 else None,
        "source_id": source_id, "sha256": hashes}, indent=2) + "\n")


if __name__ == "__main__":
    stage(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
