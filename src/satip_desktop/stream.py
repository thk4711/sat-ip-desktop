"""Bounded blocking stream callbacks, called by libmpv, never the GUI thread.

HTTP authentication stays here, not in mpv URLs/options. Redirects and proxies
are disabled to avoid forwarding credentials to another destination.
"""
import base64
from http.client import HTTPException
import threading
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class TVStream:
    size = None

    def __init__(self, connection, password, failed, opener=None, timeout=5, finite=False):
        self.cancelled = threading.Event()
        self.failed = failed
        self.reported = False
        self.finite = finite
        headers = {}
        if connection.username or password:
            token = base64.b64encode(f"{connection.username}:{password}".encode()).decode()
            headers["Authorization"] = "Basic " + token
        opener = opener or build_opener(ProxyHandler({}), NoRedirect())
        try:
            self.response = opener.open(Request(connection.stream_url(), headers=headers), timeout=timeout)
        except (OSError, ValueError, HTTPException):
            raise ValueError("Cannot open this channel. Check your connection and that the tuner is available.") from None

    def read(self, size):
        if self.cancelled.is_set():
            return b""
        try:
            # read1 avoids waiting to fill a large mpv buffer on live television.
            data = self.response.read1(min(size, 64 * 1024))
            expected_eof = self.finite and not data
        except (OSError, ValueError, HTTPException):
            data = b""
            expected_eof = False
        if not data and not expected_eof and not self.cancelled.is_set() and not self.reported:
            self.reported = True
            self.failed("Tvheadend stream ended or timed out")
        return b"" if self.cancelled.is_set() else data

    def cancel(self):
        # Do not close HTTPResponse concurrently with its buffered reader. The
        # socket's finite timeout bounds an outstanding read; close follows it.
        self.cancelled.set()

    def close(self):
        self.cancel()
        self.response.close()
