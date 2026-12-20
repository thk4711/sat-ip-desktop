#!/usr/bin/env python3
"""Native backend setup/cancellation check, restricted to a network-none container."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from satip_desktop.local_backend import LocalBackend, source_url
from satip_desktop.receiver import Receiver
from satip_desktop.resources import appdir, backend_binary


def main():
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Run this fixture only in a Docker --network=none container")
    document = b'''<?xml version='1.0'?>
<root xmlns='urn:schemas-upnp-org:device-1-0' xmlns:satip='urn:ses-com:satip'>
<specVersion><major>1</major><minor>0</minor></specVersion><device>
<deviceType>urn:ses-com:device:SatIPServer:1</deviceType>
<friendlyName>DesktopFixture</friendlyName><manufacturer>Test</manufacturer>
<modelName>DesktopFixture</modelName><modelNumber>1</modelNumber>
<UDN>uuid:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee</UDN>
<satip:X_SATIPCAP>DVBS2-1</satip:X_SATIPCAP></device></root>'''
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/xml")
            self.send_header("Content-Length", str(len(document)))
            self.send_header("X-SATIP-RTSP-Port", str(self.server.server_port))
            self.end_headers()
            self.wfile.write(document)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    fixture_url = f"http://127.0.0.1:{server.server_port}/desc.xml"

    def fixture_source_url(value):
        # Production deliberately rejects loopback receivers. Allow only this
        # exact fixture URL inside the network-none test process, preserving
        # normal validation for every other URL and all packaged app launches.
        return value if value == fixture_url else source_url(value)

    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with (tempfile.TemporaryDirectory() as directory,
              patch("satip_desktop.local_backend.source_url", side_effect=fixture_source_url),
              patch("satip_desktop.receiver.source_url", side_effect=fixture_source_url)):
            backend = LocalBackend(backend_binary(), Path(directory))
            try:
                backend.start(fixture_url)
                receiver = Receiver(backend, appdir() / "usr/share/dvb/dvb-s")
                deadline = time.monotonic() + 20
                tuners = []
                while not tuners and time.monotonic() < deadline:
                    tuners = receiver.tuners()
                    if not tuners:
                        time.sleep(.2)
                if len(tuners) != 1:
                    raise ValueError("Synthetic satellite frontend was not discovered")
                network = receiver.prepare(tuners[0][0], 1)
                receiver.remember(tuners[0][0], tuners[0][1], 1)
                saved = receiver.selection()
                if saved.get("device_uuid") != "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee":
                    raise ValueError("Receiver identity was not retained")
                backend.close()
                backend = LocalBackend(backend_binary(), Path(directory))
                receiver = Receiver(backend, appdir() / "usr/share/dvb/dvb-s")
                restored = receiver.connect(saved["url"], threading.Event(), lambda _: None, rediscover=True)
                if saved["frontend"] not in dict(restored["tuners"]) or receiver.selection() != saved:
                    raise ValueError("Saved tuner and satellite input did not survive restart")
                print("PASS: saved device identity, tuner and satellite input after a full backend restart")
                api = backend.api()
                muxes = [mux for mux in api.grid("mpegts/mux/grid") if mux.get("network_uuid") == network]
                if not muxes or api.grid("status/subscriptions"):
                    raise ValueError("Invalid source preparation or unexpected subscription")
                print(f"Prepared synthetic frontend, source position 1, and {len(muxes)} Astra multiplexes")
                original_grid = api.grid
                api.grid = lambda endpoint: muxes[:1] if endpoint == "mpegts/mux/grid" else original_grid(endpoint)
                backend.api = lambda: api
                receiver.prepare = lambda *args, **kwargs: network
                cancel = threading.Event()
                receiver.scan(tuners[0][0], 1, cancel,
                              lambda event: cancel.set() if event["phase"] == "search" else None)
                current = next(item for item in original_grid("mpegts/mux/grid") if item["uuid"] == muxes[0]["uuid"])
                if current["enabled"] != muxes[0]["enabled"] or current["scan_state"] != 0 or receiver.journal.exists():
                    raise ValueError("Cancelled multiplex was not safely restored")
                print("PASS: native source setup, scan cancellation and multiplex restoration")
            finally:
                backend.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
