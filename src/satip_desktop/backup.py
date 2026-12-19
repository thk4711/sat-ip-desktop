"""Credential-free JSON backup and restore for favourites and desktop preferences."""
from dataclasses import replace
import json
from pathlib import Path
import stat
from typing import Any

from .config import Preferences
from .core.satellites import DEFAULT_SATELLITE, normalize_orbital_pos
from .local_backend import private_json, source_url

BACKUP_FORMAT = "satip-desktop-backup"
BACKUP_VERSION = 1
MAX_BACKUP_BYTES = 256 * 1024
MAX_FAVOURITES = 1000

_PORTABLE_PREF_FIELDS = (
    "volume",
    "mute",
    "timeshift_enabled",
    "timeshift_gib",
    "all_languages",
    "audio_languages",
    "prefer_surround",
    "include_accessibility_audio",
    "hardware_decoding",
    "ui_language",
)


def build_backup(
    preferences: Preferences,
    source: dict[str, Any] | None,
    favourites: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a portable, credential-free backup payload."""
    preferences.validate()
    prefs_payload = {
        "volume": preferences.volume,
        "mute": preferences.mute,
        "timeshift_enabled": preferences.timeshift_enabled,
        "timeshift_gib": preferences.timeshift_gib,
        "all_languages": preferences.all_languages,
        "audio_languages": list(preferences.audio_languages),
        "prefer_surround": preferences.prefer_surround,
        "include_accessibility_audio": preferences.include_accessibility_audio,
        "hardware_decoding": preferences.hardware_decoding,
        "ui_language": preferences.ui_language,
    }
    src = source or {}
    source_payload: dict[str, Any] = {
        "url": source_url(src.get("url", "")),
        "position": src.get("position", 1) if isinstance(src.get("position", 1), int) and 1 <= src.get("position", 1) <= 4 else 1,
    }
    sat_map = src.get("satellites")
    if isinstance(sat_map, dict) and sat_map:
        source_payload["satellites"] = {
            str(k): normalize_orbital_pos(v)
            for k, v in sat_map.items()
            if str(k) in ("1", "2", "3", "4") and isinstance(v, str)
        }
    fav_payload = []
    for entry in favourites[:MAX_FAVOURITES]:
        name = str(entry.get("name") or "").strip()
        if not name or len(name) > 200 or any(ord(c) < 32 for c in name):
            continue
        item: dict[str, str] = {"name": name}
        service_uuid = entry.get("service_uuid")
        if isinstance(service_uuid, str) and service_uuid:
            item["service_uuid"] = service_uuid
        sat = entry.get("satellite")
        if isinstance(sat, str) and sat:
            try:
                item["satellite"] = normalize_orbital_pos(sat)
            except ValueError:
                pass
        fav_payload.append(item)
    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "preferences": prefs_payload,
        "source": source_payload,
        "favourites": fav_payload,
    }


def export_backup(
    path: Path,
    preferences: Preferences,
    source: dict[str, Any] | None,
    favourites: list[dict[str, Any]],
) -> None:
    target = Path(path)
    if target.is_symlink():
        raise ValueError("Refusing to overwrite a symbolic link")
    payload = build_backup(preferences, source, favourites)
    private_json(target, payload)


def validate_backup(raw: Any, base_preferences: Preferences | None = None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Backup file must contain a JSON object")
    if raw.get("format") != BACKUP_FORMAT or raw.get("version") != BACKUP_VERSION:
        raise ValueError("Unsupported backup file format or version")
    if "password" in raw or "credentials" in raw:
        raise ValueError("Backup file contains unexpected fields")

    base = base_preferences or Preferences()
    prefs_raw = raw.get("preferences", {})
    if not isinstance(prefs_raw, dict):
        raise ValueError("Invalid preferences section in backup")
    unknown_pref_keys = set(prefs_raw) - set(_PORTABLE_PREF_FIELDS)
    if unknown_pref_keys:
        raise ValueError("Backup preferences contain unsupported fields")
    try:
        merged_prefs = replace(base, **prefs_raw).validate()
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid preferences in backup file") from exc

    source_raw = raw.get("source", {})
    if not isinstance(source_raw, dict):
        raise ValueError("Invalid tuner source section in backup")
    url = source_url(source_raw.get("url", ""))
    position = source_raw.get("position", 1)
    if type(position) is not int or not 1 <= position <= 4:
        raise ValueError("Invalid satellite input in backup file")
    satellites: dict[str, str] = {}
    if "satellites" in source_raw:
        sat_raw = source_raw["satellites"]
        if not isinstance(sat_raw, dict):
            raise ValueError("Invalid satellites section in backup file")
        for key, pos in sat_raw.items():
            if not isinstance(key, str) or key not in ("1", "2", "3", "4") or not isinstance(pos, str):
                raise ValueError("Invalid satellite entry in backup file")
            satellites[key] = normalize_orbital_pos(pos)

    favs_raw = raw.get("favourites", [])
    if not isinstance(favs_raw, list) or len(favs_raw) > MAX_FAVOURITES:
        raise ValueError("Invalid favourites list in backup file")
    favourites: list[dict[str, str]] = []
    for item in favs_raw:
        if not isinstance(item, dict):
            raise ValueError("Invalid favourite entry in backup file")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 200 or any(ord(c) < 32 for c in name):
            raise ValueError("Invalid favourite channel name in backup file")
        entry: dict[str, str] = {"name": name.strip()}
        service_uuid = item.get("service_uuid")
        if service_uuid is not None:
            if not isinstance(service_uuid, str) or len(service_uuid) > 64:
                raise ValueError("Invalid service UUID in backup file")
            entry["service_uuid"] = service_uuid
        sat = item.get("satellite")
        if sat is not None:
            if not isinstance(sat, str):
                raise ValueError("Invalid satellite in backup file")
            entry["satellite"] = normalize_orbital_pos(sat)
        favourites.append(entry)

    return {
        "preferences": merged_prefs,
        "source": {"url": url, "position": position, "satellites": satellites},
        "favourites": favourites,
    }


def load_backup(path: Path, base_preferences: Preferences | None = None) -> dict[str, Any]:
    target = Path(path)
    try:
        info = target.lstat()
    except OSError:
        raise ValueError("Cannot open the selected backup file") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError("Backup path must be a regular file")
    if info.st_size > MAX_BACKUP_BYTES:
        raise ValueError("Backup file is too large")
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("Cannot parse the selected backup file") from None
    return validate_backup(raw, base_preferences=base_preferences)


def match_favourites(
    imported: list[dict[str, str]],
    candidates: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Match imported favourites to current scanned candidates by UUID, then name."""
    by_uuid = {entry["service_uuid"]: entry for entry in candidates if entry.get("service_uuid")}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for entry in candidates:
        name = str(entry.get("name") or "").strip().casefold()
        if name:
            by_name.setdefault(name, []).append(entry)
    matched: list[dict[str, Any]] = []
    seen: set[str] = set()
    missing: list[str] = []
    for item in imported:
        found = by_uuid.get(item.get("service_uuid", ""))
        if found is None:
            options = by_name.get(item["name"].casefold(), [])
            if options:
                want_sat = item.get("satellite")
                found = next(
                    (opt for opt in options
                     if want_sat and opt.get("satellite", DEFAULT_SATELLITE) == want_sat),
                    options[0],
                )
        if found is None:
            missing.append(item["name"])
        elif found["service_uuid"] not in seen:
            seen.add(found["service_uuid"])
            matched.append(found)
    return matched, missing
