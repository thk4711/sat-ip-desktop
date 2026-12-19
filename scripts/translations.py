#!/usr/bin/env python3
"""Extract, compile and verify Qt .ts/.qm translations for SAT-IP Desktop."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src/satip_desktop"
TRANSLATIONS_DIR = SRC / "translations"
LANGUAGES = ("en", "de")
SOURCE_MODULES = (
    "__main__.py",
    "dialogs.py",
    "epg.py",
    "gui.py",
    "guide_dialog.py",
    "languages.py",
    "playback.py",
    "preferences_pages.py",
    "receiver_gui.py",
    "widgets.py",
)


def find_tool(name: str) -> str:
    """Locate a Qt translation tool (lupdate/lrelease) in the active Python env or PATH."""
    exe_dir = Path(sys.executable).resolve().parent
    candidates = [
        exe_dir / f"pyside6-{name}",
        exe_dir / name,
    ]
    try:
        import PySide6
        pyside_dir = Path(PySide6.__file__).resolve().parent
        candidates.append(pyside_dir / name)
    except ImportError:
        pass
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(f"pyside6-{name}") or shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"Could not find pyside6-{name} or {name}; install PySide6-Essentials.")


def ts_path(lang: str) -> Path:
    return TRANSLATIONS_DIR / f"satip_desktop_{lang}.ts"


def qm_path(lang: str) -> Path:
    return TRANSLATIONS_DIR / f"satip_desktop_{lang}.qm"


def extract(*, no_obsolete: bool = False) -> None:
    lupdate = find_tool("lupdate")
    TRANSLATIONS_DIR.mkdir(parents=True, exist_ok=True)
    sources = [str(SRC / mod) for mod in SOURCE_MODULES]
    for lang in LANGUAGES:
        cmd = [lupdate, "-locations", "none"]
        if no_obsolete:
            cmd.append("-no-obsolete")
        cmd += [*sources, "-ts", str(ts_path(lang))]
        subprocess.run(cmd, check=True)


def compile_qm() -> None:
    lrelease = find_tool("lrelease")
    for lang in LANGUAGES:
        src = ts_path(lang)
        if not src.is_file():
            raise FileNotFoundError(f"Missing translation source file: {src}")
        subprocess.run([lrelease, str(src), "-qm", str(qm_path(lang))], check=True)


def check() -> int:
    errors: list[str] = []
    for lang in LANGUAGES:
        src = ts_path(lang)
        dst = qm_path(lang)
        if not src.is_file():
            errors.append(f"Missing .ts file: {src}")
            continue
        tree = ET.parse(src)
        root = tree.getroot()
        total = 0
        for context in root.findall("context"):
            ctx_name = context.findtext("name", "")
            for msg in context.findall("message"):
                total += 1
                source = msg.findtext("source", "")
                tr = msg.find("translation")
                if tr is None:
                    errors.append(f"{lang}:{ctx_name}: missing <translation> for {source!r}")
                    continue
                tr_type = tr.get("type", "")
                if tr_type in ("unfinished", "vanished", "obsolete"):
                    errors.append(f"{lang}:{ctx_name}: {tr_type} translation for {source!r}")
                elif not (tr.text or "").strip() and not any((f.text or "").strip() for f in tr.findall("numerusform")):
                    errors.append(f"{lang}:{ctx_name}: empty translation for {source!r}")
        if total == 0:
            errors.append(f"{lang}: no messages found in {src}")
        if not dst.is_file() or dst.stat().st_size == 0:
            errors.append(f"Missing or empty compiled .qm file: {dst}")
    if errors:
        for line in errors[:40]:
            print("ERROR:", line, file=sys.stderr)
        if len(errors) > 40:
            print(f"... and {len(errors) - 40} more errors", file=sys.stderr)
        return 1
    print(f"Translations OK ({', '.join(LANGUAGES)}).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    ext = sub.add_parser("extract", help="Update .ts files from Python sources via lupdate")
    ext.add_argument("--no-obsolete", action="store_true", help="Drop obsolete entries")
    sub.add_parser("compile", help="Compile .ts files to .qm binaries via lrelease")
    sub.add_parser("check", help="Verify .ts completeness and .qm presence")
    args = parser.parse_args()
    if args.command == "extract":
        extract(no_obsolete=args.no_obsolete)
        return 0
    if args.command == "compile":
        compile_qm()
        return 0
    return check()


if __name__ == "__main__":
    sys.exit(main())
