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
                     "encrypted": False, "enabled": True} for name, mux in zip(("a", "b"), muxes, strict=True)]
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

    def _write_table(self, name, records):
        self.receiver.tables.mkdir(parents=True, exist_ok=True)
        lines = []
        for idx, rec in enumerate(records):
            lines.append(f"[S{idx}]")
            for k, v in rec.items():
                lines.append(f"\t{k} = {v}")
        (self.receiver.tables / name).write_text("\n".join(lines) + "\n")

    def test_satellite_indexing_and_transponder_loading_for_multiple_positions(self):
        from satip_desktop.core.satellites import available_satellites, transponders
        self._write_table("Astra-1KR-19.2E", [
            {"DELIVERY_SYSTEM": "DVBS2", "FREQUENCY": "11494000", "POLARIZATION": "HORIZONTAL", "SYMBOL_RATE": "22000000"},
            {"DELIVERY_SYSTEM": "DVBS2", "FREQUENCY": "20100000", "POLARIZATION": "HORIZONTAL", "SYMBOL_RATE": "22000000"},
        ])
        self._write_table("Hotbird-13B-13.0E", [
            {"DELIVERY_SYSTEM": "DVBS", "FREQUENCY": "10992000", "POLARIZATION": "VERTICAL", "SYMBOL_RATE": "27500000"},
        ])
        self._write_table("Hotbird-13C-13.0E", [
            {"DELIVERY_SYSTEM": "DVBS", "FREQUENCY": "10992000", "POLARIZATION": "VERTICAL", "SYMBOL_RATE": "27500000"},
            {"DELIVERY_SYSTEM": "DVBS2", "FREQUENCY": "11766000", "POLARIZATION": "VERTICAL", "SYMBOL_RATE": "29900000"},
        ])
        self._write_table("CustomSat-45.0E", [
            {"DELIVERY_SYSTEM": "DVBS", "FREQUENCY": "11555000", "POLARIZATION": "VERTICAL", "SYMBOL_RATE": "30000000"},
        ])
        sats = available_satellites(self.receiver.tables)
        self.assertEqual([s["id"] for s in sats], ["19.2E", "13.0E", "45.0E"])
        self.assertEqual(sats[0]["label"], "Astra 19.2°E")
        self.assertEqual(sats[1]["label"], "Hotbird 13.0°E")
        self.assertEqual(sats[2]["label"], "CustomSat 45.0°E")
        astra_muxes = transponders(self.receiver.tables, "19.2E")
        self.assertEqual(len(astra_muxes), 1)
        self.assertEqual(astra_muxes[0]["frequency"], 11494000)
        hotbird_muxes = transponders(self.receiver.tables, "13.0E")
        self.assertEqual({m["frequency"] for m in hotbird_muxes}, {10992000, 11766000})

    def test_per_input_satellite_persistence_and_multi_diseqc_prepare(self):
        self._write_table("Hotbird-13.0E", [
            {"DELIVERY_SYSTEM": "DVBS", "FREQUENCY": "10992000", "POLARIZATION": "VERTICAL", "SYMBOL_RATE": "27500000"},
        ])
        self.backend.source = "http://192.168.1.20:38400/desc.xml"
        self.receiver.remember("fe1", "Tuner 1", 1, satellite="19.2E")
        self.receiver.remember("fe1", "Tuner 1", 2, satellite="13.0E")
        saved = self.receiver.selection()
        self.assertEqual(saved["satellites"], {"1": "19.2E", "2": "13.0E"})
        self.assertEqual(self.receiver.satellite_for(1), "19.2E")
        self.assertEqual(self.receiver.satellite_for(2), "13.0E")
        self.assertEqual(self.receiver.satellite_for(3), "19.2E")

        existing_networks = [{"uuid": "net-192", "networkname": "SAT-IP Desktop Astra 19.2E"}]
        self.api.grid.side_effect = lambda endpoint: {
            "status/subscriptions": [],
            "mpegts/network/grid": existing_networks,
            "mpegts/mux/grid": [],
        }[endpoint]

        def request(endpoint, **kwargs):
            if endpoint == "hardware/tree" and kwargs["uuid"] == "root":
                return [{"uuid": "srv", "class": "satip_client", "text": "Tuner"}]
            if endpoint == "hardware/tree" and kwargs["uuid"] == "srv":
                return [{"uuid": "fe1", "class": "satip_frontend_dvbs", "text": "DVB-S"}]
            if endpoint == "hardware/tree" and kwargs["uuid"] == "fe1":
                return [
                    {"uuid": "sat1", "params": [{"id": "position", "value": 1}]},
                    {"uuid": "sat2", "params": [{"id": "position", "value": 2}]},
                ]
            if endpoint == "mpegts/network/create":
                self.assertEqual(kwargs["conf"]["networkname"], "SAT-IP Desktop 13.0E")
                self.assertEqual(kwargs["conf"]["orbital_pos"], "13.0E")
                return {"uuid": "net-130"}
            return {}

        self.api.request.side_effect = request
        network = self.receiver.prepare("fe1", 2, satellite="13.0E")
        self.assertEqual(network, "net-130")
        self.api.save.assert_any_call(uuid="fe1", positions=2)
        self.api.save.assert_any_call(uuid="sat1", enabled=True, networks=["net-192"])
        self.api.save.assert_any_call(uuid="sat2", enabled=True, networks=["net-130"])

    def test_scanning_second_satellite_preserves_first_satellite_catalogue(self):
        astra_ch = {"service_uuid": "astra-1", "name": "ARD", "satellite": "19.2E"}
        private_json(self.backend.directory / "scan-results.json", {"channels": [astra_ch]})
        _, cancelled = self.scan_fixture()
        result = self.receiver.scan("frontend", 2, cancelled, Mock(), satellite="13.0E")
        self.assertTrue(all(item["satellite"] == "13.0E" and item["position"] == 2 for item in result))
        cache = json.loads((self.backend.directory / "scan-results.json").read_text())
        ids = {entry["service_uuid"] for entry in cache["channels"]}
        self.assertIn("astra-1", ids)
        self.assertEqual(len(ids), 3)

    def test_scan_polls_single_mux_via_idnode_load_without_grid_polling(self):
        self.receiver.prepare = Mock(return_value="network")
        mux = {"uuid": "1" * 32, "network_uuid": "network", "frequency": 11494000,
               "enabled": 0, "epg": 0, "scan_state": 0}
        services = [{"uuid": "a" * 32, "multiplex_uuid": mux["uuid"], "svcname": "ARD",
                     "encrypted": False, "enabled": True}]
        mux_grid_calls = []

        def grid(endpoint):
            if endpoint == "mpegts/mux/grid":
                mux_grid_calls.append(endpoint)
                return [mux]
            return services

        def request(endpoint, **kwargs):
            if endpoint == "idnode/load":
                self.assertEqual(kwargs["uuid"], mux["uuid"])
                return {"entries": [{"uuid": mux["uuid"], "params": [
                    {"id": "scan_state", "value": 0},
                    {"id": "scan_last", "value": 9999999999},
                    {"id": "scan_result", "value": 1},
                ]}]}
            return {"streams": [{"type": "H264"},
                                {"type": "AC3", "language": "deu", "audio_type": 0, "pid": 42}]}

        self.api.grid.side_effect = grid
        self.api.request.side_effect = request
        cancelled = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        found = self.receiver.scan("frontend", 1, cancelled, Mock())
        self.assertEqual([c["name"] for c in found], ["ARD"])
        # mpegts/mux/grid is queried only once upfront, never inside the polling loop.
        self.assertEqual(len(mux_grid_calls), 1)
        self.assertTrue(any(call.args[0] == "idnode/load" for call in self.api.request.call_args_list))

    def test_quick_scan_restricts_to_priority_frequencies(self):
        self.receiver.prepare = Mock(return_value="network")
        muxes = [
            {"uuid": "1" * 32, "network_uuid": "network", "frequency": 11494000, "enabled": 0, "epg": 0},
            {"uuid": "2" * 32, "network_uuid": "network", "frequency": 11999000, "enabled": 0, "epg": 0},
        ]
        self.api.grid.side_effect = lambda endpoint: muxes if endpoint == "mpegts/mux/grid" else []
        self.api.request.return_value = {"entries": [{"uuid": "1" * 32, "params": [
            {"id": "scan_state", "value": 0}, {"id": "scan_last", "value": 9999999999},
            {"id": "scan_result", "value": 1},
        ]}]}
        cancelled = Mock(is_set=Mock(return_value=False), wait=Mock(return_value=False))
        events = []
        self.receiver.scan("frontend", 1, cancelled, events.append, satellite="19.2E", mode="quick")
        self.assertEqual(events[-1]["total"], 1)
        self.assertEqual(events[-1]["completed"], 1)
        saved_uuids = {call.kwargs["uuid"] for call in self.api.save.call_args_list}
        self.assertEqual(saved_uuids, {"1" * 32})

    def test_parallel_scan_uses_same_device_siblings_and_restores_all_frontends(self):
        fe1, fe2, other = "a" * 32, "b" * 32, "c" * 32
        self.receiver.devices = {
            fe1: {"url": "http://192.168.1.20/desc.xml", "device_uuid": "dev-1"},
            fe2: {"url": "http://192.168.1.20/desc.xml", "device_uuid": "dev-1"},
            other: {"url": "http://192.168.1.21/desc.xml", "device_uuid": "dev-2"},
        }
        self.assertEqual(self.receiver.sibling_frontends(fe1), [fe2])
        self.receiver.prepare = Mock(return_value="network")
        muxes = [
            {"uuid": "1" * 32, "network_uuid": "network", "frequency": 11494000, "enabled": 0, "epg": 0},
            {"uuid": "2" * 32, "network_uuid": "network", "frequency": 11362000, "enabled": 0, "epg": 0},
        ]
        services = [
            {"uuid": "d" * 32, "multiplex_uuid": "1" * 32, "svcname": "ARD", "encrypted": False, "enabled": True},
            {"uuid": "e" * 32, "multiplex_uuid": "2" * 32, "svcname": "ZDF", "encrypted": False, "enabled": True},
        ]
        self.api.grid.side_effect = lambda endpoint: muxes if endpoint == "mpegts/mux/grid" else services

        def request(endpoint, **kwargs):
            if endpoint == "hardware/tree":
                return [{"uuid": "sat-fe2", "params": [{"id": "position", "value": 1}]}]
            if endpoint == "idnode/load":
                return {"entries": [{"uuid": kwargs["uuid"], "params": [
                    {"id": "scan_state", "value": 0}, {"id": "scan_last", "value": 9999999999},
                    {"id": "scan_result", "value": 1},
                ]}]}
            return {"streams": [{"type": "H264"},
                                {"type": "AC3", "language": "deu", "audio_type": 0, "pid": 42}]}

        self.api.request.side_effect = request
        cancelled = threading.Event()
        with patch.object(cancelled, "wait", return_value=False):
            found = self.receiver.scan(fe1, 1, cancelled, Mock(), parallel=True)
        self.assertEqual([c["name"] for c in found], ["ARD", "ZDF"])
        # Sibling fe2 was enabled for scan and disabled afterward; unrelated 'other' was never touched.
        self.api.save.assert_any_call(uuid=fe2, enabled=True, ota_epg=False, initscan=True, idlescan=False)
        self.api.save.assert_any_call(uuid=fe2, enabled=False, ota_epg=False, initscan=False, idlescan=False)
        self.assertFalse(any(call.kwargs.get("uuid") == other for call in self.api.save.call_args_list))
        self.assertFalse(self.receiver.journal.exists())

    def test_recover_restores_multi_mux_and_extra_frontend_journal(self):
        journal = {
            "muxes": [
                {"uuid": "1" * 32, "enabled": 0, "epg": 0, "scan_state": 0},
                {"uuid": "2" * 32, "enabled": 1, "epg": 1, "scan_state": 0},
            ],
            "frontends": ["b" * 32],
        }
        private_json(self.receiver.journal, journal)
        self.receiver.recover()
        self.api.save.assert_any_call(uuid="1" * 32, enabled=0, epg=0, scan_state=0)
        self.api.save.assert_any_call(uuid="2" * 32, enabled=1, epg=1, scan_state=0)
        self.api.save.assert_any_call(uuid="b" * 32, enabled=False, ota_epg=False, initscan=False, idlescan=False)
        self.assertFalse(self.receiver.journal.exists())
