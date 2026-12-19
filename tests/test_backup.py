import json
import os
from pathlib import Path
import tempfile
import unittest

from satip_desktop.backup import (
    BACKUP_FORMAT,
    BACKUP_VERSION,
    export_backup,
    load_backup,
    match_favourites,
)
from satip_desktop.config import Connection, Preferences


class BackupTests(unittest.TestCase):
    def test_export_and_import_roundtrip_omits_credentials(self):
        prefs = Preferences(
            connection=Connection(channel_uuid="a" * 32, username="secret-user"),
            volume=75, mute=True, timeshift_enabled=False, timeshift_gib=12,
            all_languages=False, audio_languages=["eng", "deu"],
            prefer_surround=True, include_accessibility_audio=True, hardware_decoding=True,
        )
        source = {
            "url": "http://192.168.1.20:38400/description.xml",
            "position": 2,
            "satellites": {"1": "19.2E", "2": "13.0E"},
        }
        favs = [
            {"service_uuid": "1" * 32, "name": "Das Erste HD", "satellite": "19.2E"},
            {"service_uuid": "2" * 32, "name": "RAI 1 HD", "satellite": "13.0E"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "backup.json"
            export_backup(path, prefs, source, favs)
            raw_text = path.read_text()
            self.assertNotIn("secret-user", raw_text)
            self.assertNotIn("password", raw_text)
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            loaded = load_backup(path)
            self.assertEqual(loaded["preferences"].volume, 75)
            self.assertTrue(loaded["preferences"].mute)
            self.assertFalse(loaded["preferences"].timeshift_enabled)
            self.assertEqual(loaded["preferences"].timeshift_gib, 12)
            self.assertEqual(loaded["preferences"].audio_languages, ["eng", "deu"])
            self.assertTrue(loaded["preferences"].prefer_surround)
            self.assertTrue(loaded["preferences"].include_accessibility_audio)
            self.assertTrue(loaded["preferences"].hardware_decoding)
            self.assertEqual(loaded["source"]["url"], source["url"])
            self.assertEqual(loaded["source"]["position"], 2)
            self.assertEqual(loaded["source"]["satellites"], {"1": "19.2E", "2": "13.0E"})
            self.assertEqual(len(loaded["favourites"]), 2)

    def test_match_favourites_prefers_uuid_then_name_and_satellite(self):
        candidates = [
            {"service_uuid": "u1", "name": "Arte HD", "satellite": "19.2E"},
            {"service_uuid": "u2", "name": "Arte HD", "satellite": "13.0E"},
            {"service_uuid": "u3", "name": "ZDF HD", "satellite": "19.2E"},
        ]
        imported = [
            {"service_uuid": "u3", "name": "Old ZDF Name"},
            {"service_uuid": "different-uuid", "name": "arte hd", "satellite": "13.0E"},
            {"service_uuid": "missing", "name": "Gone TV"},
        ]
        matched, missing = match_favourites(imported, candidates)
        self.assertEqual([c["service_uuid"] for c in matched], ["u3", "u2"])
        self.assertEqual(missing, ["Gone TV"])

    def test_rejects_malformed_oversized_symlink_and_unsafe_backups(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Symlink rejected on both export and load.
            target = root / "real.json"
            target.write_text("{}")
            link = root / "link.json"
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                export_backup(link, Preferences(), {}, [])
            with self.assertRaises(ValueError):
                load_backup(link)

            # Oversized file rejected.
            big = root / "big.json"
            big.write_text(" " * (260 * 1024))
            with self.assertRaises(ValueError):
                load_backup(big)

            # Bad payloads rejected.
            bad_payloads = [
                {"format": "wrong", "version": 1},
                {"format": BACKUP_FORMAT, "version": 99},
                {"format": BACKUP_FORMAT, "version": BACKUP_VERSION, "password": "secret"},
                {"format": BACKUP_FORMAT, "version": BACKUP_VERSION, "preferences": {"unknown": True}},
                {"format": BACKUP_FORMAT, "version": BACKUP_VERSION, "source": {"url": "http://u:p@192.168.1.1/desc.xml"}},
                {"format": BACKUP_FORMAT, "version": BACKUP_VERSION, "source": {"satellites": {"9": "19.2E"}}},
            ]
            for idx, payload in enumerate(bad_payloads):
                p = root / f"bad-{idx}.json"
                p.write_text(json.dumps(payload))
                with self.subTest(idx=idx), self.assertRaises(ValueError):
                    load_backup(p)
