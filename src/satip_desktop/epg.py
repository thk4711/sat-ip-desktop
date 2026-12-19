"""Bounded, read-only programme queries for the owned desktop backend."""
from datetime import datetime
import json
import math
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, Signal

if TYPE_CHECKING:
    def QT_TRANSLATE_NOOP(_context: str, text: str) -> str: ...
else:
    from PySide6.QtCore import QT_TRANSLATE_NOOP

from .local_backend import private_json


MAX_EVENTS_PER_CHANNEL = 96
EPG_WINDOW_HOURS = 48
EPG_WINDOW_SECONDS = EPG_WINDOW_HOURS * 3600
MAX_CHANNELS = 500
MAX_CACHE_BYTES = 8 * 1024 * 1024
MAX_TITLE_CHARS = 500
MAX_SUBTITLE_CHARS = 500
MAX_SUMMARY_CHARS = 2000
MAX_DESCRIPTION_CHARS = 4000
MAX_GENRES = 8


# ETSI EN 300 468 DVB content nibble table (matching Tvheadend's genre codes).
DVB_GENRE_MAJORS: dict[int, str] = {
    0x1: QT_TRANSLATE_NOOP("epg", "Movie / Drama"),
    0x2: QT_TRANSLATE_NOOP("epg", "News / Current Affairs"),
    0x3: QT_TRANSLATE_NOOP("epg", "Show / Game Show"),
    0x4: QT_TRANSLATE_NOOP("epg", "Sports"),
    0x5: QT_TRANSLATE_NOOP("epg", "Children's / Youth"),
    0x6: QT_TRANSLATE_NOOP("epg", "Music / Ballet / Dance"),
    0x7: QT_TRANSLATE_NOOP("epg", "Arts / Culture"),
    0x8: QT_TRANSLATE_NOOP("epg", "Social / Political / Economics"),
    0x9: QT_TRANSLATE_NOOP("epg", "Education / Science / Factual"),
    0xA: QT_TRANSLATE_NOOP("epg", "Leisure / Hobbies"),
}

