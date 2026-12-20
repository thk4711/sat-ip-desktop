from pathlib import Path
import hashlib
import json
import runpy
import tempfile
import unittest
from unittest.mock import patch


PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
LIBRARIES = runpy.run_path(str(PACKAGING / "collect-libraries.py"))
PRUNE = LIBRARIES["prune_qt"]
APPLY = runpy.run_path(str(PACKAGING / "patch-tvheadend.py"))["apply"]


class PackagingTests(unittest.TestCase):
    def test_source_archive_stages_without_git_installed(self):
        stage = runpy.run_path(str(PACKAGING / "stage-source.py"))["stage"]
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            with patch("subprocess.run", side_effect=FileNotFoundError("git")):
                stage(PACKAGING.parent, target)
            manifest = json.loads((target / "source-manifest.json").read_text())
            self.assertIsNone(manifest["revision"])
            self.assertIsNone(manifest["checkout_dirty"])
            self.assertTrue(manifest["sha256"])

    def test_time_shift_workers_and_ffmpeg_are_in_packaged_payload(self):
        payload = runpy.run_path(str(PACKAGING / "stage-source.py"))
        self.assertTrue({"timeshift", "timeshift_worker", "timeshift_storage"} <= set(payload["DESKTOP"]))
        self.assertTrue({"state", "rolling", "timeshift"} <= set(payload["SHARED"]))
        self.assertIn("cp /usr/bin/ffmpeg", (PACKAGING / "build-in-container.sh").read_text())
        self.assertIn("ffmpeg", (PACKAGING / "Dockerfile").read_text())
    def test_every_desktop_and_core_module_is_in_staged_payload(self):
        payload = runpy.run_path(str(PACKAGING / "stage-source.py"))
        source = PACKAGING.parent / "src/satip_desktop"
        self.assertEqual({path.stem for path in source.glob("*.py")} - set(payload["DESKTOP"]), set())
        self.assertEqual({path.stem for path in (source / "core").glob("*.py")} - set(payload["SHARED"]), set())

    def test_programme_and_icon_helpers_are_in_staged_payload(self):
        import importlib.util
        path = Path(__file__).resolve().parents[1] / "packaging/stage-source.py"
        spec = importlib.util.spec_from_file_location("stage_ui", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertIn("epg", module.DESKTOP)
        self.assertIn("widgets", module.DESKTOP)

    def test_current_wheel_wayland_plugin_is_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            pyside = Path(directory)
            platforms = pyside / "Qt/plugins/platforms"
            platforms.mkdir(parents=True)
            themes = pyside / "Qt/plugins/platformthemes"
            themes.mkdir()
            (themes / "libqxdgdesktopportal.so").touch()
            (themes / "libqgtk3.so").touch()
            for name in ("libqxcb.so", "libqwayland.so", "libqoffscreen.so", "libqeglfs.so"):
                (platforms / name).touch()
            PRUNE(pyside)
            self.assertEqual({path.name for path in platforms.iterdir()},
                             {"libqxcb.so", "libqwayland.so", "libqoffscreen.so"})
            self.assertEqual({path.name for path in themes.iterdir()}, {"libqxdgdesktopportal.so"})

    def test_missing_wayland_plugin_fails_packaging(self):
        with tempfile.TemporaryDirectory() as directory:
            pyside = Path(directory)
            platforms = pyside / "Qt/plugins/platforms"
            platforms.mkdir(parents=True)
            (platforms / "libqxcb.so").touch()
            with self.assertRaisesRegex(ValueError, "libqwayland.so"):
                PRUNE(pyside)

    def test_discovery_patch_preserves_service_bindings_and_rejects_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            path = root / "src/main.c"
            original = ("  http_server_init(opt_bindaddr);\n"
                        "  htsp_init(opt_bindaddr);\n"
                        "  tvhftrace(LS_MAIN, upnp_server_init, opt_bindaddr);\n")
            path.write_text(original)
            APPLY(root)
            text = path.read_text()
            self.assertIn("http_server_init(opt_bindaddr)", text)
            self.assertIn("htsp_init(opt_bindaddr)", text)
            self.assertIn("tvhftrace(LS_MAIN, upnp_server_init, NULL)", text)
            with self.assertRaisesRegex(ValueError, "Unexpected Tvheadend"):
                APPLY(root)
            self.assertEqual(path.read_text(), text)

    def test_discovery_patch_is_in_staged_source_payload(self):
        names = runpy.run_path(str(PACKAGING / "stage-source.py"))["PACKAGING"]
        self.assertIn("patch-tvheadend.py", names)

    def test_http_discovery_helpers_are_in_staged_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = PACKAGING.parent
            stage = runpy.run_path(str(PACKAGING / "stage-source.py"))["stage"]
            target = Path(directory)
            stage(root, target)
            manifest = json.loads((target / "source-manifest.json").read_text())
            self.assertEqual(manifest["source_id"], hashlib.sha256(
                json.dumps(manifest["sha256"], sort_keys=True).encode()).hexdigest())
            self.assertEqual({path.name for path in (target / "doc").iterdir()},
                             {"architecture.md", "release-notes.md"})
            self.assertTrue((target / "validation/check_gui.py").is_file())
            self.assertTrue((target / "validation/check_preferences.py").is_file())
            self.assertTrue((target / "src/satip_desktop/discovery.py").is_file())
            self.assertTrue((target / "src/satip_desktop/appearance.py").is_file())
            self.assertTrue((target / "src/satip_desktop/languages.py").is_file())
            core_dir = target / "src/satip_desktop/core"
            self.assertEqual({path.name for path in core_dir.iterdir()},
                             {name + ".py" for name in runpy.run_path(str(PACKAGING / "stage-source.py"))["SHARED"]})

    def test_dockerfiles_pin_debian12_snapshot_and_matching_python_source(self):
        import re
        builder = (PACKAGING / "Dockerfile").read_text()
        clean_runtime = (PACKAGING.parent / "validation/Dockerfile.clean-runtime").read_text()
        pins = json.loads((PACKAGING / "source-pins.json").read_text())
        for text in (builder, clean_runtime):
            self.assertRegex(text, r"(?m)^FROM debian:12-slim@sha256:[0-9a-f]{64}$")
            self.assertIn("http://snapshot.debian.org/archive/debian/", text)
            self.assertIn("http://snapshot.debian.org/archive/debian-security/", text)
            self.assertIn('Acquire::Check-Valid-Until "false";', text)
        builder_snap = re.search(r"^ARG DEBIAN_SNAPSHOT=([0-9]{8}T[0-9]{6}Z)$", builder, re.MULTILINE)
        runtime_snap = re.search(r"^ARG DEBIAN_SNAPSHOT=([0-9]{8}T[0-9]{6}Z)$", clean_runtime, re.MULTILINE)
        self.assertIsNotNone(builder_snap)
        self.assertEqual(builder_snap.group(1), runtime_snap.group(1))
        py_ver = re.search(r"^ARG PYTHON_VERSION=([0-9.]+)$", builder, re.MULTILINE)
        py_sha = re.search(r"^ARG PYTHON_SHA256=([0-9a-f]{64})$", builder, re.MULTILINE)
        self.assertIsNotNone(py_ver)
        self.assertIsNotNone(py_sha)
        self.assertEqual(py_ver.group(1), pins["python_version"])
        pin = next(item for item in pins["archives"] if item["name"] == f"Python-{py_ver.group(1)}.tar.xz")
        self.assertEqual(py_sha.group(1), pin["sha256"])

    def test_host_exclusions_keep_cpp_and_driver_interface_libs_external(self):
        host = LIBRARIES["HOST"]
        for name in ("libc.so.6", "libstdc++.so.6", "libgcc_s.so.1", "libGL.so.1", "libEGL.so.1",
                     "libwayland-client.so.0", "libwayland-server.so.0", "libxcb.so.1",
                     "libxcb-dri3.so.0", "libX11.so.6", "libX11-xcb.so.1", "libexpat.so.1", "libz.so.1"):
            self.assertTrue(host.match(name), name)
        for name in ("libmpv.so.2", "libssl.so.3", "libglib-2.0.so.0",
                     "libwayland-egl.so.1", "libwayland-cursor.so.0", "libxcb-cursor.so.0"):
            self.assertIsNone(host.match(name), name)

    def test_fallback_pattern_matches_hwdec_loaders_only(self):
        fallback = LIBRARIES["FALLBACK"]
        for name in ("libva.so.2", "libva-drm.so.2", "libva-wayland.so.2",
                     "libva-x11.so.2", "libvdpau.so.1", "libvulkan.so.1"):
            self.assertTrue(fallback.match(name), name)
        for name in ("libmpv.so.2", "libavcodec.so.59", "libGL.so.1", "libdrm.so.2"):
            self.assertIsNone(fallback.match(name), name)

    def test_apprun_prefers_host_64bit_fallback_libs_and_falls_back_when_absent(self):
        import os
        import shutil
        import stat
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            appdir = Path(directory) / "AppDir"
            (appdir / "usr/bin").mkdir(parents=True)
            (appdir / "usr/lib/fallback/libpresent.so.1").mkdir(parents=True)
            (appdir / "usr/lib/fallback/libi386only.so.1").mkdir(parents=True)
            (appdir / "usr/lib/fallback/libmissing.so.1").mkdir(parents=True)
            shutil.copy2(PACKAGING / "AppRun", appdir / "AppRun")
            (appdir / "AppRun").chmod(0o755)
            fake_python = appdir / "usr/bin/python3.13"
            fake_python.write_text('#!/bin/sh\nprintf "%s\\n" "$LD_LIBRARY_PATH"\n')
            fake_python.chmod(stat.S_IRWXU)
            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            fake_ldconfig = fake_bin / "ldconfig"
            fake_ldconfig.write_text(
                "#!/bin/sh\n"
                "printf '\tlibpresent.so.1 (libc6,x86-64) => /usr/lib/x86_64-linux-gnu/libpresent.so.1\n'\n"
                "printf '\tlibi386only.so.1 (libc6) => /usr/lib/i386-linux-gnu/libi386only.so.1\n'\n"
            )
            fake_ldconfig.chmod(stat.S_IRWXU)
            env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}
            result = subprocess.run([str(appdir / "AppRun")], capture_output=True, text=True, env=env, check=True)
            entries = result.stdout.strip().split(":")
            self.assertNotIn(str(appdir / "usr/lib/fallback/libpresent.so.1"), entries)
            self.assertIn(str(appdir / "usr/lib/fallback/libi386only.so.1"), entries)
            self.assertIn(str(appdir / "usr/lib/fallback/libmissing.so.1"), entries)

    def test_glibc_ceiling_accepts_baseline_and_rejects_newer_symbols(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            elf = app / "usr/bin/sample"
            elf.parent.mkdir(parents=True)
            elf.write_bytes(b"\x7fELFdummy")
            ok = subprocess.CompletedProcess([], 0, "  0x0010:   Name: GLIBC_2.34\n  0x0020:   Name: GLIBC_2.36\n", "")
            with patch("subprocess.run", return_value=ok):
                self.assertEqual(LIBRARIES["check_glibc_ceiling"](app), "2.36")
            too_new = subprocess.CompletedProcess([], 0, "  0x0010:   Name: GLIBC_2.38\n", "")
            with patch("subprocess.run", return_value=too_new):
                with self.assertRaisesRegex(ValueError, "glibc 2.36 baseline"):
                    LIBRARIES["check_glibc_ceiling"](app)
