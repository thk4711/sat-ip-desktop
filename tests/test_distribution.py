import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from PySide6.QtWidgets import QApplication

from satip_desktop import __version__
from satip_desktop.desktop_entry import configure_application
from satip_desktop.resources import ffmpeg_binary, is_flatpak

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
VERSION = runpy.run_path(str(PACKAGING / "version.py"))
LIBRARIES = runpy.run_path(str(PACKAGING / "collect-libraries.py"))
VERIFY = runpy.run_path(str(PACKAGING / "verify-release.py"))
APP = QApplication.instance() or QApplication([])


class DistributionTests(unittest.TestCase):
    def test_version_identifiers_support_arm64_and_zsync(self):
        ver, amd64, tag = VERSION["identifiers"](ROOT, arch="x86_64")
        ver2, arm64, tag2 = VERSION["identifiers"](ROOT, arch="aarch64")
        self.assertEqual((ver, tag), (ver2, tag2))
        self.assertTrue(amd64.endswith("-x86_64.AppImage"))
        self.assertTrue(arm64.endswith("-aarch64.AppImage"))
        with self.assertRaisesRegex(ValueError, "Unsupported target architecture"):
            VERSION["identifiers"](ROOT, arch="riscv64")
        result = subprocess.run(
            [sys.executable, str(PACKAGING / "version.py"), "--zsync", "--arch", "aarch64"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stdout.strip(), arm64 + ".zsync")

    def test_arm64_dockerfile_and_requirements_are_pinned_and_consistent(self):
        arm_docker = (PACKAGING / "Dockerfile.aarch64").read_text()
        x86_docker = (PACKAGING / "Dockerfile").read_text()
        pins = json.loads((PACKAGING / "source-pins.json").read_text())

        self.assertRegex(arm_docker, r"(?m)^FROM debian:13-slim@sha256:[0-9a-f]{64}$")
        self.assertIn("zsync", arm_docker)
        self.assertIn("zsync", x86_docker)
        snap_x86 = re.search(r"^ARG DEBIAN_SNAPSHOT=([0-9]{8}T[0-9]{6}Z)$", x86_docker, re.MULTILINE)
        snap_arm = re.search(r"^ARG DEBIAN_SNAPSHOT=([0-9]{8}T[0-9]{6}Z)$", arm_docker, re.MULTILINE)
        self.assertIsNotNone(snap_arm)
        self.assertEqual(snap_x86.group(1), snap_arm.group(1))

        py_ver = re.search(r"^ARG PYTHON_VERSION=([0-9.]+)$", arm_docker, re.MULTILINE)
        py_sha = re.search(r"^ARG PYTHON_SHA256=([0-9a-f]{64})$", arm_docker, re.MULTILINE)
        self.assertEqual(py_ver.group(1), pins["python_version"])
        pin = next(item for item in pins["archives"] if item["name"] == f"Python-{py_ver.group(1)}.tar.xz")
        self.assertEqual(py_sha.group(1), pin["sha256"])

        arm_reqs = (PACKAGING / "requirements-appimage-aarch64.txt").read_text()
        for pkg in ("PySide6-Essentials==6.12.0", "shiboken6==6.12.0", "python-mpv==1.0.8"):
            self.assertIn(pkg, arm_reqs)
        self.assertEqual(len(re.findall(r"--hash=sha256:[0-9a-f]{64}", arm_reqs)), 3)

        self.assertEqual(LIBRARIES["MULTIARCH_BY_ARCH"]["aarch64"], "aarch64-linux-gnu")
        self.assertIn("aarch64", LIBRARIES["MAX_GLIBC_BY_ARCH"])

    def test_apprun_detects_aarch64_host_fallback_libraries(self):
        with tempfile.TemporaryDirectory() as directory:
            appdir = Path(directory) / "AppDir"
            (appdir / "usr/bin").mkdir(parents=True)
            (appdir / "usr/lib/fallback/libpresent.so.1").mkdir(parents=True)
            (appdir / "usr/lib/fallback/libmissing.so.1").mkdir(parents=True)
            shutil.copy2(PACKAGING / "AppRun", appdir / "AppRun")
            (appdir / "AppRun").chmod(0o755)
            fake_python = appdir / "usr/bin/python3.13"
            fake_python.write_text('#!/bin/sh\nprintf "%s\\n" "$LD_LIBRARY_PATH"\n')
            fake_python.chmod(stat.S_IRWXU)
            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            fake_uname = fake_bin / "uname"
            fake_uname.write_text("#!/bin/sh\necho aarch64\n")
            fake_uname.chmod(stat.S_IRWXU)
            fake_ldconfig = fake_bin / "ldconfig"
            fake_ldconfig.write_text(
                "#!/bin/sh\n"
                "printf '\tlibpresent.so.1 (libc6,AArch64) => /usr/lib/aarch64-linux-gnu/libpresent.so.1\n'\n"
            )
            fake_ldconfig.chmod(stat.S_IRWXU)
            env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}
            result = subprocess.run([str(appdir / "AppRun")], capture_output=True, text=True, env=env, check=True)
            entries = result.stdout.strip().split(":")
            self.assertNotIn(str(appdir / "usr/lib/fallback/libpresent.so.1"), entries)
            self.assertIn(str(appdir / "usr/lib/fallback/libmissing.so.1"), entries)

    def test_zsync_verification_accepts_valid_and_rejects_mismatched_metadata(self):
        from test_release import AssetVerificationTests, VERIFY as RELEASE_VERIFY
        case = AssetVerificationTests("test_complete_assets_pass")
        case.setUp()
        try:
            out = case.output
            image_name = next(p.name for p in out.iterdir() if p.name.endswith(".AppImage"))
            zsync_path = out / (image_name + ".zsync")
            zsync_path.write_text(f"zsync: 0.6.2\nFilename: {image_name}\nURL: {image_name}\n")
            case.checksums()
            RELEASE_VERIFY["verify"](out)

            # Corrupt header must be rejected even with updated checksum.
            zsync_path.write_text("not-zsync\n")
            case.checksums()
            with self.assertRaisesRegex(ValueError, "Invalid .zsync"):
                RELEASE_VERIFY["verify"](out)

            # Mismatched .zsync filename must be rejected.
            zsync_path.unlink()
            wrong = out / "other.AppImage.zsync"
            wrong.write_text(f"zsync: 0.6.2\nFilename: {image_name}\nURL: {image_name}\n")
            case.checksums()
            with self.assertRaisesRegex(ValueError, "Mismatched .zsync"):
                RELEASE_VERIFY["verify"](out)
        finally:
            case.doCleanups()

    def test_flatpak_manifest_metainfo_desktop_and_build_script(self):
        flatpak_dir = PACKAGING / "flatpak"
        manifest_path = flatpak_dir / "io.github.satip_desktop.SatipDesktop.yml"
        metainfo_path = flatpak_dir / "io.github.satip_desktop.SatipDesktop.metainfo.xml"
        desktop_path = flatpak_dir / "io.github.satip_desktop.SatipDesktop.desktop"
        build_script = PACKAGING / "build-flatpak.sh"

        manifest = manifest_path.read_text()
        self.assertIn("app-id: io.github.satip_desktop.SatipDesktop", manifest)
        self.assertIn("SATIP_APPDIR=/app", manifest)
        self.assertIn("org.mpris.MediaPlayer2.satip_desktop", manifest)
        self.assertIn("org.freedesktop.portal.Desktop", manifest)
        # Ensure Tvheadend commit and all pinned wheel hashes match AppImage pins.
        self.assertIn("0ced1ea6ce8b78ac9bfc7e6e8cdc908a57840d25276b5248039661483faad705", manifest)
        for req_name in ("requirements-appimage.txt", "requirements-appimage-aarch64.txt"):
            for h in re.findall(r"--hash=sha256:([0-9a-f]{64})", (PACKAGING / req_name).read_text()):
                self.assertIn(h, manifest)

        tree = ET.parse(metainfo_path)
        root = tree.getroot()
        self.assertEqual(root.findtext("id"), "io.github.satip_desktop.SatipDesktop")
        self.assertEqual(root.findtext("project_license"), "MIT AND LGPL-3.0-only")
        summaries = root.findall("summary")
        self.assertTrue(any(s.attrib.get("{http://www.w3.org/XML/1998/namespace}lang") == "de" for s in summaries))
        releases = root.findall("./releases/release")
        self.assertTrue(any(r.attrib.get("version") == __version__ for r in releases))

        desktop = desktop_path.read_text()
        self.assertIn("Comment[de]=", desktop)
        self.assertIn("Icon=io.github.satip_desktop.SatipDesktop", desktop)

        syntax = subprocess.run(["/bin/bash", "-n", str(build_script)], capture_output=True, text=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        help_res = subprocess.run(["/bin/bash", str(build_script), "--help"], capture_output=True, text=True)
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("Usage:", help_res.stdout)

    def test_flatpak_runtime_detection_and_desktop_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            appdir = Path(directory)
            with patch.dict(os.environ, {"FLATPAK_ID": "io.github.satip_desktop.SatipDesktop", "SATIP_APPDIR": str(appdir)}):
                self.assertTrue(is_flatpak())
                configure_application(APP)
                self.assertEqual(APP.desktopFileName(), "io.github.satip_desktop.SatipDesktop")
                # Without /app/usr/bin/ffmpeg, Flatpak allows /usr/bin/ffmpeg from runtime if present.
                expected = "/usr/bin/ffmpeg" if Path("/usr/bin/ffmpeg").is_file() else None
                self.assertEqual(ffmpeg_binary(), expected)
            configure_application(APP)
            self.assertEqual(APP.desktopFileName(), "satip-desktop")

    def test_staged_source_includes_translations_arm64_and_flatpak(self):
        stage = runpy.run_path(str(PACKAGING / "stage-source.py"))["stage"]
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            stage(ROOT, target)
            for rel in (
                "src/satip_desktop/i18n.py",
                "src/satip_desktop/updates.py",
                "src/satip_desktop/translations/satip_desktop_en.ts",
                "src/satip_desktop/translations/satip_desktop_de.ts",
                "src/satip_desktop/translations/satip_desktop_en.qm",
                "src/satip_desktop/translations/satip_desktop_de.qm",
                "scripts/translations.py",
                "packaging/Dockerfile.aarch64",
                "packaging/requirements-appimage-aarch64.txt",
                "packaging/build-flatpak.sh",
                "packaging/flatpak/io.github.satip_desktop.SatipDesktop.yml",
                "packaging/flatpak/io.github.satip_desktop.SatipDesktop.metainfo.xml",
                "packaging/flatpak/io.github.satip_desktop.SatipDesktop.desktop",
            ):
                self.assertTrue((target / rel).is_file(), f"Missing staged file: {rel}")
