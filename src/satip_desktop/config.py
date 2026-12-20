"""Validated desktop preferences. Passwords are deliberately session-only."""
from dataclasses import asdict, dataclass, field
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Connection:
    address: str = "http://127.0.0.1:9981"
    channel_uuid: str = ""
    channel_name: str = "TV"
    username: str = ""
    trusted_http: bool = False

    def validate(self, require_channel: bool = True) -> "Connection":
        if (not all(isinstance(value, str) for value in (self.address, self.channel_uuid,
                                                        self.channel_name, self.username))
                or type(self.trusted_http) is not bool):
            raise ValueError("Invalid connection settings")
        try:
            parsed = urlsplit(self.address)
            port = parsed.port
        except ValueError:
            raise ValueError("Invalid Tvheadend address") from None
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                or port == 0 or any(c.isspace() or ord(c) < 32 for c in self.address)
                or "\\" in self.address):
            raise ValueError("Use an HTTP(S) server address without credentials or a path")
        try:
            loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = False  # Hostnames do not prove that a server is local.
        if parsed.scheme == "http" and not loopback and not self.trusted_http:
            raise ValueError("Unencrypted remote access requires trusted-network acknowledgement")
        if (self.channel_uuid or require_channel) and not re.fullmatch(r"[0-9a-fA-F]{32}", self.channel_uuid):
            raise ValueError("Enter the channel's 32-character Tvheadend UUID")
        if (not self.channel_name.strip() or len(self.channel_name) > 200
                or any(ord(c) < 32 for c in self.channel_name)):
            raise ValueError("Enter a channel name of at most 200 characters")
        if (len(self.username) > 256 or ":" in self.username
                or any(ord(c) < 32 for c in self.username)):
            raise ValueError("Invalid playback username")
        return self

    def stream_url(self) -> str:
        self.validate()
        return self.address.rstrip("/") + f"/stream/channel/{self.channel_uuid}?profile=pass"


@dataclass(frozen=True)
class Preferences:
    connection: Connection = field(default_factory=Connection)
    volume: int = 60
    mute: bool = False
    width: int = 1100
    height: int = 700
    x: int | None = None
    y: int | None = None
    maximized: bool = False
    sidebar_visible: bool = False
    timeshift_enabled: bool = True
    timeshift_gib: int = 4
    all_languages: bool = False
    audio_languages: list[str] = field(default_factory=lambda: ["deu"])
    prefer_surround: bool = False
    include_accessibility_audio: bool = False
    hardware_decoding: bool = False
    ui_language: str = "system"

    def validate(self) -> "Preferences":
        from .languages import normalize_language
        if not isinstance(self.ui_language, str) or self.ui_language not in ("system", "en", "de"):
            raise ValueError("Invalid interface language")
        if (type(self.all_languages) is not bool or not isinstance(self.audio_languages, list)
                or len(self.audio_languages) > 256
                or any(not isinstance(code, str) or normalize_language(code) != code
                       for code in self.audio_languages)
                or len(set(self.audio_languages)) != len(self.audio_languages)
                or (not self.all_languages and not self.audio_languages)):
            raise ValueError("Select at least one audio language or all languages")
        if type(self.volume) is not int or not 0 <= self.volume <= 100:
            raise ValueError("Invalid volume")
        if type(self.mute) is not bool or type(self.connection.trusted_http) is not bool:
            raise ValueError("Invalid preference flag")
        if type(self.timeshift_enabled) is not bool:
            raise ValueError("Invalid time-shift preference")
        if (type(self.prefer_surround) is not bool
                or type(self.include_accessibility_audio) is not bool
                or type(self.hardware_decoding) is not bool):
            raise ValueError("Invalid playback preference")
        if type(self.timeshift_gib) is not int or not 1 <= self.timeshift_gib <= 64:
            raise ValueError("Time-shift storage limit must be between 1 and 64 GiB")
        if (type(self.width) is not int or not 480 <= self.width <= 7680
                or type(self.height) is not int or not 320 <= self.height <= 4320):
            raise ValueError("Invalid window dimensions")
        if (type(self.maximized) is not bool or type(self.sidebar_visible) is not bool
                or (self.x is None) != (self.y is None)
                or any(value is not None and (type(value) is not int or not -32768 <= value <= 32767)
                       for value in (self.x, self.y))):
            raise ValueError("Invalid window state")
        self.connection.validate(require_channel=False)
        return self


def preferences_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        candidate = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        base = candidate if candidate.is_absolute() else Path.home() / ".config"
    return base / "satip-desktop/preferences.json"


def load_preferences(path: Path) -> Preferences:
    if not path.exists():
        return Preferences()
    try:
        if path.stat().st_size > 16384:
            raise ValueError
        values = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(values, dict):
            raise ValueError
        return Preferences(**{**values, "connection": Connection(**values["connection"])}).validate()
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("Cannot read desktop preferences; the existing file was not changed") from None


def save_preferences(path: Path, preferences: Preferences) -> None:
    preferences.validate()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, name = tempfile.mkstemp(prefix=".preferences-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(asdict(preferences), output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
