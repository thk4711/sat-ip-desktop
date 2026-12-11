"""Bounded metadata and setup transport for the owned loopback backend."""
import base64
import json
import re
import time
from urllib.request import Request, build_opener, ProxyHandler
from http.client import HTTPException

from .stream import NoRedirect
from urllib.parse import urlencode
from urllib.parse import urlsplit


def read_bounded(response, limit, seconds=10):
    deadline = time.monotonic() + seconds
    output = bytearray()
    while True:
        chunk = response.read1(min(65536, limit + 1 - len(output)))
        if not chunk:
            return bytes(output)
        output.extend(chunk)
        if len(output) > limit or time.monotonic() >= deadline:
            raise ValueError("Backend response size or time limit exceeded")


class API:
    """Operations restricted to the app-owned local backend."""
    def __init__(self, connection, password):
        self.connection = connection.validate(require_channel=False)
        parsed = urlsplit(self.connection.address)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1":
            raise ValueError("Receiver setup writes are restricted to the owned loopback backend")
        self.password = password

    def request(self, endpoint, write=False, **values):
        if not re.fullmatch(r"[a-zA-Z0-9_/]+", endpoint):
            raise ValueError("Invalid backend endpoint")
        encoded = urlencode({key: json.dumps(value) if isinstance(value, (dict, list, bool)) else value
                             for key, value in values.items()}).encode()
        address = self.connection.address.rstrip("/") + "/api/" + endpoint
        token = base64.b64encode(f"{self.connection.username}:{self.password}".encode()).decode()
        request = Request(address if write else address + "?" + encoded.decode(),
                          data=encoded if write else None, headers={"Authorization": "Basic " + token})
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=3) as response:
                content = read_bounded(response, 8 * 1024 * 1024)
            if len(content) > 8 * 1024 * 1024:
                raise ValueError
            return json.loads(content) if content.strip() else {}
        except (OSError, HTTPException, ValueError):
            raise ValueError("The TV connection stopped responding. Retry the connection in TV setup.") from None

    def grid(self, endpoint):
        result = self.request(endpoint, limit=10000, hidemode="none", all=True)
        entries = result.get("entries", [])
        if not isinstance(entries, list) or result.get("total", len(entries)) != len(entries):
            raise ValueError("The channel or tuner list could not be fully loaded. Please try again.")
        return entries

    def save(self, **node):
        return self.request("idnode/save", write=True, node=node)
