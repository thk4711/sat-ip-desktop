import ctypes.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from satip_desktop.resources import backend_binary, import_mpv


class ResourceTests(unittest.TestCase):
    def test_bundle_never_looks_for_a_host_backend(self):
        with patch.dict(os.environ, {"SATIP_APPDIR": "/does-not-exist"}):
            self.assertIsNone(backend_binary())

    def test_mpv_import_uses_exact_bundled_library_and_restores_global_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "usr/lib/libmpv.so.2"
            library.parent.mkdir(parents=True)
            library.touch()
            lookup = lambda name: "host-" + name
            with patch.dict(os.environ, {"SATIP_APPDIR": str(root)}), \
                    patch("ctypes.util.find_library", lookup):
                def load(name):
                    self.assertEqual(ctypes.util.find_library("mpv"), str(library))
                    self.assertEqual(ctypes.util.find_library("other"), "host-other")
                    return "module"
                with patch("satip_desktop.resources.importlib.import_module", side_effect=load):
                    self.assertEqual(import_mpv(), "module")
                self.assertIs(ctypes.util.find_library, lookup)
                with patch("satip_desktop.resources.importlib.import_module", side_effect=ImportError):
                    with self.assertRaises(ImportError):
                        import_mpv()
                self.assertIs(ctypes.util.find_library, lookup)
