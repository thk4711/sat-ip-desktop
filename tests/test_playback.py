import unittest

from satip_desktop.playback import media_tracks


def tracks(codec="h264", language="deu"):
    return [{"type": "video", "id": 1, "codec": codec, "demux-w": 1920, "demux-h": 1080},
            {"type": "audio", "id": 2, "codec": "mp2", "lang": language,
             "visual-impaired": False, "hearing-impaired": False, "external": False,
             "src-id": 301, "demux-channel-count": 2}]


class MediaPolicyTests(unittest.TestCase):
    def test_h264_and_mpeg2_normal_german_audio(self):
        for codec in ("h264", "mpeg2video"):
            self.assertEqual(media_tracks(tracks(codec)), (1, 2))

    def test_unsupported_video_and_missing_audio_fail_closed(self):
        for items in (tracks("hevc"), [], tracks()[:1]):
            with self.assertRaises(ValueError):
                media_tracks(items)
        items = tracks()
        items[0]["demux-w"] = 3840
        with self.assertRaises(ValueError):
            media_tracks(items)

    def test_accessibility_is_rejected_and_ties_use_lowest_pid(self):
        items = tracks()
        items[1]["hearing-impaired"] = True
        with self.assertRaises(ValueError):
            media_tracks(items)
        items = tracks()
        items.append({**items[1], "id": 3, "src-id": 302})
        self.assertEqual(media_tracks(list(reversed(items))), (1, 2))

    def test_language_preference_aliases_and_fallback(self):
        items = tracks(language="ger")
        items.append({**items[1], "id": 3, "src-id": 302, "lang": "en"})
        self.assertEqual(media_tracks(items, ["eng", "deu"]), (1, 3))
        self.assertEqual(media_tracks(items, ["deu", "eng"]), (1, 2))
        self.assertEqual(media_tracks(items, ["fra"]), (1, 2))
        self.assertEqual(media_tracks(tracks(language=None)), (1, 2))
        self.assertEqual(media_tracks(tracks(language="eng")), (1, 2))
