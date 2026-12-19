from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from satip_desktop.config import (Connection, Preferences, load_preferences,
                                  preferences_path, save_preferences)


UUID = "a" * 32


class ConfigurationTests(unittest.TestCase):
    def test_time_shift_preferences_can_be_saved_before_channel_setup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preferences.json"
            preferences = Preferences(timeshift_enabled=False, timeshift_gib=8)
            save_preferences(path, preferences)
            self.assertEqual(load_preferences(path), preferences)
            with self.assertRaises(ValueError):
                preferences.connection.stream_url()

    def test_url_contains_no_credentials_and_uses_pass_profile(self):
        connection = Connection(channel_uuid=UUID, username="viewer")
        self.assertEqual(connection.stream_url(),
                         f"http://127.0.0.1:9981/stream/channel/{UUID}?profile=pass")
        self.assertNotIn("viewer", connection.stream_url())

    def test_rejects_unsafe_address_and_channel_values(self):
        for address in ("file:///etc/passwd", "http://u:p@localhost:9981",
                        "http://localhost:9981/admin", "http://localhost:9981?token=a",
                        "http://localhost:9981#fragment", "http://127.0.0.1:0",
                        "http://127.0.0.1:99999", "http://127.0.0.1\n",
                        "http://127.0.0.1\\@example.org"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                Connection(address=address, channel_uuid=UUID, trusted_http=True).validate()
        for value in ("", "../admin", "x" * 32, UUID + "?token=a"):
            with self.subTest(uuid=value), self.assertRaises(ValueError):
                Connection(channel_uuid=value).validate()

    def test_remote_http_requires_acknowledgement_but_https_does_not(self):
        for address in ("http://192.0.2.5:9981", "http://localhost:9981"):
            with self.assertRaises(ValueError):
                Connection(address=address, channel_uuid=UUID).validate()
            Connection(address=address, channel_uuid=UUID, trusted_http=True).validate()
        Connection(address="http://[::1]:9981", channel_uuid=UUID).validate()
        Connection(address="https://tv.example.org", channel_uuid=UUID).validate()

    def test_atomic_private_roundtrip_has_no_password_field(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile/preferences.json"
            preferences = Preferences(connection=Connection(channel_uuid=UUID, username="viewer"),
                                      volume=42, mute=True, width=900, height=600)
            save_preferences(path, preferences)
            self.assertEqual(load_preferences(path), preferences)
            self.assertNotIn("password", path.read_text())
            self.assertEqual(list(path.parent.iterdir()), [path])
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

    def test_invalid_existing_profile_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preferences.json"
            for data in ("not JSON", json.dumps({"password": "not-accepted"}), "[]", "x" * 16385):
                path.write_text(data)
                with self.assertRaises(ValueError):
                    load_preferences(path)
                self.assertEqual(path.read_text(), data)
            preferences = Preferences(connection=Connection(channel_uuid=UUID))
            path.write_text("original")
            with self.assertRaises(ValueError):
                save_preferences(path, replace(preferences, volume=True))
            self.assertEqual(path.read_text(), "original")

    def test_failed_replace_retains_old_file_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preferences.json"
            path.write_text("original")
            with patch("satip_desktop.config.os.replace", side_effect=OSError), self.assertRaises(OSError):
                save_preferences(path, Preferences(connection=Connection(channel_uuid=UUID)))
            self.assertEqual(path.read_text(), "original")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_linux_paths_do_not_depend_on_working_directory(self):
        with patch("satip_desktop.config.sys.platform", "linux"):
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": "/example/profile"}):
                self.assertEqual(preferences_path(), Path("/example/profile/satip-desktop/preferences.json"))
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": "relative"}):
                self.assertEqual(preferences_path(), Path.home() / ".config/satip-desktop/preferences.json")

    def test_playback_preferences_roundtrip_validation_and_legacy_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preferences.json"
            legacy = {"connection": {"channel_uuid": UUID}, "volume": 50}
            path.write_text(json.dumps(legacy))
            loaded = load_preferences(path)
            self.assertFalse(loaded.hardware_decoding)
            self.assertFalse(loaded.prefer_surround)
            self.assertFalse(loaded.include_accessibility_audio)
            updated = replace(loaded, hardware_decoding=True, prefer_surround=True, include_accessibility_audio=True)
            save_preferences(path, updated)
            self.assertEqual(load_preferences(path), updated)
            for field in ("hardware_decoding", "prefer_surround", "include_accessibility_audio"):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    replace(updated, **{field: "yes"}).validate()
