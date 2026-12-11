import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QWidget

from satip_desktop.desktop_entry import configure_application, icon_path, install_desktop_entry, quote_exec


APP = QApplication.instance() or QApplication([])


class DesktopEntryTests(unittest.TestCase):
    def test_icon_renders_and_is_inherited_by_windows_without_a_host_theme(self):
        original = APP.windowIcon()
        try:
            with patch("PySide6.QtGui.QIcon.fromTheme", side_effect=AssertionError("Host icon used")):
                configure_application(APP)
                self.assertEqual(APP.desktopFileName(), "satip-desktop")
                window = QWidget()
                for size in (16, 32, 64, 256):
                    image = window.windowIcon().pixmap(size, size).toImage()
                    self.assertFalse(image.isNull())
                    self.assertGreater(image.pixelColor(size // 2, size // 2).alpha(), 0)
                window.close()
        finally:
            APP.setWindowIcon(original)

    def test_install_is_explicit_idempotent_and_preserves_existing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / "TV app % demo.AppImage"
            image.touch(mode=0o755)
            data = root / "data"
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(data)}):
                launcher = install_desktop_entry(image)
                self.assertIn(f"Exec={quote_exec(image)}", launcher.read_text())
                self.assertIn("Icon=satip-desktop", launcher.read_text())
                self.assertEqual((data / "icons/hicolor/scalable/apps/satip-desktop.svg").read_bytes(),
                                 icon_path().read_bytes())
                self.assertEqual(install_desktop_entry(image), launcher)
                launcher.write_text("User launcher")
                with self.assertRaisesRegex(ValueError, "Refusing to replace"):
                    install_desktop_entry(image)
                self.assertEqual(launcher.read_text(), "User launcher")

    def test_invalid_paths_and_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / "TV.AppImage"
            image.touch(mode=0o755)
            with patch.dict(os.environ, {"XDG_DATA_HOME": "relative"}):
                with self.assertRaisesRegex(ValueError, "absolute"):
                    install_desktop_entry(image)
            data = root / "data"
            target = data / "applications/satip-desktop.desktop"
            target.parent.mkdir(parents=True)
            target.symlink_to(root / "missing")
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(data)}):
                with self.assertRaisesRegex(ValueError, "Refusing to replace"):
                    install_desktop_entry(image)
            self.assertFalse((data / "icons").exists())

    def test_exec_escapes_special_characters(self):
        slash = chr(92)
        value = "/a b/" + slash + chr(34) + "$`%.AppImage"
        expected = chr(34) + "/a b/" + slash * 4 + slash * 2 + chr(34)
        expected += slash * 2 + "$" + slash * 2 + "`%%.AppImage" + chr(34)
        self.assertEqual(quote_exec(value), expected)

    def test_canonical_icon_and_integration_module_are_staged(self):
        root = Path(__file__).resolve().parents[1]
        stage = runpy.run_path(str(root / "packaging/stage-source.py"))["stage"]
        with tempfile.TemporaryDirectory() as directory:
            stage(root, Path(directory))
            package = Path(directory) / "src/satip_desktop"
            self.assertEqual((package / "assets/satip-desktop.svg").read_bytes(), icon_path().read_bytes())
            self.assertTrue((package / "desktop_entry.py").is_file())
