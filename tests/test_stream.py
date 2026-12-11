import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest

from satip_desktop.config import Connection
from satip_desktop.stream import TVStream


class Response:
    def __init__(self):
        self.sizes = []
        self.closed = False

    def read1(self, size):
        self.sizes.append(size)
        return b"transport-stream"

    def close(self):
        self.closed = True


class Opener:
    def __init__(self):
        self.response = Response()

    def open(self, request, timeout):
        self.request, self.timeout = request, timeout
        return self.response


class StreamTests(unittest.TestCase):
    def test_auth_is_header_only_reads_bounded_and_cancel_suppresses_errors(self):
        opener, errors = Opener(), []
        stream = TVStream(Connection(channel_uuid="a" * 32, username="viewer"),
                          "private", errors.append, opener=opener)
        self.assertNotIn("private", opener.request.full_url)
        self.assertEqual(opener.request.get_header("Authorization"),
                         "Basic " + base64.b64encode(b"viewer:private").decode())
        self.assertEqual(opener.timeout, 5)
        self.assertEqual(stream.read(1024 * 1024), b"transport-stream")
        self.assertEqual(opener.response.sizes, [65536])
        stream.cancel()
        self.assertEqual(stream.read(100), b"")
        self.assertEqual(errors, [])
        stream.close()
        self.assertTrue(opener.response.closed)

    def test_read_failure_is_reported_once_without_exception_details(self):
        opener, errors = Opener(), []
        def fail(size):
            raise OSError("secret backend contents")
        opener.response.read1 = fail
        stream = TVStream(Connection(channel_uuid="a" * 32), "", errors.append, opener=opener)
        self.assertEqual(stream.read(100), b"")
        self.assertEqual(stream.read(100), b"")
        self.assertEqual(errors, ["Tvheadend stream ended or timed out"])

    def test_finite_demo_eof_is_not_a_network_failure(self):
        opener, errors = Opener(), []
        opener.response.read1 = lambda size: b""
        stream = TVStream(Connection(channel_uuid="a" * 32), "", errors.append,
                          opener=opener, finite=True)
        self.assertEqual(stream.read(100), b"")
        self.assertEqual(errors, [])

    def test_open_error_does_not_expose_credentials_or_network_details(self):
        opener = Opener()
        def fail(*args, **kwargs):
            raise OSError("password=private")
        opener.open = fail
        with self.assertRaises(ValueError) as failure:
            TVStream(Connection(channel_uuid="a" * 32), "private", lambda _: None, opener=opener)
        self.assertNotIn("private", str(failure.exception))

    def test_real_http_redirect_is_not_followed(self):
        paths = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/must-not-receive-credentials")
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            connection = Connection(address=f"http://127.0.0.1:{server.server_port}",
                                    channel_uuid="a" * 32, username="viewer")
            with self.assertRaises(ValueError):
                TVStream(connection, "private", lambda _: None)
            self.assertEqual(paths, [f"/stream/channel/{'a' * 32}?profile=pass"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
