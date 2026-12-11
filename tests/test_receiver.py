import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from satip_desktop.local_backend import private_json
from satip_desktop.receiver import Receiver


class ReceiverTests(unittest.TestCase):
    def test_live_favourite_save_does_not_reconfigure_active_multiplex(self):
        selected = [{"service_uuid": "a" * 32, "name": "TV", "mux_uuid": "mux"}]
        channels = [{"uuid": "b" * 32, "services": ["a" * 32], "enabled": True, "epgauto": True}]
        self.api.grid.side_effect = lambda endpoint: {
            "channel/grid": channels, "mpegts/service/grid": [{"uuid": "a" * 32}],
            "mpegts/mux/grid": [{"uuid": "mux", "enabled": 1, "epg": 1, "scan_state": 0}]}[endpoint]
        self.api.request.return_value = {"streams": []}
        with patch("satip_desktop.receiver.candidate", return_value={"supported": True}):
            result = self.receiver.map_channels(selected, playback_safe=True)
        self.assertEqual(result, [("b" * 32, "TV")])
        self.api.save.assert_not_called()
        self.assertTrue(all(call.args[0] == "service/streams" for call in self.api.request.call_args_list))

    def test_empty_rescan_retains_saved_favourites_in_cached_catalogue(self):
        saved = {"service_uuid": "saved", "name": "Saved TV"}
        unused = {"service_uuid": "unused", "name": "Unused TV"}
        private_json(self.backend.directory / "channels.json", {"services": ["saved"]})
        private_json(self.backend.directory / "scan-results.json", {"channels": [unused, saved]})
        self.receiver.prepare = Mock(return_value="network")
        self.api.grid.return_value = []
        self.receiver.scan("frontend", 1, self.cancelled, lambda _: None)
        cache = json.loads((self.backend.directory / "scan-results.json").read_text())
        self.assertEqual(cache["channels"], [saved])

    def test_saved_services_retains_order(self):
        private_json(self.backend.directory / "channels.json", {"services": ["second", "first", "second"]})
        self.assertEqual(self.receiver.saved_services(), ["second", "first"])

    def test_saved_profile_epg_upgrade_does_not_scan_or_create_channels(self):
        channel = {"uuid": "channel", "enabled": True, "services": ["service"], "epgauto": False}
        service = {"uuid": "service", "multiplex_uuid": "mux"}
        mux = {"uuid": "mux", "enabled": 1, "epg": 0}
        self.api.grid.side_effect = lambda endpoint: {"channel/grid": [channel],
            "mpegts/service/grid": [service], "mpegts/mux/grid": [mux]}[endpoint]
        self.receiver.enable_epg(["channel"])
        self.api.save.assert_any_call(uuid="channel", epgauto=True)
        self.api.save.assert_any_call(uuid="mux", enabled=1, epg=1, scan_state=0)
        self.api.request.assert_not_called()

    def test_mapping_persists_chosen_order_and_enables_epg(self):
        selected = [{"service_uuid": name * 32, "name": name, "mux_uuid": "mux"} for name in ("b", "a")]
        services = [{"uuid": entry["service_uuid"]} for entry in selected]
        self.api.grid.side_effect = lambda endpoint: [] if endpoint == "channel/grid" else services
        self.api.request.side_effect = lambda endpoint, **kwargs: ({"streams": []} if endpoint == "service/streams"
            else {"uuid": kwargs["conf"]["name"] * 32})
        with patch("satip_desktop.receiver.candidate", return_value={"supported": True}):
            result = self.receiver.map_channels(selected)
        self.assertEqual(result, [("b" * 32, "b"), ("a" * 32, "a")])
        saved = json.loads((self.backend.directory / "channels.json").read_text())
        self.assertEqual(saved["services"], ["b" * 32, "a" * 32])
        self.api.save.assert_any_call(uuid="mux", enabled=1, epg=1, scan_state=0)
        self.assertTrue(all(call.kwargs["conf"]["epgauto"] for call in self.api.request.call_args_list
                            if call.args[0] == "channel/create"))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.backend = Mock()
        self.backend.directory = Path(self.temp.name)
        self.api = self.backend.api.return_value
        self.receiver = Receiver(self.backend, self.backend.directory / "tables")
        self.cancelled = threading.Event()

    def tearDown(self):
        self.temp.cleanup()

    def test_interrupted_mux_state_is_restored_before_next_operation(self):
        node = {"uuid": "a" * 32, "enabled": 0, "epg": 0, "scan_state": 0}
        private_json(self.receiver.journal, node)
        self.receiver.recover()
        self.api.save.assert_called_once_with(**node)
        self.assertFalse(self.receiver.journal.exists())

    def test_failed_recovery_keeps_journal_for_retry(self):
        private_json(self.receiver.journal, {"uuid": "a" * 32, "enabled": 0})
        self.api.save.side_effect = ValueError("Unavailable")
        with self.assertRaises(ValueError):
            self.receiver.recover()
        self.assertTrue(self.receiver.journal.exists())

    def test_cancel_restores_mux_without_publishing_channels(self):
        self.receiver.prepare = Mock(return_value="network")
        mux = {"uuid": "a" * 32, "network_uuid": "network", "enabled": 0, "epg": 2, "frequency": 11494000}
        self.api.grid.side_effect = lambda endpoint: [mux] if endpoint == "mpegts/mux/grid" else []
        def save(**node):
            if node.get("scan_state") == 1:
                self.cancelled.set()
        self.api.save.side_effect = save
        found = self.receiver.scan("frontend", 1, self.cancelled, lambda _: None)
        self.assertEqual(found, [])
        self.api.save.assert_any_call(uuid=mux["uuid"], enabled=0, epg=2, scan_state=0)
        self.assertFalse(self.receiver.journal.exists())
        self.assertFalse((self.backend.directory / "channels.json").exists())

    def test_only_satellite_frontends_are_exposed(self):
        def request(endpoint, **values):
            if values["uuid"] == "root":
                return [{"uuid": "server", "class": "satip_client", "text": "Tuner"}]
            return [{"uuid": "dvbs", "class": "satip_frontend_dvbs", "text": "DVB-S"},
                    {"uuid": "dvbt", "class": "satip_frontend_dvbt"}]
        self.api.request.side_effect = request
        self.assertEqual(self.receiver.tuners(), [("dvbs", "Tuner — DVB-S")])

    def test_legacy_profile_recovers_selected_frontend_and_satellite_input(self):
        root = self.backend.directory
        private_json(root / "source.json", {"url": "http://receiver/desc.xml"})
        private_json(root / "tvheadend/input/satip/adapters/device", {
            "device_uuid": "device", "frontends": {
                "DVB-S #1": {"enabled": False, "type": "DVB-S"},
                "DVB-S #2": {"enabled": True, "type": "DVB-S", "uuid": "b" * 32,
                              "satconf": [{"enabled": True, "position": 3, "networks": ["network"]}]}}})
        value = self.receiver.selection()
        self.assertEqual(value["frontend"], "b" * 32)
        self.assertEqual(value["position"], 3)
        self.assertEqual(value["device_uuid"], "device")
        self.backend.source = value["url"]
        self.receiver.remember(value["frontend"], value["name"], value["position"])
        restarted = Receiver(self.backend, root / "tables")
        self.assertEqual(restarted.selection(), value)

    def test_restart_finds_same_device_at_new_address_among_multiple_servers(self):
        saved = {"url": "http://old-address/desc.xml", "frontend": "tuner",
                 "device_uuid": "same-device", "name": "My tuner", "position": 2}
        private_json(self.backend.directory / "source.json", saved)
        servers = [{"udn": "uuid:other-device", "url": "http://other/desc.xml"},
                   {"udn": "uuid:same-device", "url": "http://new-address/desc.xml"}]
        with patch.object(self.receiver, "wait_tuners", side_effect=[[], [("tuner", "My tuner")]]), \
                patch("satip_desktop.receiver.search_servers", return_value=servers):
            result = self.receiver.connect(saved["url"], self.cancelled, Mock(), rediscover=True)
        self.assertEqual(result["url"], servers[1]["url"])
        self.assertEqual(result["tuners"], [("tuner", "My tuner")])
        self.backend.start.assert_called_with(servers[1]["url"], discover=True)
        self.assertEqual(self.receiver.selection(), saved)  # Connection alone never discards a saved choice.

    def test_restart_never_replaces_missing_saved_device_with_unrelated_server(self):
        saved = {"url": "http://saved/desc.xml", "frontend": "tuner", "device_uuid": "saved"}
        private_json(self.backend.directory / "source.json", saved)
        with patch.object(self.receiver, "wait_tuners", return_value=[]), \
                patch("satip_desktop.receiver.search_servers", return_value=[{"udn": "uuid:other", "url": "http://other/desc.xml"}]):
            result = self.receiver.connect(saved["url"], self.cancelled, Mock(), rediscover=True)
        self.assertFalse(result["tuners"])
        self.backend.start.assert_called_once_with(saved["url"], discover=True)
        self.assertEqual(self.receiver.selection(), saved)

    def scan_fixture(self, result=1):
        self.receiver.prepare = Mock(return_value="network")
        muxes = [{"uuid": str(i) * 32, "network_uuid": "network", "frequency": 11494000 + i,
                  "enabled": 0, "epg": 0, "scan_state": 0, "scan_last": 9999999999,
                  "scan_result": result} for i in (1, 2)]
        services = [{"uuid": name * 32, "multiplex_uuid": mux["uuid"], "svcname": name,
                     "encrypted": False, "enabled": True} for name, mux in zip(("a", "b"), muxes)]
        self.api.grid.side_effect = lambda endpoint: muxes if endpoint == "mpegts/mux/grid" else services
        self.api.request.return_value = {"streams": [{"type": "H264"},
                                                     {"type": "AC3", "language": "ger", "audio_type": 0, "pid": 42}]}
        cancelled = Mock()
        cancelled.is_set.return_value = False
        cancelled.wait.return_value = False
        return muxes, cancelled

    def test_scan_publishes_channels_before_next_frequency_and_restores_each_mux(self):
        muxes, cancelled = self.scan_fixture()
        events = []
        def save(**node):
            if node.get("scan_state") == 1 and node["uuid"] == muxes[1]["uuid"]:
                self.assertTrue(any(len(event.get("channels", [])) == 1 for event in events))
        self.api.save.side_effect = save
        result = self.receiver.scan("frontend", 1, cancelled, events.append)
        self.assertEqual([entry["name"] for entry in result], ["a", "b"])
        self.assertEqual(events[-1]["phase"], "complete")
        self.assertEqual(events[-1]["completed"], 2)
        self.assertEqual(events[-1]["failed"], 0)
        for mux in muxes:
            self.api.save.assert_any_call(uuid=mux["uuid"], enabled=0, epg=0, scan_state=0)
        self.assertFalse(self.receiver.journal.exists())

    def test_scan_and_mapping_accept_non_german_channels_and_cache_languages(self):
        _, cancelled = self.scan_fixture()
        self.api.request.return_value = {"streams": [{"type": "H264"},
            {"type": "AC3", "language": "eng", "audio_type": 0, "pid": 42},
            {"type": "AAC", "language": "fre", "audio_type": 0, "pid": 43}]}
        result = self.receiver.scan("frontend", 1, cancelled, Mock())
        self.assertEqual(len(result), 2)
        cache = json.loads((self.backend.directory / "scan-results.json").read_text())
        self.assertTrue(all(entry["languages"] == ["eng", "fra"] for entry in cache["channels"]))
        services = [{"uuid": entry["service_uuid"], "multiplex_uuid": entry["mux_uuid"],
                     "enabled": True, "encrypted": False} for entry in result]
        self.api.grid.side_effect = lambda endpoint: [] if endpoint == "channel/grid" else services
        streams = self.api.request.return_value
        self.api.request.side_effect = lambda endpoint, **kwargs: streams if endpoint == "service/streams" else {"uuid": "channel"}
        self.assertEqual(self.receiver.map_channels(result[:1]), [("channel", "a")])

    def test_failed_or_timed_out_frequencies_do_not_publish_cached_channels(self):
        for timeout, result in ((60, 2), (0, 1)):
            with self.subTest(timeout=timeout):
                _, cancelled = self.scan_fixture(result)
                events = []
                found = self.receiver.scan("frontend", 1, cancelled, events.append, mux_timeout=timeout)
                self.assertEqual(found, [])
                self.assertEqual(events[-1]["failed"], 2)
                self.assertIn("could not be read", events[-1]["message"])

    def test_cancelled_scan_keeps_only_channels_found_so_far_and_restores_mux(self):
        muxes, cancelled = self.scan_fixture()
        events = []
        def progress(event):
            events.append(event)
            if event.get("completed") == 1:
                cancelled.is_set.return_value = True
        found = self.receiver.scan("frontend", 1, cancelled, progress)
        self.assertEqual([entry["name"] for entry in found], ["a"])
        self.assertEqual(events[-1]["phase"], "cancelled")
        self.assertEqual(events[-1]["completed"], 1)
        self.assertFalse(self.receiver.journal.exists())
        self.assertFalse((self.backend.directory / "channels.json").exists())
