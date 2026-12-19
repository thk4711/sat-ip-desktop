"""Optional, user-triggered release update check with .zsync delta discovery."""
from dataclasses import dataclass
import ipaddress
import json
import os
import platform
import re
from typing import Any
import urllib.error
import urllib.request
from urllib.parse import urlsplit


DEFAULT_UPDATE_URL = "https://api.github.com/repos/satip-desktop/satip-desktop/releases/latest"
MAX_RESPONSE_BYTES = 128 * 1024
DEFAULT_TIMEOUT = 8.0
_VERSION_RE = re.compile(r"^v?([0-9]+).([0-9]+).([0-9]+)(?:(rc|.dev)([0-9]+))?$")


@dataclass(frozen=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    available: bool
    release_url: str
    asset_name: str = ""
    asset_url: str = ""
    zsync_url: str = ""
    is_prerelease: bool = False


def parse_version(text: str) -> tuple[int, int, int, int, int]:
    """Parse a release version into a comparable tuple (dev < rc < final)."""
    if not isinstance(text, str):
        raise ValueError("Invalid version string")
    match = _VERSION_RE.fullmatch(text.strip())
    if not match:
        raise ValueError(f"Unsupported version format: {text}")
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    kind, number = match.group(4), match.group(5)
    if kind == ".dev":
        stage = 0
        seq = int(number)
    elif kind == "rc":
        stage = 1
        seq = int(number)
    else:
        stage = 2
        seq = 0
    return (major, minor, patch, stage, seq)


def is_newer(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def validate_release_url(url: str) -> str:
    """Validate an HTTPS release or asset URL, rejecting credentials and private hosts."""
    if not isinstance(url, str):
        raise ValueError("Invalid release URL")
    cleaned = url.strip()
    if (not cleaned or len(cleaned) > 2048
            or any(c.isspace() or ord(c) < 32 for c in cleaned)
            or "\\" in cleaned):
        raise ValueError("Invalid release URL")
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid release URL") from None
    if (parsed.scheme != "https" or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or port == 0):
        raise ValueError("Release URLs must use HTTPS without embedded credentials")
    host = parsed.hostname.lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise ValueError("Release URL cannot point to a local host")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None and not addr.is_global:
        raise ValueError("Release URL cannot point to a non-public address")
    return cleaned


def normalized_arch(arch: str | None = None) -> str:
    raw = (arch or platform.machine()).strip().lower()
    if raw in ("x86_64", "amd64"):
        return "x86_64"
    if raw in ("aarch64", "arm64"):
        return "aarch64"
    return raw


def parse_release_payload(data: Any, current_version: str, *, arch: str | None = None) -> UpdateInfo:
    if not isinstance(data, dict):
        raise ValueError("Invalid release metadata")
    raw_tag = data.get("tag_name") or data.get("version")
    if not isinstance(raw_tag, str) or not raw_tag.strip():
        raise ValueError("Release metadata is missing a version tag")
    latest = raw_tag.strip().lstrip("v")
    # Validate both versions before comparison.
    available = is_newer(latest, current_version)
    release_url = ""
    raw_html = data.get("html_url")
    if isinstance(raw_html, str) and raw_html.strip():
        release_url = validate_release_url(raw_html)
    target_arch = normalized_arch(arch)
    appimage_suffix = f"-{target_arch}.AppImage"
    zsync_suffix = f"-{target_arch}.AppImage.zsync"
    asset_name = ""
    asset_url = ""
    zsync_url = ""
    assets = data.get("assets", [])
    if isinstance(assets, list):
        for item in assets:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            dl = item.get("browser_download_url")
            if not isinstance(name, str) or not isinstance(dl, str):
                continue
            try:
                safe_dl = validate_release_url(dl)
            except ValueError:
                continue
            if name.endswith(appimage_suffix) and not asset_name:
                asset_name = name
                asset_url = safe_dl
            elif name.endswith(zsync_suffix) and not zsync_url:
                zsync_url = safe_dl
    return UpdateInfo(
        current_version=current_version,
        latest_version=latest,
        available=available,
        release_url=release_url,
        asset_name=asset_name,
        asset_url=asset_url,
        zsync_url=zsync_url,
        is_prerelease=bool(data.get("prerelease", False)),
    )


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        validate_release_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def zsync_command(zsync_url: str, existing_appimage: str | None = None) -> str:
    """Format a safe shell command for updating an AppImage via zsync."""
    safe_url = validate_release_url(zsync_url)
    if existing_appimage:
        return f"zsync -i {existing_appimage!r} {safe_url}"
    return f"zsync {safe_url}"


def check_for_updates(
    current_version: str,
    *,
    api_url: str | None = None,
    arch: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> UpdateInfo:
    """Query the configured HTTPS release metadata endpoint on user request."""
    url = validate_release_url(api_url or os.environ.get("SATIP_DESKTOP_UPDATE_URL") or DEFAULT_UPDATE_URL)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"SAT-IP-Desktop/{current_version}",
        },
    )
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            payload = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise ValueError(f"Update server returned HTTP {error.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ValueError("Could not reach the update server") from None
    if len(payload) > MAX_RESPONSE_BYTES:
        raise ValueError("Update response exceeded size limit")
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("Invalid update metadata") from None
    return parse_release_payload(data, current_version, arch=arch)
