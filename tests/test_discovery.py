import socket
import threading
import unittest
from unittest.mock import Mock, patch

from satip_desktop.core.discovery import local_targets, parse_description
from satip_desktop.discovery import search_servers


class DiscoveryTests(unittest.TestCase):
    def scan(self, targets, describe):
        with patch("satip_desktop.discovery.interfaces", return_value=[]), \
                patch("satip_desktop.discovery.local_targets", return_value=targets), \
                patch("satip_desktop.discovery.socket.create_connection") as connect, \
                patch("satip_desktop.discovery.describe", side_effect=describe):
            result = search_servers(threading.Event(), Mock())
            return result, connect

    def test_finds_digibit_without_ssdp_and_deduplicates_identity(self):
        server = {"udn": "uuid:test", "url": "http://192.168.1.2:38400/description.xml",
                  "name": "Digibit", "address": "192.168.1.2"}
        found, connect = self.scan(["192.168.1.2", "192.168.1.3"], lambda url: server)
        self.assertEqual(found, [server])
        connect.assert_any_call(("192.168.1.2", 38400), timeout=.35)

    def test_invalid_description_tries_alternate_endpoint(self):
        server = {"udn": "uuid:test", "name": "Tuner", "address": "192.168.1.2"}
        def describe(url):
            if ":38400/" in url:
                raise ValueError("Not SAT-IP")
            self.assertEqual(url, "http://192.168.1.2:80/desc.xml")
            return server
        found, connect = self.scan(["192.168.1.2"], describe)
        self.assertEqual(found, [server])
        self.assertEqual(connect.call_count, 2)

    def test_unreachable_hosts_do_not_fail_search(self):
        with patch("satip_desktop.discovery.interfaces", return_value=[]), \
                patch("satip_desktop.discovery.local_targets", return_value=["192.168.1.2"]), \
                patch("satip_desktop.discovery.socket.create_connection", side_effect=OSError):
            self.assertEqual(search_servers(threading.Event(), Mock()), [])

    def test_cancel_before_search_never_probes(self):
        cancelled = threading.Event()
        cancelled.set()
        with patch("satip_desktop.discovery.interfaces", return_value=[]), \
                patch("satip_desktop.discovery.local_targets", return_value=["192.168.1.2"]), \
                patch("satip_desktop.discovery.socket.create_connection") as connect:
            self.assertEqual(search_servers(cancelled, Mock()), [])
            connect.assert_not_called()

    def test_cancel_during_description_discards_results(self):
        cancelled = threading.Event()
        def describe(url):
            cancelled.set()
            return {"udn": "uuid:test", "name": "Tuner", "address": "192.168.1.2"}
        with patch("satip_desktop.discovery.interfaces", return_value=[]), \
                patch("satip_desktop.discovery.local_targets", return_value=["192.168.1.2"]), \
                patch("satip_desktop.discovery.socket.create_connection"), \
                patch("satip_desktop.discovery.describe", side_effect=describe):
            self.assertEqual(search_servers(cancelled, Mock()), [])

    def test_deadline_prevents_new_connections(self):
        with patch("satip_desktop.discovery.interfaces", return_value=[]), \
                patch("satip_desktop.discovery.local_targets", return_value=["192.168.1.2"]), \
                patch("satip_desktop.discovery.time.monotonic", side_effect=[0, 13]), \
                patch("satip_desktop.discovery.socket.create_connection") as connect:
            self.assertEqual(search_servers(threading.Event(), Mock()), [])
            connect.assert_not_called()

    def test_target_limits_skip_broad_and_public_networks_and_own_address(self):
        def mask(sock, command, request):
            name = request.split(b"\0", 1)[0].decode()
            value = {"lan": "255.255.255.0", "large": "255.255.254.0",
                     "public": "255.255.255.0"}[name]
            return b"\0" * 20 + socket.inet_aton(value)
        with patch("satip_desktop.core.discovery.fcntl.ioctl", side_effect=mask):
            targets = local_targets([("lan", "192.168.1.2"), ("large", "10.0.0.2"),
                                     ("public", "8.8.8.2")])
        self.assertEqual(len(targets), 253)
        self.assertNotIn("192.168.1.2", targets)
        self.assertTrue(all(address.startswith("192.168.1.") for address in targets))

    def test_description_parser_rejects_entities_and_non_satip(self):
        url = "http://192.168.1.2:38400/description.xml"
        for xml in (b'<root><device><deviceType>printer</deviceType></device></root>',
                    b'<!DOCTYPE root [<!ENTITY x "boom">]><root>&x;</root>'):
            with self.assertRaises(ValueError):
                parse_description(xml, url)
