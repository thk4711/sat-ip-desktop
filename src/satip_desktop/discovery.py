"""Cancellable HTTP subnet discovery with bounded description requests."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import socket
import time

from satip_desktop.core.discovery import describe, interfaces, local_targets


ENDPOINTS = (
    (38400, "/description.xml"),
    (80, "/desc.xml"),
    (8080, "/desc.xml"),
    (49000, "/satipdesc.xml"),
)


def search_servers(cancelled, progress):
    targets = local_targets(interfaces())
    if cancelled.is_set():
        return []
    if not targets:
        progress("Could not search this network. Connect using your tuner's address under Manual connection.")
        return []
    progress("Searching your network for satellite tuners…")
    deadline = time.monotonic() + 12

    def probe(address):
        for port, path in ENDPOINTS:
            if cancelled.is_set():
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                with socket.create_connection((address, port), timeout=min(.35, remaining)):
                    pass
                if cancelled.is_set() or time.monotonic() >= deadline:
                    return None
                return describe(f"http://{address}:{port}{path}")
            except (OSError, ValueError):
                continue
        return None

    found = {}
    with ThreadPoolExecutor(max_workers=32) as pool:
        tasks = [pool.submit(probe, address) for address in targets]
        for completed, task in enumerate(as_completed(tasks), 1):
            if cancelled.is_set():
                for pending in tasks:
                    pending.cancel()
                break
            server = task.result()
            if server:
                found.setdefault(server["udn"], server)
            progress(f"Searching your network: {completed}/{len(targets)} addresses checked, {len(found)} receivers found")
    return [] if cancelled.is_set() else sorted(found.values(), key=lambda s: (s["name"], s["address"]))
