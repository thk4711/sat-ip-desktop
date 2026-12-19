from datetime import datetime
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from satip_desktop.epg import (
    EPG_WINDOW_SECONDS,
    MAX_CACHE_BYTES,
    MAX_EVENTS_PER_CHANNEL,
    ProgrammeGuide,
    bounded_cache,
    event_genres,
    event_synopsis,
    genre_name,
    live_events,
    load_cache,
    programme_events,
    programme_text,
    search_events,
)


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
        api.request.assert_called_once_with(
            "epg/events/grid", channel="channel", limit=MAX_EVENTS_PER_CHANNEL, sort="start", dir="ASC"
        )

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
        rows = [{"title": "Ü" * 500, "description": "Ä" * 1000, "start": 1000, "stop": 2000}] * 16
        cache = {str(i): rows for i in range(500)}
        stored = bounded_cache(cache, "499")
        self.assertIn("499", stored)
        self.assertLess(len(stored), len(cache))
        self.assertLessEqual(len(json.dumps({"version": 1, "channels": stored}).encode()), MAX_CACHE_BYTES)

    def test_event_metadata_sanitizes_descriptions_subtitles_and_genres(self):
        api = Mock()
        api.request.return_value = {"entries": [{
            "start": 1000,
            "stop": 4600,
            "title": "  Tatort\x07 ",
            "subtitle": "  Folge\n 123 ",
            "summary": "Short lead-in.\r\n\r\nSecond line.",
            "description": "Line one\x01.\n\n\n\nLine two.",
            "genre": [0x11, True, 0, 0x100, "bad", 0x11, 0x23],
        }]}
        events = programme_events(api, "ch")
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["title"], "Tatort")
        self.assertEqual(event["subtitle"], "Folge 123")
        self.assertEqual(event["summary"], "Short lead-in.\n\nSecond line.")
        self.assertEqual(event["description"], "Line one.\n\nLine two.")
        self.assertEqual(event["genre"], [0x11, 0x23])
        self.assertEqual(genre_name(0x11), "Detective / Thriller")
        self.assertEqual(genre_name(0x11, major_only=True), "Movie / Drama")
        self.assertEqual(genre_name(0x1F), "Movie / Drama")
        self.assertEqual(genre_name(0), "")
        self.assertEqual(event_genres(event), ["Detective / Thriller", "Documentary"])

    def test_synopsis_combines_or_deduplicates_summary_and_description(self):
        self.assertEqual(
            event_synopsis({"start": 1, "stop": 2, "title": "A", "summary": "Intro", "description": "Intro and more."}),
            "Intro and more.",
        )
        self.assertEqual(
            event_synopsis({"start": 1, "stop": 2, "title": "A", "summary": "Lead.", "description": "Full body."}),
            "Lead.\n\nFull body.",
        )
        self.assertEqual(event_synopsis({"start": 1, "stop": 2, "title": "A"}), "")

    def test_live_events_enforces_48_hour_horizon_and_event_cap(self):
        now = 1_700_000_000
        rows = [
            {"start": now - 600, "stop": now - 1, "title": "Expired"},
            {"start": now - 100, "stop": now + 1800, "title": "Live"},
            {"start": now + EPG_WINDOW_SECONDS - 60, "stop": now + EPG_WINDOW_SECONDS + 1800, "title": "Within 48h"},
            {"start": now + EPG_WINDOW_SECONDS + 60, "stop": now + EPG_WINDOW_SECONDS + 3600, "title": "Too far"},
        ]
        kept = live_events(rows, now)
        self.assertEqual([e["title"] for e in kept], ["Live", "Within 48h"])
        many = [{"start": now + i * 600, "stop": now + (i + 1) * 600, "title": f"Show {i}"} for i in range(120)]
        self.assertEqual(len(live_events(many, now)), MAX_EVENTS_PER_CHANNEL)

    def test_search_events_matches_descriptions_genres_and_sorts_live_first(self):
        now = 1_700_000_000
        catalogue = [("a", "Das Erste HD"), ("b", "arte HD")]
        cache = {
            "a": [
                {"start": now - 300, "stop": now + 900, "title": "Tagesschau", "genre": [0x20]},
                {"start": now + 3600, "stop": now + 7200, "title": "Tatort",
                 "subtitle": "Berlin", "description": "Detective investigates a mysterious Alpine case.",
                 "genre": [0x11]},
            ],
            "b": [
                {"start": now - 100, "stop": now + 1200, "title": "Alpenpanorama",
                 "summary": "Alpine peaks at sunrise.", "genre": [0x23]},
            ],
        }
        alpine = search_events(catalogue, cache, "alpine", now)
        self.assertEqual([m["event"]["title"] for m in alpine], ["Alpenpanorama", "Tatort"])
        self.assertTrue(alpine[0]["live"])
        self.assertFalse(alpine[1]["live"])
        news = search_events(catalogue, cache, "", now, genre_major=0x2)
        self.assertEqual([m["event"]["title"] for m in news], ["Tagesschau", "Alpenpanorama"])
        by_channel = search_events(catalogue, cache, "arte sunrise", now)
        self.assertEqual([m["channel_uuid"] for m in by_channel], ["b"])

    def test_request_refresh_sweeps_all_favourites_without_background_throttle(self):
        backend = Mock()
        guide = ProgrammeGuide()
        clock = [10.0]
        with (patch("satip_desktop.epg.time.monotonic", side_effect=lambda: clock[0]),
              patch("satip_desktop.epg.programme_events", return_value=[]) as query):
            guide.configure(backend, ["A", "B", "C"])
            guide.request_refresh()
            for _ in range(4):
                if guide.worker is not None:
                    guide.worker.join(2)
                APP.processEvents()
            self.assertEqual([call.args[1] for call in query.call_args_list], ["A", "B", "C"])
            guide.close()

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

    def test_fast_refresh_coalesces_cache_writes_including_empty_final_channel(self):
        from satip_desktop.local_backend import private_json as real_private_json
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory))
            now = datetime(2026, 11, 27, 20, 30).timestamp()
            payloads = {
                "A": [{"title": "Show A", "start": now - 100, "stop": now + 900}],
                "B": [{"title": "Show B", "start": now - 100, "stop": now + 900}],
                "C": [],
            }
            guide = ProgrammeGuide()
            try:
                with (patch("satip_desktop.epg.time.time", return_value=now),
                      patch("satip_desktop.epg.time.monotonic", return_value=10.0),
                      patch("satip_desktop.epg.programme_events", side_effect=lambda _api, ch: payloads[ch]),
                      patch("satip_desktop.epg.private_json", wraps=real_private_json) as persist):
                    guide.configure(backend, ["A", "B", "C"])
                    guide.request_refresh()
                    for _ in range(5):
                        if guide.worker is not None:
                            guide.worker.join(2)
                        APP.processEvents()
                    self.assertEqual(persist.call_count, 1)
                saved = json.loads((Path(directory) / "epg-cache.json").read_text())["channels"]
                self.assertEqual(saved["A"][0]["title"], "Show A")
                self.assertEqual(saved["B"][0]["title"], "Show B")
            finally:
                guide.close()

    def test_close_flushes_dirty_cache_from_interrupted_fast_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = Mock(directory=Path(directory))
            now = datetime(2026, 11, 27, 20, 30).timestamp()
            entered, release = threading.Event(), threading.Event()
            def query(_api, ch):
                if ch == "A":
                    return [{"title": "Show A", "start": now - 100, "stop": now + 900}]
                entered.set()
                release.wait(2)
                return []
            guide = ProgrammeGuide()
            try:
                with (patch("satip_desktop.epg.time.time", return_value=now),
                      patch("satip_desktop.epg.time.monotonic", return_value=10.0),
                      patch("satip_desktop.epg.programme_events", side_effect=query)):
                    guide.configure(backend, ["A", "B"])
                    guide.request_refresh()
                    guide.worker.join(2)
                    APP.processEvents()
                    self.assertTrue(entered.wait(2))
                    path = Path(directory) / "epg-cache.json"
                    self.assertFalse(path.exists())
                    guide.close()
                    self.assertTrue(path.exists())
                    saved = json.loads(path.read_text())["channels"]
                    self.assertEqual(saved["A"][0]["title"], "Show A")
            finally:
                release.set()
                if guide.worker is not None:
                    guide.worker.join(2)
                APP.processEvents()

    def test_active_channel_epg_arrival_retries_faster_and_sweeps_missing_favourites(self):
        backend = Mock(directory=None)
        now = datetime(2026, 11, 27, 20, 30).timestamp()
        clock = [10.0]
        arrived = [False]
        def query(_api, ch):
            if ch == "A":
                return [{"title": "Live A", "start": now - 100, "stop": now + 900}] if arrived[0] else []
            if ch == "B":
                return [{"title": "Live B", "start": now - 100, "stop": now + 900}] if arrived[0] else []
            return [{"title": "Live C", "start": now - 100, "stop": now + 900}]
        guide = ProgrammeGuide()
        try:
            with (patch("satip_desktop.epg.time.time", return_value=now),
                  patch("satip_desktop.epg.time.monotonic", side_effect=lambda: clock[0]),
                  patch("satip_desktop.epg.programme_events", side_effect=query) as mock_query):
                guide.configure(backend, ["A", "B", "C"])
                guide.cache["C"] = [{"title": "Live C", "start": now - 100, "stop": now + 900}]
                guide.next_query = {"A": 0, "B": 130.0, "C": 130.0}
                guide.select(backend, "A")
                guide.worker.join(2)
                APP.processEvents()
                # Missing EPG on active channel retries in 10s rather than 30s.
                self.assertEqual(guide.next_query["A"], 20.0)
                self.assertEqual([call.args[1] for call in mock_query.call_args_list], ["A"])

                # When broadcast EPG arrives on A, B (missing) is swept immediately while C (cached) is skipped.
                arrived[0] = True
                clock[0] = 20.0
                guide.tick()
                for _ in range(4):
                    if guide.worker is not None:
                        guide.worker.join(2)
                    APP.processEvents()
                self.assertEqual(guide.next_query["A"], 50.0)
                self.assertEqual([call.args[1] for call in mock_query.call_args_list], ["A", "A", "B"])
                self.assertEqual(guide.for_channel("A")[0]["title"], "Live A")
                self.assertEqual(guide.for_channel("B")[0]["title"], "Live B")
        finally:
            guide.close()
