import json
import unittest
from unittest.mock import Mock, patch

from satip_desktop.backend import API
from satip_desktop.config import Connection


class BackendTests(unittest.TestCase):
    def opener(self, value):
        response = Mock()
        response.read1.side_effect = [json.dumps(value).encode(), b""]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        return opener

    def test_programme_metadata_uses_loopback_header_auth_without_stream_request(self):
        opener = self.opener({"entries": []})
        with patch("satip_desktop.backend.build_opener", return_value=opener):
            API(Connection(username="viewer"), "private").request("epg/events/grid", channel="a" * 32, limit=8)
        request = opener.open.call_args.args[0]
        self.assertIn("127.0.0.1", request.full_url)
        self.assertIn("/api/epg/events/grid", request.full_url)
        self.assertNotIn("private", request.full_url)
        self.assertTrue(request.get_header("Authorization").startswith("Basic "))
        self.assertIsNone(request.data)

    def test_remote_backend_is_rejected(self):
        for address in ("http://192.168.1.2:9981", "https://localhost:9981"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                API(Connection(address=address, trusted_http=True), "")

    def test_truncated_grid_is_rejected(self):
        opener = self.opener({"entries": [], "total": 1})
        with patch("satip_desktop.backend.build_opener", return_value=opener), self.assertRaises(ValueError):
            API(Connection(), "").grid("channel/grid")

    def test_network_errors_are_sanitized(self):
        opener = Mock()
        opener.open.side_effect = OSError("private credentials")
        with patch("satip_desktop.backend.build_opener", return_value=opener), self.assertRaises(ValueError) as error:
            API(Connection(), "private").request("epg/events/grid")
        self.assertNotIn("private", str(error.exception))
