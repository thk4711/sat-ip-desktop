from datetime import datetime
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from satip_desktop.epg import (ProgrammeGuide, programme_events, programme_text,
                               load_cache, bounded_cache, MAX_CACHE_BYTES)


APP = QApplication.instance() or QApplication([])


class ProgrammeTests(unittest.TestCase):
    def test_query_is_bounded_sorted_and_rejects_malformed_events(self):
        api = Mock()
        valid = {"title": "A programme", "start": 1000, "stop": 2000}
        api.request.return_value = {"entries": [None, {}, valid,
            {**valid, "start": True}, {**valid, "stop": float("inf")},
            {**valid, "title": []}, {**valid, "stop": 500},
            {"title": "  Next  programme\n", "start": 2000, "stop": 3000}]}
        self.assertEqual(programme_events(api, "channel"), [valid,
                         {"title": "Next programme", "start": 2000, "stop": 3000}])
        api.request.assert_called_once_with("epg/events/grid", channel="channel", limit=8, sort="start", dir="ASC")

    def test_current_next_rollover_and_missing_data(self):
        start = datetime(2026, 11, 27, 20, 15).timestamp()
        events = [{"title": "Current", "start": start, "stop": start + 5400},
                  {"title": "Next", "start": start + 5400, "stop": start + 7200}]
        self.assertEqual(programme_text(events, start + 10),
                         ("20:15–21:45 · Current", "Next: 21:45–22:15 · Next"))
        self.assertEqual(programme_text(events, start + 5400),
                         ("21:45–22:15 · Next", "Next programme information unavailable"))
        self.assertEqual(programme_text([], start)[0], "Programme information unavailable")
        self.assertEqual(programme_text(events[1:], start)[1], "Next: 21:45–22:15 · Next")

    def test_overnight_programme_displays_end_date(self):
        start = datetime(2026, 11, 27, 23, 30).timestamp()
        event = {"title": "Late show", "start": start, "stop": start + 7200}
        self.assertIn("28 Nov 01:30", programme_text([event], start)[0])

    def test_switch_discards_old_response_and_queries_latest_channel(self):
        backend = Mock()
        entered, release = threading.Event(), threading.Event()
        def query(api, channel):
            if channel == "old":
                entered.set()
                release.wait(2)
            return [{"title": channel, "start": 1000, "stop": 2000}]
        guide = ProgrammeGuide()
        try:
            with (patch("satip_desktop.epg.programme_events", side_effect=query),
                  patch("satip_desktop.epg.time.time", return_value=1500)):
                guide.select(backend, "old")
                self.assertTrue(entered.wait(2))
                guide.select(backend, "new")
                self.assertEqual(guide.events, [])
                release.set()
                guide.worker.join(2)
                APP.processEvents()
                if guide.worker is not None:
                    guide.worker.join(2)
                APP.processEvents()
                self.assertEqual(guide.events[0]["title"], "new")
        finally:
            release.set()
            guide.close()
            if guide.worker is not None:
                guide.worker.join(2)
            APP.processEvents()

    def test_failure_and_close_do_not_leave_stale_programme(self):
        backend = Mock()
        backend.api.return_value.request.side_effect = ValueError("Backend unavailable")
        guide = ProgrammeGuide()
        guide.select(backend, "channel")
        guide.worker.join(2)
        APP.processEvents()
        self.assertEqual(guide.events, [])
        guide.select(None, "")
        self.assertEqual(guide.events, [])
        guide.close()
        self.assertFalse(guide.timer.isActive())
        guide.tick()
        self.assertIsNone(guide.worker)

    def test_cache_survives_restart_and_empty_or_failed_queries(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory))
            now = datetime(2026, 11, 27, 20, 30).timestamp()
            rows = [{"title": "Current", "start": now - 100, "stop": now + 100},
                    {"title": "Next", "start": now + 100, "stop": now + 200}]
            backend.api.return_value.request.return_value = {"entries": rows}
            with patch("satip_desktop.epg.time.time", return_value=now):
                guide = ProgrammeGuide()
                guide.select(backend, "channel")
                guide.worker.join(2)
                APP.processEvents()
                self.assertEqual(guide.events, rows)
                path = backend.directory / "epg-cache.json"
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(json.loads(path.read_text())["channels"]["channel"], rows)
                guide.close()
                backend.api.return_value.request.side_effect = ValueError("Unavailable")
                restarted = ProgrammeGuide()
                restarted.select(backend, "channel")
                self.assertEqual(restarted.events, rows)  # Available before the backend responds.
                restarted.worker.join(2)
                APP.processEvents()
                self.assertEqual(restarted.events, rows)
                backend.api.return_value.request.side_effect = None
                backend.api.return_value.request.return_value = {"entries": []}
                restarted.next_query["channel"] = 0
                restarted.tick()
                restarted.worker.join(2)
                APP.processEvents()
                self.assertEqual(restarted.events, rows)
                restarted.close()
            self.assertEqual(load_cache(path, ["channel"], now + 300)["channel"], [])

    def test_cache_rejects_corrupt_or_oversized_files_and_unrelated_channels(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            for content in ("bad json", "[]", json.dumps({"version": 2, "channels": {}}),
                            " " * (MAX_CACHE_BYTES + 1)):
                path.write_text(content)
                self.assertEqual(load_cache(path, ["selected"], 1000), {})
            path.write_text(json.dumps({"version": 1, "channels": {
                "other": [{"title": "Other", "start": 1000, "stop": 2000}],
                "selected": [{"title": "Expired", "start": 10, "stop": 20}]}}))
            self.assertEqual(load_cache(path, ["selected"], 1000), {"selected": []})

    def test_cache_write_failure_does_not_stop_metadata_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory))
            now = datetime.now().timestamp()
            event = {"title": "Current", "start": now - 100, "stop": now + 100}
            backend.api.return_value.request.return_value = {"entries": [event]}
            guide = ProgrammeGuide()
            with patch("satip_desktop.epg.private_json", side_effect=OSError("Read only")):
                guide.select(backend, "channel")
                guide.worker.join(2)
                APP.processEvents()
            self.assertEqual(guide.events, [event])
            guide.close()

    def test_disk_cache_budget_keeps_requested_channel(self):
        rows = [{"title": "Ü" * 500, "start": 1000, "stop": 2000}] * 8
        cache = {str(i): rows for i in range(500)}
        stored = bounded_cache(cache, "499")
        self.assertIn("499", stored)
        self.assertLessEqual(len(json.dumps({"version": 1, "channels": stored}).encode()), MAX_CACHE_BYTES)

    def test_background_queries_do_not_starve_later_favourites(self):
        backend = Mock()
        guide = ProgrammeGuide()
        clock = [0]
        with (patch("satip_desktop.epg.time.monotonic", side_effect=lambda: clock[0]),
              patch("satip_desktop.epg.programme_events", return_value=[]) as query):
            guide.configure(backend, ["A", "B", "C"])
            guide.tick()
            guide.worker.join(2)
            APP.processEvents()
            clock[0] = 200  # A is due again, but B/C have never been queried.
            guide.tick()
            guide.worker.join(2)
            APP.processEvents()
            self.assertEqual([call.args[1] for call in query.call_args_list], ["A", "B"])
            guide.close()
