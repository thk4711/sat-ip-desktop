from pathlib import Path
import hashlib
import json
import runpy
import tempfile
import unittest
from unittest.mock import patch


PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
PRUNE = runpy.run_path(str(PACKAGING / "collect-libraries.py"))["prune_qt"]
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
            self.assertTrue((target / "doc/architecture.md").is_file())
            self.assertFalse((target / "doc/desktop-app-implementation-plan.md").exists())
            self.assertTrue((target / "validation/check_preferences.py").is_file())
            self.assertTrue((target / "src/satip_desktop/discovery.py").is_file())
            self.assertTrue((target / "src/satip_desktop/appearance.py").is_file())
            self.assertTrue((target / "src/satip_desktop/languages.py").is_file())
            appliance = target / "src/satip_desktop/core"
            self.assertEqual({path.name for path in appliance.iterdir()},
                             {name + ".py" for name in runpy.run_path(str(PACKAGING / "stage-source.py"))["SHARED"]})
