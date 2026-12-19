"""DVB-S satellite table indexing and transponder loading without Tvheadend scanfile collisions."""
from collections.abc import Iterator
from pathlib import Path
import re
from typing import Any

from .backend import BackendError

TABLES = Path("/usr/share/dvb/dvb-s")
DEFAULT_SATELLITE = "19.2E"

_FILENAME_RE = re.compile(r"^(?P<name>.+?)-(?P<deg>\d+(?:\.\d+)?)(?P<hem>[EWew])$")
_ORBITAL_RE = re.compile(r"^(?P<deg>\d+(?:\.\d+)?)(?P<hem>[EWew])$")

# Curated names and ordering for common European / regional DVB-S orbital positions.
KNOWN_SATELLITES: tuple[tuple[str, str], ...] = (
    ("19.2E", "Astra 19.2°E"),
    ("13.0E", "Hotbird 13.0°E"),
    ("28.2E", "Astra 28.2°E"),
    ("23.5E", "Astra 23.5°E"),
    ("9.0E", "Eutelsat 9.0°E"),
    ("16.0E", "Eutelsat 16.0°E"),
    ("4.8E", "Astra 4.8°E"),
    ("7.0E", "Eutelsat 7.0°E"),
    ("0.8W", "Thor / Intelsat 0.8°W"),
    ("5.0W", "Eutelsat 5.0°W"),
    ("30.0W", "Hispasat 30.0°W"),
    ("42.0E", "Türksat 42.0°E"),
    ("26.0E", "Badr 26.0°E"),
    ("7.0W", "Nilesat 7.0°W"),
)
_KNOWN_LABELS: dict[str, str] = dict(KNOWN_SATELLITES)
_KNOWN_ORDER: dict[str, int] = {pos: idx for idx, (pos, _label) in enumerate(KNOWN_SATELLITES)}

# Major FTA transponders prioritized at the start of full scans and used by Quick scan.
PRIORITY_FREQUENCIES: dict[str, tuple[int, ...]] = {
    "19.2E": (11494000, 11362000, 11347000, 11582000, 11053000, 10891000, 12188000, 12545000),
    "13.0E": (10992000, 11766000, 11034000, 11623000, 11541000, 11137000, 12322000),
    "28.2E": (10773000, 10803000, 10818000, 10847000, 10891000, 10906000, 11023000, 11307000),
    "23.5E": (12168000, 11836000, 12070000, 12344000, 12525000),
}


