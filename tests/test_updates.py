import io
import json
import sys
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from satip_desktop.dialogs import AboutDialog
from satip_desktop.updates import (
    MAX_RESPONSE_BYTES,
    UpdateInfo,
    check_for_updates,
    is_newer,
    parse_release_payload,
    parse_version,
    validate_release_url,
    zsync_command,
)


APP = QApplication.instance() or QApplication([])


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class UpdateTests(unittest.TestCase):
    def test_version_parsing_and_ordering(self):
        versions = ["0.1.0.dev1", "0.1.0rc1", "v0.1.0rc2", "0.1.0", "0.1.1", "0.2.0rc1", "0.2.0"]
        parsed = [parse_version(v) for v in versions]
        self.assertEqual(parsed, sorted(parsed))
        self.assertTrue(is_newer("0.1.0", "0.1.0rc1"))
        self.assertTrue(is_newer("0.2.0", "0.1.0"))
        self.assertFalse(is_newer("0.1.0rc1", "0.1.0rc1"))
        self.assertFalse(is_newer("0.1.0rc1", "0.1.0"))
        for bad in ("", "latest", "1.2", "../../etc", "1.2.3-alpha"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_version(bad)

    def test_release_url_validation_rejects_unsafe_urls(self):
        good = "https://api.github.com/repos/example/satip-desktop/releases/latest"
        self.assertEqual(validate_release_url(good), good)
        for bad in (
            "http://api.github.com/repos/example/app/releases/latest",
            "https://user:pass@api.github.com/releases",
            "https://localhost/releases",
            "https://127.0.0.1/releases",
            "https://192.168.1.10/releases",
            "https://[::1]/releases",
            r"https://example.org/bad\path",
            "https://example.org/bad\nline",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_release_url(bad)

    def test_parse_release_payload_matches_architecture_and_zsync(self):
        payload = {
            "tag_name": "v0.2.0",
            "html_url": "https://github.com/example/satip-desktop/releases/tag/v0.2.0",
            "prerelease": False,
            "assets": [
                {
                    "name": "SAT-IP-Desktop-0.2.0-x86_64.AppImage",
                    "browser_download_url": "https://github.com/example/satip-desktop/releases/download/v0.2.0/SAT-IP-Desktop-0.2.0-x86_64.AppImage",
                },
                {
                    "name": "SAT-IP-Desktop-0.2.0-x86_64.AppImage.zsync",
                    "browser_download_url": "https://github.com/example/satip-desktop/releases/download/v0.2.0/SAT-IP-Desktop-0.2.0-x86_64.AppImage.zsync",
                },
                {
                    "name": "SAT-IP-Desktop-0.2.0-aarch64.AppImage",
                    "browser_download_url": "https://github.com/example/satip-desktop/releases/download/v0.2.0/SAT-IP-Desktop-0.2.0-aarch64.AppImage",
                },
                {
                    "name": "SAT-IP-Desktop-0.2.0-aarch64.AppImage.zsync",
                    "browser_download_url": "https://github.com/example/satip-desktop/releases/download/v0.2.0/SAT-IP-Desktop-0.2.0-aarch64.AppImage.zsync",
                },
            ],
        }
        amd64 = parse_release_payload(payload, "0.1.0rc1", arch="x86_64")
        self.assertTrue(amd64.available)
        self.assertEqual(amd64.latest_version, "0.2.0")
        self.assertTrue(amd64.asset_name.endswith("x86_64.AppImage"))
        self.assertTrue(amd64.zsync_url.endswith("x86_64.AppImage.zsync"))

        arm64 = parse_release_payload(payload, "0.2.0", arch="aarch64")
        self.assertFalse(arm64.available)
        self.assertTrue(arm64.asset_name.endswith("aarch64.AppImage"))
        self.assertTrue(arm64.zsync_url.endswith("aarch64.AppImage.zsync"))
        self.assertIn("zsync -i", zsync_command(arm64.zsync_url, "old.AppImage"))

    def test_check_for_updates_enforces_size_limit_and_handles_responses(self):
        payload = json.dumps({"tag_name": "v0.3.0", "html_url": "https://example.org/releases/v0.3.0"}).encode()

        class FakeOpener:
            def __init__(self, data):
                self.data = data

            def open(self, _req, timeout=None):
                return _FakeResponse(self.data)

        with patch("urllib.request.build_opener", return_value=FakeOpener(payload)):
            info = check_for_updates("0.1.0rc1", api_url="https://example.org/latest")
            self.assertTrue(info.available)
            self.assertEqual(info.latest_version, "0.3.0")

        oversized = b" " * (MAX_RESPONSE_BYTES + 10)
        with patch("urllib.request.build_opener", return_value=FakeOpener(oversized)):
            with self.assertRaisesRegex(ValueError, "size limit"):
                check_for_updates("0.1.0rc1", api_url="https://example.org/latest")

    def test_about_dialog_on_demand_update_check_ui(self):
        update = UpdateInfo(
            current_version="0.1.0rc1",
            latest_version="0.2.0",
            available=True,
            release_url="https://example.org/releases/v0.2.0",
            zsync_url="https://example.org/releases/v0.2.0/app.AppImage.zsync",
        )
        dialog = AboutDialog(update_checker=lambda _cur: update)
        dialog.check_updates()
        dialog._update_worker.join(timeout=2)
        APP.processEvents()
        self.assertTrue(dialog.update_button.isEnabled())
        self.assertIn("0.2.0", dialog.update_status.text())
        self.assertIn(".zsync", dialog.update_status.text())
        dialog.close()

        dialog_err = AboutDialog(update_checker=lambda _cur: (_ for _ in ()).throw(ValueError("Offline")))
        dialog_err.check_updates()
        dialog_err._update_worker.join(timeout=2)
        APP.processEvents()
        self.assertIn("Offline", dialog_err.update_status.text())
        dialog_err.close()

    def test_cli_check_updates_option(self):
        from satip_desktop.__main__ import main
        info = UpdateInfo("0.1.0rc1", "0.1.0rc1", False, "https://example.org/r")
        with (patch.object(sys, "argv", ["satip-desktop", "--check-updates"]),
              patch("satip_desktop.updates.check_for_updates", return_value=info)):
            self.assertEqual(main(), 0)
        with (patch.object(sys, "argv", ["satip-desktop", "--check-updates"]),
              patch("satip_desktop.updates.check_for_updates", side_effect=ValueError("offline"))):
            self.assertEqual(main(), 1)
