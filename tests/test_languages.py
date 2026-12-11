from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest

from satip_desktop.core.backend import candidate as appliance_candidate
from satip_desktop.core.audio import choose_track
from satip_desktop.config import Preferences, load_preferences, save_preferences
from satip_desktop.languages import normalize_language, language_counts
from satip_desktop.receiver import candidate


class LanguagePolicyTests(unittest.TestCase):
    def service(self):
        return {"uuid": "service", "multiplex_uuid": "mux", "svcname": "TV",
                "enabled": True, "encrypted": False}

    def streams(self):
        return [{"type": "H264", "width": 1920, "height": 1080},
                {"type": "MPEG2AUDIO", "language": "eng", "audio_type": 0, "pid": 42},
                {"type": "AC3", "language": "fre", "audio_type": 0, "pid": 43},
                {"type": "AAC", "audio_type": 0, "pid": 44}]

    def test_desktop_retains_all_eligible_audio_and_appliance_stays_german_only(self):
        result = candidate(self.service(), self.streams())
        self.assertEqual(result["languages"], ["eng", "fra", "und"])
        self.assertEqual({track["pid"] for track in result["audio_tracks"]}, {42, 43, 44})
        self.assertIsNone(appliance_candidate(self.service(), self.streams()))
        streams = self.streams()
        streams[1]["language"] = "ger"
        self.assertNotIn("audio_tracks", appliance_candidate(self.service(), streams))
        self.assertNotIn("languages", appliance_candidate(self.service(), streams))

    def test_encryption_unsupported_video_and_accessibility_stay_excluded(self):
        for changes in ({"encrypted": True}, {"encrypted": None}, {"caid": [1]}, {"enabled": False}):
            self.assertIsNone(candidate({**self.service(), **changes}, self.streams()))
        self.assertIsNone(candidate(self.service(), self.streams() + [{"type": "CA"}]))
        self.assertIsNone(candidate(self.service(), [{"type": "HEVC"}, *self.streams()[1:]]))
        streams = self.streams()
        for track in streams[1:]:
            track["audio_type"] = 3
        self.assertIsNone(candidate(self.service(), streams))

    def test_aliases_unknown_tags_and_overlapping_counts(self):
        for alias in ("de", "ger", " DEU "):
            self.assertEqual(normalize_language(alias), "deu")
        self.assertEqual(normalize_language("fre"), "fra")
        self.assertEqual(normalize_language("tib"), "bod")
        self.assertEqual(normalize_language("bo"), "bod")
        for value in (None, "", "und", "mul", "invalid", 42):
            self.assertEqual(normalize_language(value), "und")
        self.assertEqual(normalize_language("qaa"), "qaa")
        self.assertEqual(language_counts([{"languages": ["deu", "eng", "eng"]},
                                         {"languages": ["eng"]}, {}]), {"deu": 2, "eng": 2})

    def test_appliance_track_selection_still_rejects_other_languages_and_ties(self):
        track = {"type": "audio", "lang": "eng", "codec": "mp2", "src-id": 42,
                 "visual-impaired": False, "hearing-impaired": False, "external": False}
        self.assertIsNone(choose_track([track], None, False))
        track["lang"] = "deu"
        self.assertIsNone(choose_track([track, {**track, "src-id": 43}], None, False))

    def test_preferences_roundtrip_migration_and_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preferences.json"
            prefs = Preferences(audio_languages=["eng", "fra", "und"])
            save_preferences(path, prefs)
            self.assertEqual(load_preferences(path), prefs)
            old = asdict(Preferences())
            del old["all_languages"], old["audio_languages"]
            path.write_text(json.dumps(old))
            self.assertEqual(load_preferences(path).audio_languages, ["deu"])
            for invalid in ([], ["ger"], ["eng", "eng"], [None], "eng"):
                with self.assertRaises(ValueError):
                    Preferences(audio_languages=invalid).validate()
            Preferences(all_languages=True, audio_languages=[]).validate()