DVB_GENRES: dict[int, str] = {
    0x10: QT_TRANSLATE_NOOP("epg", "Movie / Drama"),
    0x11: QT_TRANSLATE_NOOP("epg", "Detective / Thriller"),
    0x12: QT_TRANSLATE_NOOP("epg", "Adventure / Western / War"),
    0x13: QT_TRANSLATE_NOOP("epg", "Sci-Fi / Fantasy / Horror"),
    0x14: QT_TRANSLATE_NOOP("epg", "Comedy"),
    0x15: QT_TRANSLATE_NOOP("epg", "Soap / Melodrama"),
    0x16: QT_TRANSLATE_NOOP("epg", "Romance"),
    0x17: QT_TRANSLATE_NOOP("epg", "Classical / Historical / Drama"),
    0x18: QT_TRANSLATE_NOOP("epg", "Adult"),
    0x20: QT_TRANSLATE_NOOP("epg", "News / Current Affairs"),
    0x21: QT_TRANSLATE_NOOP("epg", "News / Weather"),
    0x22: QT_TRANSLATE_NOOP("epg", "News Magazine"),
    0x23: QT_TRANSLATE_NOOP("epg", "Documentary"),
    0x24: QT_TRANSLATE_NOOP("epg", "Discussion / Interview / Debate"),
    0x30: QT_TRANSLATE_NOOP("epg", "Show / Game Show"),
    0x31: QT_TRANSLATE_NOOP("epg", "Game Show / Quiz"),
    0x32: QT_TRANSLATE_NOOP("epg", "Variety Show"),
    0x33: QT_TRANSLATE_NOOP("epg", "Talk Show"),
    0x40: QT_TRANSLATE_NOOP("epg", "Sports"),
    0x41: QT_TRANSLATE_NOOP("epg", "Special Sports Events"),
    0x42: QT_TRANSLATE_NOOP("epg", "Sports Magazines"),
    0x43: QT_TRANSLATE_NOOP("epg", "Football"),
    0x44: QT_TRANSLATE_NOOP("epg", "Tennis / Squash"),
    0x45: QT_TRANSLATE_NOOP("epg", "Team Sports"),
    0x46: QT_TRANSLATE_NOOP("epg", "Athletics"),
    0x47: QT_TRANSLATE_NOOP("epg", "Motor Sport"),
    0x48: QT_TRANSLATE_NOOP("epg", "Water Sport"),
    0x49: QT_TRANSLATE_NOOP("epg", "Winter Sports"),
    0x4A: QT_TRANSLATE_NOOP("epg", "Equestrian"),
    0x4B: QT_TRANSLATE_NOOP("epg", "Martial Sports"),
    0x50: QT_TRANSLATE_NOOP("epg", "Children's / Youth"),
    0x51: QT_TRANSLATE_NOOP("epg", "Pre-School"),
    0x52: QT_TRANSLATE_NOOP("epg", "Children (6–14)"),
    0x53: QT_TRANSLATE_NOOP("epg", "Youth (10–16)"),
    0x54: QT_TRANSLATE_NOOP("epg", "Educational / School"),
    0x55: QT_TRANSLATE_NOOP("epg", "Cartoons / Puppets"),
    0x60: QT_TRANSLATE_NOOP("epg", "Music / Ballet / Dance"),
    0x61: QT_TRANSLATE_NOOP("epg", "Rock / Pop"),
    0x62: QT_TRANSLATE_NOOP("epg", "Classical Music"),
    0x63: QT_TRANSLATE_NOOP("epg", "Folk / Traditional Music"),
    0x64: QT_TRANSLATE_NOOP("epg", "Jazz"),
    0x65: QT_TRANSLATE_NOOP("epg", "Musical / Opera"),
    0x66: QT_TRANSLATE_NOOP("epg", "Ballet"),
    0x70: QT_TRANSLATE_NOOP("epg", "Arts / Culture"),
    0x71: QT_TRANSLATE_NOOP("epg", "Performing Arts"),
    0x72: QT_TRANSLATE_NOOP("epg", "Fine Arts"),
    0x73: QT_TRANSLATE_NOOP("epg", "Religion"),
    0x74: QT_TRANSLATE_NOOP("epg", "Popular Culture"),
    0x75: QT_TRANSLATE_NOOP("epg", "Literature"),
    0x76: QT_TRANSLATE_NOOP("epg", "Film / Cinema"),
    0x77: QT_TRANSLATE_NOOP("epg", "Experimental Film"),
    0x78: QT_TRANSLATE_NOOP("epg", "Broadcasting / Press"),
    0x79: QT_TRANSLATE_NOOP("epg", "New Media"),
    0x7A: QT_TRANSLATE_NOOP("epg", "Arts / Culture Magazines"),
    0x7B: QT_TRANSLATE_NOOP("epg", "Fashion"),
    0x80: QT_TRANSLATE_NOOP("epg", "Social / Political / Economics"),
    0x81: QT_TRANSLATE_NOOP("epg", "Magazines / Reports / Documentary"),
    0x82: QT_TRANSLATE_NOOP("epg", "Economics / Social Advisory"),
    0x83: QT_TRANSLATE_NOOP("epg", "Remarkable People"),
    0x90: QT_TRANSLATE_NOOP("epg", "Education / Science / Factual"),
    0x91: QT_TRANSLATE_NOOP("epg", "Nature / Animals / Environment"),
    0x92: QT_TRANSLATE_NOOP("epg", "Technology / Natural Sciences"),
    0x93: QT_TRANSLATE_NOOP("epg", "Medicine / Physiology / Psychology"),
    0x94: QT_TRANSLATE_NOOP("epg", "Foreign Countries / Expeditions"),
    0x95: QT_TRANSLATE_NOOP("epg", "Social / Spiritual Sciences"),
    0x96: QT_TRANSLATE_NOOP("epg", "Further Education"),
    0x97: QT_TRANSLATE_NOOP("epg", "Languages"),
    0xA0: QT_TRANSLATE_NOOP("epg", "Leisure / Hobbies"),
    0xA1: QT_TRANSLATE_NOOP("epg", "Tourism / Travel"),
    0xA2: QT_TRANSLATE_NOOP("epg", "Handicraft"),
    0xA3: QT_TRANSLATE_NOOP("epg", "Motoring"),
    0xA4: QT_TRANSLATE_NOOP("epg", "Fitness & Health"),
    0xA5: QT_TRANSLATE_NOOP("epg", "Cooking"),
    0xA6: QT_TRANSLATE_NOOP("epg", "Advertisement / Shopping"),
    0xA7: QT_TRANSLATE_NOOP("epg", "Gardening"),
}


class ProgrammeEvent(TypedDict):
    start: int | float
    stop: int | float
    title: str
    subtitle: NotRequired[str]
    summary: NotRequired[str]
    description: NotRequired[str]
    genre: NotRequired[list[int]]


