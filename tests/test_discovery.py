from http.server import BaseHTTPRequestHandler, HTTPServer
import socket
import threading
import unittest
from unittest.mock import Mock, patch

from satip_desktop.core.discovery import describe, description_url, local_targets, parse_description
from satip_desktop.discovery import ENDPOINTS, search_servers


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

    def test_probes_minisatip_and_fritzbox_fallback_endpoints(self):
        self.assertIn((8080, "/desc.xml"), ENDPOINTS)
        self.assertIn((49000, "/satipdesc.xml"), ENDPOINTS)
        fritz = {"udn": "uuid:11111111-1111-1111-1111-111111111111",
                 "url": "http://192.168.178.1:49000/satipdesc.xml",
                 "name": "FRITZ!Box", "address": "192.168.178.1"}
        minisatip = {"udn": "uuid:22222222-2222-2222-2222-222222222222",
                     "url": "http://192.168.178.20:8080/desc.xml",
                     "name": "minisatip", "address": "192.168.178.20"}

        def describe_host(url):
            if url == fritz["url"]:
                return fritz
            if url == minisatip["url"]:
                return minisatip
            raise ValueError("Not SAT-IP")

        found, connect = self.scan(["192.168.178.1", "192.168.178.20"], describe_host)
        self.assertEqual(found, [fritz, minisatip])
        connect.assert_any_call(("192.168.178.1", 49000), timeout=.35)
        connect.assert_any_call(("192.168.178.20", 8080), timeout=.35)

    def test_connect_timeout_is_bounded_by_remaining_scan_deadline(self):
        with (patch("satip_desktop.discovery.interfaces", return_value=[]),
              patch("satip_desktop.discovery.local_targets", return_value=["192.168.1.2"]),
              patch("satip_desktop.discovery.time.monotonic", side_effect=[0.0, 11.9, 12.1]),
              patch("satip_desktop.discovery.socket.create_connection", side_effect=OSError) as connect):
            self.assertEqual(search_servers(threading.Event(), Mock()), [])
            connect.assert_called_once()
            self.assertAlmostEqual(connect.call_args.kwargs["timeout"], 0.1, places=5)

    def test_description_url_accepts_fritzbox_and_custom_private_lan_ports(self):
        cases = (
            ("http://192.168.1.2:38400/description.xml", "http://192.168.1.2:38400/description.xml"),
            ("http://192.168.1.2:80/desc.xml", "http://192.168.1.2/desc.xml"),
            ("http://192.168.1.2/desc.xml", "http://192.168.1.2/desc.xml"),
            ("http://192.168.178.1:49000/satipdesc.xml", "http://192.168.178.1:49000/satipdesc.xml"),
            ("http://10.0.0.5:8875/desc.xml", "http://10.0.0.5:8875/desc.xml"),
            ("http://172.16.0.10:1/desc.xml", "http://172.16.0.10:1/desc.xml"),
            ("http://172.16.0.10:65535/octoserve/octonet.xml", "http://172.16.0.10:65535/octoserve/octonet.xml"),
        )
        for raw, expected in cases:
            with self.subTest(url=raw):
                self.assertEqual(description_url(raw), expected)

    def test_description_url_rejects_ssrf_credentials_and_malformed_urls(self):
        rejected = (
            "",
            123,
            "https://192.168.178.1:49000/satipdesc.xml",
            "file:///etc/passwd",
            "http://8.8.8.8:49000/satipdesc.xml",
            "http://127.0.0.1:49000/satipdesc.xml",
            "http://169.254.169.254/latest/meta-data",
            "http://0.0.0.0:49000/satipdesc.xml",
            "http://224.0.0.1:49000/satipdesc.xml",
            "http://240.0.0.1:49000/satipdesc.xml",
            "http://255.255.255.255:49000/satipdesc.xml",
            "http://100.64.0.1:49000/satipdesc.xml",
            "http://fritz.box:49000/satipdesc.xml",
            "http://localhost:49000/satipdesc.xml",
            "http://[fd00::1]:49000/satipdesc.xml",
            "http://192.168.1.2:0/desc.xml",
            "http://192.168.1.2:65536/desc.xml",
            "http://192.168.1.2:/desc.xml",
            "http://user:pass@192.168.1.2:49000/satipdesc.xml",
            "http://@192.168.1.2:49000/satipdesc.xml",
            "http://:@192.168.1.2:49000/satipdesc.xml",
            "http://192.168.1.2:49000/satipdesc.xml?a=1",
            "http://192.168.1.2:49000/satipdesc.xml?",
            "http://192.168.1.2:49000/satipdesc.xml#frag",
            "http://192.168.1.2:49000/satipdesc.xml#",
            "http://192.168.1.2:49000/../etc/passwd",
            "http://192.168.1.2:49000/",
            "http://192.168.1.2:49000",
            "http://192.168.1.2:49000/satipdesc.xml\n",
            "http://192.168.1.2:49000/satipdesc.xml\\a",
        )
        for value in rejected:
            with self.subTest(url=value):
                with self.assertRaises(ValueError):
                    description_url(value)

    def test_description_parser_accepts_fritzbox_and_custom_port_urls(self):
        xml = (b'<root xmlns="urn:schemas-upnp-org:device-1-0">'
               b'<device>'
               b'<deviceType>urn:ses-com:device:SatIPServer:1</deviceType>'
               b'<friendlyName>FRITZ!Box SAT-IP</friendlyName>'
               b'<manufacturer>AVM</manufacturer>'
               b'<modelName>FRITZ!Box</modelName>'
               b'<UDN>uuid:12345678-1234-5678-1234-567812345678</UDN>'
               b'<satip:X_SATIPCAP xmlns:satip="urn:ses-com:satip">DVBS2-4</satip:X_SATIPCAP>'
               b'</device></root>')
        for url, host in (
            ("http://192.168.178.1:49000/satipdesc.xml", "192.168.178.1"),
            ("http://10.0.0.5:8875/desc.xml", "10.0.0.5"),
        ):
            parsed = parse_description(xml, url)
            self.assertEqual(parsed["url"], url)
            self.assertEqual(parsed["address"], host)
            self.assertEqual(parsed["tuners"], 4)
            self.assertEqual(parsed["udn"], "uuid:12345678-1234-5678-1234-567812345678")

    def test_describe_does_not_follow_redirects(self):
        requests = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/target.xml")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), RedirectHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/satipdesc.xml"
            with patch("satip_desktop.core.discovery.description_url", return_value=url):
                with self.assertRaises(ValueError):
                    describe(url)
            self.assertEqual(requests, ["/satipdesc.xml"])
        finally:
            server.shutdown()
            server.server_close()

    def test_description_parser_rejects_entities_and_non_satip(self):
        url = "http://192.168.1.2:38400/description.xml"
        for xml in (b'<root><device><deviceType>printer</deviceType></device></root>',
                    b'<!DOCTYPE root [<!ENTITY x "boom">]><root>&x;</root>'):
            with self.assertRaises(ValueError):
                parse_description(xml, url)
