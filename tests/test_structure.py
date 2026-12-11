import ast
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT


class StructureTests(unittest.TestCase):
    def test_backend_check_uses_a_valid_temporary_directory(self):
        from satip_desktop.__main__ import main
        with (patch.object(sys, "argv", ["satip-desktop", "--check-backend"]),
              patch("satip_desktop.resources.backend_binary", return_value=Path("/fake/tvheadend")),
              patch("satip_desktop.local_backend.LocalBackend") as backend):
            self.assertEqual(main(), 0)
            directory = backend.call_args.args[1]
            self.assertTrue(directory.name.startswith("satip-desktop-backend-check-"))
            self.assertFalse(directory.exists())
            backend.return_value.close.assert_called_once()

    def test_source_has_no_appliance_package_imports(self):
        for path in (ROOT / "src/satip_desktop").rglob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    modules = [node.module or ""]
                self.assertFalse(any(name.split(".")[0] in
                                     ("satip_controller", "satip_appliance") for name in modules),
                                 f"{path}: appliance import")

    def test_startup_passes_failed_profile_load_protection_to_window(self):
        from satip_desktop.__main__ import main
        with (patch.object(sys, "argv", ["satip-desktop"]),
              patch("PySide6.QtWidgets.QApplication", return_value=Mock(exec=Mock(return_value=0))),
              patch("satip_desktop.__main__.load_preferences", side_effect=ValueError("Malformed profile")),
              patch("satip_desktop.gui.Window") as window,
              patch("satip_desktop.resources.backend_binary", return_value=None),
              patch("satip_desktop.resources.appdir", return_value=None),
              patch("satip_desktop.desktop_entry.configure_application"),
              patch("satip_desktop.appearance.apply_appearance")):
            window.return_value.guide.worker = None
            self.assertEqual(main(), 0)
            self.assertFalse(window.call_args.kwargs["preferences_writable"])
            window.return_value.show_error.assert_any_call("Malformed profile")

    def test_documentation_describes_current_architecture_without_planning_files(self):
        architecture = DESKTOP / "doc/architecture.md"
        self.assertTrue(architecture.is_file())
        text = architecture.read_text()
        self.assertIn("bundled Tvheadend", text)
        self.assertIn("PySide6/Qt Widgets", text)
        for name in ("desktop-app-implementation-plan.md", "gui-redesign-todo.md",
                     "macos-portable-timeshift.md"):
            self.assertFalse((DESKTOP / "doc" / name).exists())
        for path in (DESKTOP / "README.md", architecture,
                     DESKTOP / "packaging/README.md", DESKTOP / "validation/README.md"):
            text = path.read_text()
            self.assertNotRegex(text, r"(?m)^- \[([ x])\]|^## (Done|Left to do|Next implementation gates)")
            self.assertNotRegex(text, r"20\d\d-\d\d-\d\d|\d+ (unit )?tests pass")

    def test_packaged_version_fallback_matches_project_metadata(self):
        from satip_desktop import __version__
        from satip_desktop.gui import application_version
        from importlib.metadata import PackageNotFoundError
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        self.assertIn("version", project["dynamic"])
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+(?:rc\d+|\.dev\d+)?$")
        with patch("importlib.metadata.version", side_effect=PackageNotFoundError):
            self.assertEqual(application_version(), __version__)

    def test_dependencies_are_desktop_only(self):
        desktop = tomllib.loads((DESKTOP / "pyproject.toml").read_text())
        self.assertFalse(any("evdev" in item or "fastapi" in item
                             for item in desktop["project"]["dependencies"]))

    def test_desktop_documentation_relative_file_links_exist(self):
        for path in DESKTOP.rglob("*.md"):
            if any(part in ("build", "dist", ".venv") for part in path.parts):
                continue
            for link in re.findall(r"\]\(([^)]+)\)", path.read_text()):
                if "://" in link or link.startswith("#"):
                    continue
                self.assertTrue((path.parent / link.split("#", 1)[0]).is_file(),
                                f"{path}: missing {link}")

    def test_cli_help_runs_outside_checkout_without_loading_libmpv(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-I", "-m", "satip_desktop", "--help"],
                                    cwd=directory, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--preferences", result.stdout)