class SearchMatch(TypedDict):
    channel_uuid: str
    channel_name: str
    channel_number: int
    event: ProgrammeEvent
    live: bool


def _clean_inline(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c for c in value if ord(c) >= 32).split())[:limit]


def _clean_multiline(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    filtered = "".join(c for c in text if ord(c) >= 32 or c == "\n")
    lines = [" ".join(line.split()) for line in filtered.split("\n")]
    paragraphs: list[str] = []
    blank = False
    for line in lines:
        if line:
            paragraphs.append(line)
            blank = False
        elif paragraphs and not blank:
            paragraphs.append("")
            blank = True
    return "\n".join(paragraphs).strip()[:limit]


def _clean_genres(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    codes: list[int] = []
    for item in value:
        if isinstance(item, int) and not isinstance(item, bool) and 0 < item <= 0xFF and item not in codes:
            codes.append(item)
            if len(codes) >= MAX_GENRES:
                break
    return codes


def genre_major_code(code: int) -> int:
    return (code >> 4) & 0xF


def genre_name(code: int, *, major_only: bool = False) -> str:
    if not isinstance(code, int) or isinstance(code, bool) or not 0 < code <= 0xFF:
        return ""
    major = genre_major_code(code)
    raw = DVB_GENRE_MAJORS.get(major, "") if major_only else (DVB_GENRES.get(code) or DVB_GENRE_MAJORS.get(major, ""))
    return QCoreApplication.translate("epg", raw) if raw else ""


def event_genres(event: ProgrammeEvent, *, major_only: bool = False) -> list[str]:
    names: list[str] = []
    for code in event.get("genre", []):
        label = genre_name(code, major_only=major_only)
        if label and label not in names:
            names.append(label)
    return names


def event_synopsis(event: ProgrammeEvent) -> str:
    summary = event.get("summary", "").strip()
    description = event.get("description", "").strip()
    if summary and description:
        if description.casefold().startswith(summary.casefold()):
            return description
        if summary.casefold().startswith(description.casefold()):
            return summary
        return f"{summary}\n\n{description}"
    return description or summary


def programme_events(api: Any, channel: str) -> list[ProgrammeEvent]:
    result = api.request("epg/events/grid", channel=channel, limit=MAX_EVENTS_PER_CHANNEL, sort="start", dir="ASC")
    rows = result.get("entries", []) if isinstance(result, dict) else []
    return valid_events(rows)


def valid_events(rows: Any) -> list[ProgrammeEvent]:
    output: list[ProgrammeEvent] = []
    if not isinstance(rows, list):
        return output
    for row in rows:
        if not isinstance(row, dict):
            continue
        start, stop, raw_title = row.get("start"), row.get("stop"), row.get("title")
        if (not isinstance(start, (int, float)) or isinstance(start, bool)
                or not isinstance(stop, (int, float)) or isinstance(stop, bool)
                or not math.isfinite(start) or not math.isfinite(stop)
                or not 0 < start < stop <= 4102444800 or stop - start > 7 * 86400
                or not isinstance(raw_title, str)):
            continue
        title = _clean_inline(raw_title, MAX_TITLE_CHARS)
        if not title:
            continue
        event: ProgrammeEvent = {"start": start, "stop": stop, "title": title}
        subtitle = _clean_inline(row.get("subtitle"), MAX_SUBTITLE_CHARS)
        if subtitle:
            event["subtitle"] = subtitle
        summary = _clean_multiline(row.get("summary"), MAX_SUMMARY_CHARS)
        if summary:
            event["summary"] = summary
        description = _clean_multiline(row.get("description"), MAX_DESCRIPTION_CHARS)
        if description:
            event["description"] = description
        genres = _clean_genres(row.get("genre"))
        if genres:
            event["genre"] = genres
        output.append(event)
    return sorted(output, key=lambda event: event["start"])[:MAX_EVENTS_PER_CHANNEL]


def current_next(events: list[ProgrammeEvent], now: float) -> tuple[ProgrammeEvent | None, ProgrammeEvent | None]:
    current = next((event for event in events if event["start"] <= now < event["stop"]), None)
    following = next((event for event in events if event["start"] >= (current["stop"] if current else now)), None)
    return current, following


def programme_text(events: list[ProgrammeEvent], now: float) -> tuple[str, str]:
    current, following = current_next(events, now)

    def describe(event: ProgrammeEvent) -> str:
        start = datetime.fromtimestamp(event["start"])
        stop = datetime.fromtimestamp(event["stop"])
        end = stop.strftime("%H:%M" if stop.date() == start.date() else "%d %b %H:%M")
        beginning = start.strftime("%H:%M" if start.date() == datetime.fromtimestamp(now).date() else "%d %b %H:%M")
        return f"{beginning}–{end} · {event['title']}"

    return (
        describe(current) if current else QCoreApplication.translate("epg", "Programme information unavailable"),
        (
            QCoreApplication.translate("epg", "Next: {programme}").format(programme=describe(following))
            if following
            else QCoreApplication.translate("epg", "Next programme information unavailable")
        ),
    )


def search_events(
    catalogue: list[tuple[str, str]],
    cache: dict[str, list[ProgrammeEvent]],
    query: str,
    now: float,
    *,
    genre_major: int | None = None,
) -> list[SearchMatch]:
    terms = query.casefold().split()
    horizon = now + EPG_WINDOW_SECONDS
    matches: list[SearchMatch] = []
    for number, (uuid, name) in enumerate(catalogue, start=1):
        for event in cache.get(uuid, []):
            if event["stop"] <= now or event["start"] >= horizon:
                continue
            if genre_major is not None and not any(
                genre_major_code(code) == genre_major for code in event.get("genre", [])
            ):
                continue
            if terms:
                genres = " ".join(event_genres(event) + event_genres(event, major_only=True))
                haystack = " ".join((
                    name,
                    event["title"],
                    event.get("subtitle", ""),
                    event.get("summary", ""),
                    event.get("description", ""),
                    genres,
                )).casefold()
                if not all(term in haystack for term in terms):
                    continue
            matches.append({
                "channel_uuid": uuid,
                "channel_name": name,
                "channel_number": number,
                "event": event,
                "live": event["start"] <= now < event["stop"],
            })
    matches.sort(key=lambda item: (
        0 if item["live"] else 1,
        item["channel_number"] if item["live"] else item["event"]["start"],
        item["channel_number"],
    ))
    return matches


def live_events(events: Any, now: float) -> list[ProgrammeEvent]:
    horizon = now + EPG_WINDOW_SECONDS
    return [
        event for event in valid_events(events)
        if event["stop"] > now and event["start"] < horizon
    ][:MAX_EVENTS_PER_CHANNEL]


def load_cache(path: Path | None, channels: list[str], now: float) -> dict[str, list[ProgrammeEvent]]:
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


def bounded_cache(cache: dict[str, list[ProgrammeEvent]], preferred: str) -> dict[str, list[ProgrammeEvent]]:
    result: dict[str, list[ProgrammeEvent]] = {}
    size = 64
    for key in [preferred] + [channel for channel in cache if channel != preferred]:
        if key not in cache:
            continue
        value = cache[key]
        cost = len(json.dumps({key: value}).encode())
        if size + cost <= MAX_CACHE_BYTES:
            result[key] = value
            size += cost
    return result


def _persist_cache(
    path: Path | None,
    snapshot: dict[str, list[ProgrammeEvent]],
    allowed: list[str],
    preferred: str,
) -> bool:
    if path is None:
        return False
    timestamp = time.time()
    stored = {key: live_events(value, timestamp) for key, value in snapshot.items() if key in allowed}
    try:
        private_json(path, {"version": 1, "channels": bounded_cache(stored, preferred)})
        return True
    except (OSError, ValueError):
        return False  # A read-only profile must never stop TV playback.


class ProgrammeGuide(QObject):
    changed = Signal(str, str)
    catalogue_changed = Signal()
    loaded = Signal(int, str, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.backend: Any = None
        self.channel: str = ""
        self.channels: list[str] = []
        self.cache: dict[str, list[ProgrammeEvent]] = {}
        self.path: Path | None = None
        self.events: list[ProgrammeEvent] = []
        self.generation: int = 0
        self.worker: threading.Thread | None = None
        self.closed: bool = False
        self.next_query: dict[str, float] = {}
        self.next_background: float = 0.0
        self._fast_refresh: set[str] = set()
        self._cache_dirty: bool = False
        self._worker_outcome: dict[str, bool] | None = None
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)
        self.loaded.connect(self.completed, Qt.ConnectionType.QueuedConnection)

    def configure(self, backend: Any, channels: list[str]) -> None:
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
            self._fast_refresh.clear()
            self._cache_dirty = False
        self.channels = channels
        self._fast_refresh &= set(channels)
        self.cache = {key: value for key, value in self.cache.items() if key in channels or key == self.channel}
        if backend is not None and channels:
            self.timer.start()
        self.publish()

    def select(self, backend: Any, channel: str) -> None:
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

    def request_refresh(self) -> None:
        """Prioritize a fast, read-only sweep of all favourites from the backend EPG."""
        if self.closed or self.backend is None or not self.channels:
            return
        for channel in self.channels:
            self.next_query[channel] = 0
        self.next_background = 0.0
        self._fast_refresh = set(self.channels)
        self.timer.start()
        self.tick()

    def _queue_missing_refresh(self, wall_now: float) -> None:
        missing = [
            entry for entry in self.channels
            if entry != self.channel and current_next(self.for_channel(entry), wall_now)[0] is None
        ]
        if not missing:
            return
        for entry in missing:
            self.next_query[entry] = 0
        self._fast_refresh.update(missing)

    def for_channel(self, channel: str) -> list[ProgrammeEvent]:
        return self.cache.get(channel, [])

    def publish(self) -> None:
        self.events = self.for_channel(self.channel)
        self.changed.emit(*programme_text(self.events, time.time()))
        self.catalogue_changed.emit()

    def tick(self) -> None:
        if self.closed or self.backend is None:
            return
        self.publish()
        now = time.monotonic()
        if self.worker is not None:
            return
        if self.channel and now >= self.next_query.get(self.channel, 0):
            channel = self.channel
        elif self._fast_refresh:
            channel = next(
                (entry for entry in self.channels
                 if entry in self._fast_refresh and now >= self.next_query.get(entry, 0)),
                "",
            )
            if not channel:
                self._fast_refresh.clear()
        elif now >= self.next_background:
            due = [entry for entry in self.channels if now >= self.next_query.get(entry, 0)]
            channel = min(due, key=lambda entry: self.next_query.get(entry, 0)) if due else ""
        else:
            channel = ""
        if not channel:
            return
        self._fast_refresh.discard(channel)
        persist = not self._fast_refresh
        dirty = self._cache_dirty
        backend, generation, path = self.backend, self.generation, self.path
        wall_now = time.time()
        has_current = current_next(self.for_channel(channel), wall_now)[0] is not None
        if channel == self.channel:
            interval = 30 if has_current else 10
        else:
            interval = 120
        self.next_query[channel] = now + interval
        self.next_background = now + 2
        snapshot = dict(self.cache)
        allowed = list(self.channels)
        preferred = self.channel or channel
        outcome = {"updated": False, "wrote": False}
        self._worker_outcome = outcome

        def query():
            try:
                entries = programme_events(backend.api(), channel)
            except (OSError, ValueError):
                entries = None
            updated = bool(entries) and entries != snapshot.get(channel)
            outcome["updated"] = updated
            # Empty/transient responses must not erase still-valid broadcast schedules.
            if entries:
                snapshot[channel] = entries
            if path is not None and persist and (
                dirty or (entries and (updated or not path.exists()))
            ):
                outcome["wrote"] = _persist_cache(path, snapshot, allowed, preferred)
            self.loaded.emit(generation, channel, entries)

        self.worker = threading.Thread(target=query, name="programme-metadata", daemon=True)
        self.worker.start()

    def completed(self, generation: int, channel: str, events: list[ProgrammeEvent] | None) -> None:
        outcome = self._worker_outcome
        self._worker_outcome = None
        if self.worker is not None:
            self.worker.join()
            self.worker = None
        if self.closed:
            return
        if generation == self.generation:
            if outcome is not None:
                if outcome["wrote"]:
                    self._cache_dirty = False
                elif outcome["updated"]:
                    self._cache_dirty = True
            if channel in self.channels and events:
                wall_now = time.time()
                had_current = current_next(self.for_channel(channel), wall_now)[0] is not None
                live = live_events(events, wall_now)
                self.cache[channel] = live
                has_current = current_next(live, wall_now)[0] is not None
                if channel == self.channel:
                    self.next_query[channel] = time.monotonic() + (30 if has_current else 10)
                    if not had_current and has_current:
                        self._queue_missing_refresh(wall_now)
        self.tick()

    def close(self) -> None:
        self.closed = True
        self.generation += 1
        self._fast_refresh.clear()
        self.timer.stop()
        if self._cache_dirty and self.path is not None and self.cache:
            if _persist_cache(self.path, dict(self.cache), list(self.channels), self.channel):
                self._cache_dirty = False