def normalize_orbital_pos(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Invalid satellite orbital position")
    match = _ORBITAL_RE.fullmatch(value.strip())
    if not match:
        raise ValueError("Invalid satellite orbital position")
    deg = float(match.group("deg"))
    if not 0.0 <= deg <= 180.0:
        raise ValueError("Invalid satellite orbital position")
    return f"{deg:.1f}{match.group('hem').upper()}"


def format_orbital_pos(orbital_pos: str) -> str:
    pos = normalize_orbital_pos(orbital_pos)
    return f"{pos[:-1]}°{pos[-1]}"


def satellite_label(orbital_pos: str, fallback_name: str = "") -> str:
    pos = normalize_orbital_pos(orbital_pos)
    if pos in _KNOWN_LABELS:
        return _KNOWN_LABELS[pos]
    degree = format_orbital_pos(pos)
    cleaned = fallback_name.replace("_", " ").replace("-", " ").strip()
    return f"{cleaned} {degree}" if cleaned else degree


def network_name(orbital_pos: str) -> str:
    pos = normalize_orbital_pos(orbital_pos)
    # Keep the historical name for Astra 19.2E so existing profiles reuse their network.
    if pos == DEFAULT_SATELLITE:
        return "SAT-IP Desktop Astra 19.2E"
    return f"SAT-IP Desktop {pos}"


def priority_frequencies(orbital_pos: str) -> tuple[int, ...]:
    try:
        pos = normalize_orbital_pos(orbital_pos)
    except ValueError:
        return ()
    return PRIORITY_FREQUENCIES.get(pos, ())


def _table_groups(directory: Path) -> dict[str, list[tuple[str, Path]]]:
    groups: dict[str, list[tuple[str, Path]]] = {}
    if not directory.is_dir():
        return groups
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        match = _FILENAME_RE.fullmatch(path.name)
        if not match:
            continue
        try:
            pos = normalize_orbital_pos(f"{match.group('deg')}{match.group('hem')}")
        except ValueError:
            continue
        groups.setdefault(pos, []).append((match.group("name"), path))
    return groups


def available_satellites(directory: Path = TABLES) -> list[dict[str, str]]:
    """Return discovered DVB-S orbital positions with friendly labels."""
    groups = _table_groups(directory)
    if not groups:
        return [{"id": DEFAULT_SATELLITE, "orbital_pos": DEFAULT_SATELLITE,
                 "label": satellite_label(DEFAULT_SATELLITE)}]
    entries: list[dict[str, str]] = []
    for pos, files in groups.items():
        # Pick the shortest base name (e.g. "Hotbird" over "Hotbird-13B") for uncurated slots.
        base = min((name for name, _path in files), key=len)
        entries.append({"id": pos, "orbital_pos": pos, "label": satellite_label(pos, base)})
    entries.sort(key=lambda item: (
        _KNOWN_ORDER.get(item["id"], len(_KNOWN_ORDER)),
        item["label"].casefold(),
    ))
    return entries


def sections(text: str) -> Iterator[dict[str, str]]:
    # DVBv5 tables repeat broadcaster section names: ConfigParser would merge
    # distinct transponders. Treat every section as an independent tuning record.
    record: dict[str, str] | None = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            if record:
                yield record
            record = {}
        elif record is not None and "=" in line:
            key, value = line.split("=", 1)
            record[key.strip()] = value.strip()
    if record:
        yield record


def transponders(directory: Path = TABLES, satellite: str = DEFAULT_SATELLITE) -> list[dict[str, Any]]:
    try:
        pos = normalize_orbital_pos(satellite)
    except ValueError:
        raise BackendError("Invalid satellite orbital position") from None
    groups = _table_groups(directory)
    files = [path for _name, path in groups.get(pos, [])]
    if not files:
        raise BackendError(f"Installed {satellite_label(pos)} satellite tables are missing")
    result: dict[tuple[int, str], dict[str, Any]] = {}
    for path in files:
        for record in sections(path.read_text(encoding="utf-8", errors="replace")):
            try:
                system = {"DVBS": "DVB-S", "DVBS2": "DVB-S2"}[record["DELIVERY_SYSTEM"]]
                pol = {"HORIZONTAL": "H", "VERTICAL": "V"}[record["POLARIZATION"]]
                frequency, rate = int(record["FREQUENCY"]), int(record["SYMBOL_RATE"])
                if not 10000000 <= frequency <= 30000000 or not 100000 <= rate <= 60000000:
                    raise ValueError("Invalid satellite tuning range")
                if not 10700000 <= frequency <= 12750000:
                    continue  # Tables also contain Ka-band feeds; conventional LNB is Ku-only.
                modulation = record.get("MODULATION", "QPSK" if system == "DVB-S" else "AUTO")
                modulation = {"APSK/16": "16APSK", "APSK/32": "32APSK"}.get(modulation, modulation)
                node = {"delsys": system, "frequency": frequency, "symbolrate": rate,
                        "polarisation": pol, "modulation": modulation,
                        "fec": record.get("INNER_FEC", "AUTO")}
            except (KeyError, ValueError):
                raise BackendError(f"Invalid installed {satellite_label(pos)} satellite table") from None
            # Several spacecraft tables overlap. Preserve the first definition,
            # like Tvheadend import, rather than creating duplicate RF muxes.
            result.setdefault((frequency, pol), node)
    if not 1 <= len(result) <= 512:
        raise BackendError(f"Missing or oversized {satellite_label(pos)} satellite table")
    return list(result.values())
