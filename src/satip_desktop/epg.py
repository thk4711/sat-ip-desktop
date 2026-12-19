"""Bounded, read-only programme queries for the owned desktop backend."""
from datetime import datetime
import math
import json
from pathlib import Path
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from .local_backend import private_json


def programme_events(api, channel):
    result = api.request("epg/events/grid", channel=channel, limit=8, sort="start", dir="ASC")
    rows = result.get("entries", []) if isinstance(result, dict) else []
    return valid_events(rows)


def valid_events(rows):
    output = []
    if not isinstance(rows, list):
        return output
    for row in rows:
        if not isinstance(row, dict):
            continue
        start, stop, title = row.get("start"), row.get("stop"), row.get("title")
        if (type(start) not in (int, float) or type(stop) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(stop)
                or not 0 < start < stop <= 4102444800 or stop - start > 7 * 86400
                or not isinstance(title, str)):
            continue
        title = " ".join("".join(c for c in title if ord(c) >= 32).split())[:500]
        if title:
            output.append({"start": start, "stop": stop, "title": title})
    return sorted(output, key=lambda event: event["start"])[:8]


def current_next(events, now):
    current = next((event for event in events if event["start"] <= now < event["stop"]), None)
    following = next((event for event in events if event["start"] >= (current["stop"] if current else now)), None)
    return current, following


def programme_text(events, now):
    current, following = current_next(events, now)

    def describe(event):
        start = datetime.fromtimestamp(event["start"])
        stop = datetime.fromtimestamp(event["stop"])
        end = stop.strftime("%H:%M" if stop.date() == start.date() else "%d %b %H:%M")
        beginning = start.strftime("%H:%M" if start.date() == datetime.fromtimestamp(now).date() else "%d %b %H:%M")
        return f"{beginning}–{end} · {event['title']}"

    return (describe(current) if current else "Programme information unavailable",
            "Next: " + describe(following) if following else "Next programme information unavailable")


MAX_CHANNELS = 500
MAX_CACHE_BYTES = 4 * 1024 * 1024


def live_events(events, now):
    return [event for event in valid_events(events) if event["stop"] > now][:8]


def load_cache(path, channels, now):
    if path is None or not path.exists():
        return {}
    try:
        with path.open("rb") as stream:
            content = stream.read(MAX_CACHE_BYTES + 1)
        if len(content) > MAX_CACHE_BYTES:
            return {}
        data = json.loads(content)
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("channels"), dict):
            return {}
        return {channel: live_events(data["channels"].get(channel, []), now) for channel in channels[:MAX_CHANNELS]}
    except (OSError, ValueError, TypeError):
        return {}


def bounded_cache(cache, preferred):
    result, size = {}, 64
    for key in [preferred] + [channel for channel in cache if channel != preferred]:
        if key not in cache:
            continue
        value = cache[key]
        cost = len(json.dumps({key: value}).encode())
        if size + cost <= MAX_CACHE_BYTES:
            result[key] = value
            size += cost
    return result


class ProgrammeGuide(QObject):
    changed = Signal(str, str)
    catalogue_changed = Signal()
    loaded = Signal(int, str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.backend = None
        self.channel = ""
        self.channels = []
        self.cache = {}
        self.path = None
        self.events = []
        self.generation = 0
        self.worker = None
        self.closed = False
        self.next_query = {}
        self.next_background = 0
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)
        self.loaded.connect(self.completed, Qt.ConnectionType.QueuedConnection)

    def configure(self, backend, channels):
        if self.closed:
            return
        channels = list(dict.fromkeys(channels))[:MAX_CHANNELS]
        if self.backend is not backend:
            self.generation += 1
            self.backend = backend
            directory = getattr(backend, "directory", None)
            self.path = directory / "epg-cache.json" if isinstance(directory, Path) else None
            self.cache = load_cache(self.path, channels, time.time())
            self.next_query = {}
        self.channels = channels
        self.cache = {key: value for key, value in self.cache.items() if key in channels or key == self.channel}
        if backend is not None and channels:
            self.timer.start()
        self.publish()

    def select(self, backend, channel):
        if self.closed:
            return
        if backend is not None and self.backend is not backend:
            self.configure(backend, [channel] if channel else [])
        if self.channel == channel:
            return
        self.channel = channel
        if channel:
            self.next_query[channel] = 0
        if channel and channel not in self.channels:
            self.channels = ([channel] + self.channels)[:MAX_CHANNELS]
        self.publish()
        if self.backend is not None and self.channels:
            self.timer.start()
            self.tick()
        else:
            self.timer.stop()

    def for_channel(self, channel):
        return self.cache.get(channel, [])

    def publish(self):
        self.events = self.for_channel(self.channel)
        self.changed.emit(*programme_text(self.events, time.time()))
        self.catalogue_changed.emit()

    def tick(self):
        if self.closed or self.backend is None:
            return
        self.publish()
        now = time.monotonic()
        if self.worker is not None:
            return
        if self.channel and now >= self.next_query.get(self.channel, 0):
            channel = self.channel
        elif now >= self.next_background:
            due = [entry for entry in self.channels if now >= self.next_query.get(entry, 0)]
            channel = min(due, key=lambda entry: self.next_query.get(entry, 0)) if due else ""
        else:
            channel = ""
        if not channel:
            return
        backend, generation, path = self.backend, self.generation, self.path
        self.next_query[channel] = now + (30 if channel == self.channel else 120)
        self.next_background = now + 2
        snapshot = dict(self.cache)
        allowed = list(self.channels)

        def query():
            try:
                entries = programme_events(backend.api(), channel)
            except (OSError, ValueError):
                entries = None
            updated = bool(entries) and entries != snapshot.get(channel)
            # Empty/transient responses must not erase still-valid broadcast schedules.
            if entries:
                snapshot[channel] = entries
            timestamp = time.time()
            stored = {key: live_events(value, timestamp) for key, value in snapshot.items() if key in allowed}
            if path is not None and entries and (updated or not path.exists()):
                try:
                    private_json(path, {"version": 1, "channels": bounded_cache(stored, channel)})
                except (OSError, ValueError):
                    pass  # A read-only profile must never stop TV playback.
            self.loaded.emit(generation, channel, entries)

        self.worker = threading.Thread(target=query, name="programme-metadata", daemon=True)
        self.worker.start()

    def completed(self, generation, channel, events):
        self.worker.join()
        self.worker = None
        if self.closed:
            return
        if generation == self.generation and channel in self.channels and events:
            self.cache[channel] = live_events(events, time.time())
        self.tick()

    def close(self):
        self.closed = True
        self.generation += 1
        self.timer.stop()
