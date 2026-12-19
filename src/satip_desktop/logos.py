"""On-demand TV station logo (picons) download, verification, storage and lookup."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tarfile
import threading
import time
from typing import Any
import urllib.error
import urllib.request

from .updates import _HttpsOnlyRedirectHandler, validate_release_url

DEFAULT_PICONS_URL = "https://api.github.com/repos/picons/picons/releases/latest"
MAX_METADATA_BYTES = 512 * 1024
MAX_ARCHIVE_BYTES = 96 * 1024 * 1024
MAX_MEMBER_BYTES = 2 * 1024 * 1024
MAX_TOTAL_EXTRACTED_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 60_000
DOWNLOAD_CHUNK_BYTES = 64 * 1024
DEFAULT_TIMEOUT = 15.0
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_PIXMAP_CACHE = 512

_ORBITAL_RE = re.compile(r"^(?P<deg>\d+(?:\.\d+)?)(?P<hem>[EWew])$")
_DISALLOWED_UTF8_SNP_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SRP_RE = re.compile(r"^1_0_[0-9A-F]+_[0-9A-F]+_[0-9A-F]+_[0-9A-F]+_[0-9A-F]+_0_0_0$")

# Asset prefixes in picons/picons GitHub Releases:
#   dark.on.transparent  -> dark ink for light UI backgrounds
#   light.on.transparent -> light ink for dark UI backgrounds
_ASSET_SPECS: tuple[tuple[str, str, str], ...] = (
    ("srp", "light_ui", "srp-full.100x60-86x46.dark.on.transparent_"),
    ("srp", "dark_ui", "srp-full.100x60-86x46.light.on.transparent_"),
    ("utf8snp", "light_ui", "utf8snp-full.100x60-86x46.dark.on.transparent_"),
    ("utf8snp", "dark_ui", "utf8snp-full.100x60-86x46.light.on.transparent_"),
)


class DownloadCancelled(Exception):
    """Raised when the user cancels an in-progress logo pack download."""


@dataclass(frozen=True)
class PiconsAsset:
    kind: str
    theme: str
    name: str
    url: str
    size: int = 0
    sha256: str = ""


@dataclass(frozen=True)
class PiconsRelease:
    tag: str
    assets: tuple[PiconsAsset, ...]


@dataclass(frozen=True)
class LogoStatus:
    tag: str
    downloaded_at: int
    logo_count: int
    total_bytes: int


def logos_directory() -> Path:
    """Return the per-user XDG cache directory for downloaded station logos."""
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    if not base.is_absolute():
        base = Path.home() / ".cache"
    return base / "satip-desktop" / "logos"


def format_size(num_bytes: int) -> str:
    """Format a byte count into a short human-readable string."""
    if num_bytes < 1024:
        return f"{max(0, num_bytes)} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KiB"
    return f"{num_bytes / (1024 * 1024):.1f} MiB"


def orbital_namespace(orbital_pos: str) -> int:
    """Compute the Enigma2/Tvheadend DVB-S namespace integer for an orbital position."""
    if not isinstance(orbital_pos, str):
        raise ValueError("Invalid satellite orbital position")
    match = _ORBITAL_RE.fullmatch(orbital_pos.strip())
    if not match:
        raise ValueError("Invalid satellite orbital position")
    deg = float(match.group("deg"))
    if not 0.0 <= deg <= 180.0:
        raise ValueError("Invalid satellite orbital position")
    hem = match.group("hem").upper()
    tenths = round(deg * 10) if hem == "E" else round((360.0 - deg) * 10) % 3600
    return tenths << 16


def build_service_ref(
    stype: int | None,
    sid: int | None,
    tsid: int | None,
    onid: int | None,
    orbital_pos: str,
) -> str:
    """Build an Enigma2/Tvheadend SRP string (1_0_STYPE_SID_TSID_ONID_NS_0_0_0)."""
    if (not isinstance(stype, int) or isinstance(stype, bool)
            or not isinstance(sid, int) or isinstance(sid, bool)
            or not isinstance(tsid, int) or isinstance(tsid, bool)
            or not isinstance(onid, int) or isinstance(onid, bool)):
        return ""
    if (not 1 <= stype <= 0xFF or not 1 <= sid <= 0xFFFF
            or not 0 <= tsid <= 0xFFFE or not 0 <= onid <= 0xFFFE):
        return ""
    try:
        namespace = orbital_namespace(orbital_pos)
    except ValueError:
        return ""
    return f"1_0_{stype:X}_{sid:X}_{tsid:X}_{onid:X}_{namespace:X}_0_0_0"


def srp_wildcard_key(service_ref: str) -> str:
    """Extract SID_TSID_ONID_NS from a full SRP string to ignore service-type variants."""
    if not isinstance(service_ref, str):
        return ""
    cleaned = service_ref.strip().upper()
    if not _SRP_RE.fullmatch(cleaned):
        return ""
    parts = cleaned.split("_")
    return f"{parts[3]}_{parts[4]}_{parts[5]}_{parts[6]}"


def utf8_snp_key(name: str) -> str:
    """Normalize a channel name following OpenPLi / picons UTF8-SNP rules."""
    if not isinstance(name, str):
        return ""
    cleaned = _DISALLOWED_UTF8_SNP_RE.sub("", name.strip().lower()).rstrip(".")
    return cleaned.strip()


def utf8_snp_candidates(name: str) -> list[str]:
    """Return ordered UTF8-SNP lookup candidates for a channel name."""
    primary = utf8_snp_key(name)
    if not primary:
        return []
    candidates = [primary]
    for suffix in (" hd", " sd"):
        if primary.endswith(suffix):
            stripped = primary[: -len(suffix)].rstrip(". ")
            if stripped and stripped not in candidates:
                candidates.append(stripped)
    return candidates


def _check_no_symlinks(path: Path) -> None:
    resolved = path.absolute()
    if any(item.is_symlink() for item in (resolved, *resolved.parents)):
        raise ValueError("The station logo cache path cannot contain symbolic links.")


def _ensure_cache_parent(parent: Path) -> Path:
    parent = parent.absolute()
    _check_no_symlinks(parent)
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if parent.stat().st_uid != os.getuid():
        raise ValueError("The application cache folder belongs to another user.")
    return parent


def _normalize_member_path(raw: str) -> str:
    """Validate and normalize a tar member path, rejecting absolute paths and traversal."""
    if not raw or raw.startswith("/") or "\\" in raw or "\x00" in raw:
        raise ValueError("Logo archive contains an unsafe path.")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError("Logo archive contains path traversal.")
        parts.append(part)
    if not parts:
        raise ValueError("Logo archive contains an empty path.")
    return "/".join(parts)


def parse_picons_release(data: Any) -> PiconsRelease:
    """Parse a GitHub Releases payload for picons/picons and locate required assets."""
    if not isinstance(data, dict):
        raise ValueError("Invalid logo release metadata.")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.strip() or len(tag) > 128:
        raise ValueError("Logo release metadata is missing a release tag.")
    tag = tag.strip()
    raw_assets = data.get("assets")
    if not isinstance(raw_assets, list):
        raise ValueError("Logo release metadata contains no downloadable assets.")

    found: dict[tuple[str, str], PiconsAsset] = {}
    for item in raw_assets:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        url = item.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        if not name.endswith(".hardlink.tar.xz"):
            continue
        for kind, theme, prefix in _ASSET_SPECS:
            if name.startswith(prefix) and (kind, theme) not in found:
                safe_url = validate_release_url(url)
                size = item.get("size", 0)
                if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                    size = 0
                if size > MAX_ARCHIVE_BYTES:
                    raise ValueError("Logo archive exceeds maximum allowed size.")
                digest = item.get("digest", "")
                sha256 = ""
                if isinstance(digest, str) and digest.startswith("sha256:"):
                    candidate = digest[len("sha256:"):].strip().lower()
                    if _SHA256_RE.fullmatch(candidate):
                        sha256 = candidate
                found[(kind, theme)] = PiconsAsset(
                    kind=kind,
                    theme=theme,
                    name=name,
                    url=safe_url,
                    size=size,
                    sha256=sha256,
                )
                break

    # Require at least the two SRP packs; include UTF8-SNP fallback packs when present.
    if ("srp", "light_ui") not in found or ("srp", "dark_ui") not in found:
        raise ValueError("The latest logo release does not contain the expected SRP logo packs.")
    ordered = tuple(
        found[(kind, theme)]
        for kind, theme, _prefix in _ASSET_SPECS
        if (kind, theme) in found
    )
    return PiconsRelease(tag=tag, assets=ordered)


def _fetch_bytes(
    url: str,
    *,
    max_bytes: int,
    timeout: float,
    accept: str,
    cancelled: threading.Event | None = None,
    on_chunk: Callable[[int, int], None] | None = None,
    expected_sha256: str = "",
) -> bytes:
    safe_url = validate_release_url(url)
    request = urllib.request.Request(
        safe_url,
        headers={
            "Accept": accept,
            "User-Agent": "SAT-IP-Desktop",
        },
    )
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            raw_len = response.headers.get("Content-Length")
            total = int(raw_len) if raw_len and raw_len.isdigit() else 0
            if total > max_bytes:
                raise ValueError("Downloaded logo file exceeded size limit.")
            hasher = hashlib.sha256() if expected_sha256 else None
            chunks: list[bytes] = []
            received = 0
            while True:
                if cancelled is not None and cancelled.is_set():
                    raise DownloadCancelled("Logo download cancelled.")
                chunk = response.read(DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                received += len(chunk)
                if received > max_bytes:
                    raise ValueError("Downloaded logo file exceeded size limit.")
                chunks.append(chunk)
                if hasher is not None:
                    hasher.update(chunk)
                if on_chunk is not None:
                    on_chunk(received, total)
    except DownloadCancelled:
        raise
    except urllib.error.HTTPError as error:
        raise ValueError(f"Logo server returned HTTP {error.code}.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ValueError("Could not reach the logo download server.") from None

    if hasher is not None and hasher.hexdigest() != expected_sha256:
        raise ValueError("Logo archive checksum verification failed.")
    return b"".join(chunks)


def _extract_archive_into_staging(
    archive_bytes: bytes,
    *,
    kind: str,
    theme: str,
    blobs_dir: Path,
    theme_index: dict[str, dict[str, str]],
    written_blobs: set[str],
    total_extracted_ref: list[int],
    cancelled: threading.Event | None = None,
) -> None:
    """Safely extract PNGs and hardlink aliases from a .tar.xz archive into content-addressed blobs."""
    member_hashes: dict[str, str] = {}
    member_count = 0

    def register_key(stem: str, blob_hash: str) -> None:
        if kind == "srp":
            key = stem.strip().upper()
            if not _SRP_RE.fullmatch(key):
                return
            theme_index["srp"][key] = blob_hash
            wild = srp_wildcard_key(key)
            if wild:
                theme_index["srp_wild"].setdefault(wild, blob_hash)
        elif kind == "utf8snp":
            key = utf8_snp_key(stem)
            if key:
                theme_index["snp"][key] = blob_hash

    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:xz") as archive:
            for member in archive:
                if cancelled is not None and cancelled.is_set():
                    raise DownloadCancelled("Logo download cancelled.")
                member_count += 1
                if member_count > MAX_ARCHIVE_MEMBERS:
                    raise ValueError("Logo archive contains too many entries.")
                if member.issym() or member.isdev() or member.isfifo():
                    raise ValueError("Logo archive contains an unsupported link or device entry.")
                norm_name = _normalize_member_path(member.name)
                if member.isdir():
                    continue
                if not norm_name.lower().endswith(".png"):
                    continue
                stem = Path(norm_name).stem

                if member.islnk():
                    norm_target = _normalize_member_path(member.linkname)
                    target_hash = member_hashes.get(norm_target)
                    if target_hash is not None:
                        member_hashes[norm_name] = target_hash
                        register_key(stem, target_hash)
                    continue

                if not member.isreg():
                    raise ValueError("Logo archive contains an unsupported entry type.")
                if member.size <= 0 or member.size > MAX_MEMBER_BYTES:
                    raise ValueError("Logo image in archive exceeds size limit.")
                total_extracted_ref[0] += member.size
                if total_extracted_ref[0] > MAX_TOTAL_EXTRACTED_BYTES:
                    raise ValueError("Extracted logo pack exceeds maximum allowed size.")

                stream = archive.extractfile(member)
                if stream is None:
                    continue
                payload = stream.read(MAX_MEMBER_BYTES + 1)
                if len(payload) > MAX_MEMBER_BYTES or not payload.startswith(PNG_MAGIC):
                    raise ValueError("Logo archive contains an invalid PNG image.")

                blob_hash = hashlib.sha256(payload).hexdigest()
                blob_key = f"{theme}/{blob_hash}"
                if blob_key not in written_blobs:
                    blob_path = blobs_dir / f"{blob_hash}.png"
                    blob_path.write_bytes(payload)
                    os.chmod(blob_path, 0o600)
                    written_blobs.add(blob_key)
                member_hashes[norm_name] = blob_hash
                register_key(stem, blob_hash)
    except DownloadCancelled:
        raise
    except ValueError:
        raise
    except (tarfile.TarError, EOFError, OSError):
        raise ValueError("Could not unpack the downloaded logo archive.") from None


def _directory_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file() and not item.is_symlink():
            total += item.stat().st_size
    return total


def download_picons(
    directory: Path | None = None,
    *,
    api_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    cancelled: threading.Event | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> LogoStatus:
    """Download, verify and atomically install the latest picons/picons logo packs."""
    target = (Path(directory) if directory is not None else logos_directory()).absolute()
    parent = _ensure_cache_parent(target.parent)
    if target.is_symlink():
        raise ValueError("The station logo cache folder cannot be a symbolic link.")

    def emit(phase: str, step: int, total_steps: int, bytes_done: int, bytes_total: int, label: str) -> None:
        if progress is not None:
            progress({
                "phase": phase,
                "step": step,
                "total_steps": total_steps,
                "bytes_done": bytes_done,
                "bytes_total": bytes_total,
                "label": label,
            })

    emit("metadata", 0, 1, 0, 0, "Checking latest station logo release…")
    url = api_url or os.environ.get("SATIP_DESKTOP_PICONS_URL") or DEFAULT_PICONS_URL
    meta_bytes = _fetch_bytes(
        url,
        max_bytes=MAX_METADATA_BYTES,
        timeout=timeout,
        accept="application/vnd.github+json",
        cancelled=cancelled,
    )
    try:
        meta = json.loads(meta_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("Invalid logo release metadata.") from None
    release = parse_picons_release(meta)

    staging = parent / f".logos-staging-{secrets.token_hex(8)}"
    staging.mkdir(mode=0o700)
    old_dir: Path | None = None
    try:
        blobs_root = staging / "blobs"
        blobs_root.mkdir(mode=0o700)
        for theme in ("light_ui", "dark_ui"):
            (blobs_root / theme).mkdir(mode=0o700)

        index: dict[str, Any] = {
            "version": 1,
            "light_ui": {"srp": {}, "srp_wild": {}, "snp": {}},
            "dark_ui": {"srp": {}, "srp_wild": {}, "snp": {}},
        }
        written_blobs: set[str] = set()
        total_extracted = [0]
        total_steps = len(release.assets)

        for idx, asset in enumerate(release.assets, start=1):
            if cancelled is not None and cancelled.is_set():
                raise DownloadCancelled("Logo download cancelled.")
            pack_label = f"{asset.kind.upper()} ({'dark theme' if asset.theme == 'dark_ui' else 'light theme'})"
            emit("download", idx, total_steps, 0, asset.size, f"Downloading {pack_label} ({idx}/{total_steps})…")

            def report_chunk(done: int, total: int, *, step: int = idx, lbl: str = pack_label,
                             fallback: int = asset.size) -> None:
                emit("download", step, total_steps, done, total or fallback,
                     f"Downloading {lbl} ({step}/{total_steps})…")

            archive_bytes = _fetch_bytes(
                asset.url,
                max_bytes=MAX_ARCHIVE_BYTES,
                timeout=timeout,
                accept="application/octet-stream",
                cancelled=cancelled,
                expected_sha256=asset.sha256,
                on_chunk=report_chunk,
            )
            emit("extract", idx, total_steps, 1, 1, f"Unpacking {pack_label} ({idx}/{total_steps})…")
            _extract_archive_into_staging(
                archive_bytes,
                kind=asset.kind,
                theme=asset.theme,
                blobs_dir=blobs_root / asset.theme,
                theme_index=index[asset.theme],
                written_blobs=written_blobs,
                total_extracted_ref=total_extracted,
                cancelled=cancelled,
            )

        index_path = staging / "index.json"
        index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        os.chmod(index_path, 0o600)

        unique_logos = max(
            len({*index["light_ui"]["srp"].values(), *index["light_ui"]["snp"].values()}),
            len({*index["dark_ui"]["srp"].values(), *index["dark_ui"]["snp"].values()}),
        )
        manifest_path = staging / "manifest.json"
        downloaded_at = int(time.time())
        # Compute total bytes including manifest estimate cleanly after writing manifest.
        manifest_data: dict[str, Any] = {
            "version": 1,
            "source": "picons/picons",
            "tag": release.tag,
            "downloaded_at": downloaded_at,
            "logo_count": unique_logos,
            "total_bytes": 0,
        }
        manifest_path.write_text(json.dumps(manifest_data, indent=2) + "\n", encoding="utf-8")
        os.chmod(manifest_path, 0o600)
        total_bytes = _directory_bytes(staging)
        manifest_data["total_bytes"] = total_bytes
        manifest_path.write_text(json.dumps(manifest_data, indent=2) + "\n", encoding="utf-8")
        os.chmod(manifest_path, 0o600)

        if target.exists():
            old_dir = parent / f".logos-old-{secrets.token_hex(8)}"
            os.replace(target, old_dir)
        os.replace(staging, target)
        staging = Path()  # Successfully moved
        if old_dir is not None:
            shutil.rmtree(old_dir, ignore_errors=True)
        status = LogoStatus(
            tag=release.tag,
            downloaded_at=downloaded_at,
            logo_count=unique_logos,
            total_bytes=total_bytes,
        )
        emit("complete", total_steps, total_steps, 1, 1, "Station logos ready.")
        return status
    except BaseException:
        if staging and str(staging) != "." and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if old_dir is not None and old_dir.exists() and not target.exists():
            try:
                os.replace(old_dir, target)
            except OSError:
                pass
        raise


def remove_picons(directory: Path | None = None) -> bool:
    """Delete the downloaded station logo cache directory safely."""
    target = (Path(directory) if directory is not None else logos_directory()).absolute()
    _check_no_symlinks(target)
    if not target.exists():
        return False
    if not target.is_dir():
        raise ValueError("The station logo cache path is not a directory.")
    if target.stat().st_uid != os.getuid():
        raise ValueError("The station logo cache folder belongs to another user.")
    shutil.rmtree(target)
    return True


class LogoStore:
    """Thread-safe reader and bounded QPixmap cache for downloaded station logos."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = (Path(directory) if directory is not None else logos_directory()).absolute()
        self._status: LogoStatus | None = None
        self._index: dict[str, dict[str, dict[str, str]]] = {}
        self._pixmaps: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self.reload()

    def reload(self) -> None:
        self._status = None
        self._index = {}
        self._pixmaps.clear()
        try:
            _check_no_symlinks(self.directory)
            manifest_path = self.directory / "manifest.json"
            index_path = self.directory / "index.json"
            if not (manifest_path.is_file() and index_path.is_file()):
                return
            if manifest_path.is_symlink() or index_path.is_symlink():
                return
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            index = json.loads(index_path.read_text(encoding="utf-8"))
            if (not isinstance(manifest, dict) or manifest.get("version") != 1
                    or not isinstance(index, dict) or index.get("version") != 1):
                return
            parsed_index: dict[str, dict[str, dict[str, str]]] = {}
            for theme in ("light_ui", "dark_ui"):
                section = index.get(theme)
                if not isinstance(section, dict):
                    continue
                parsed_index[theme] = {
                    bucket: section[bucket]
                    for bucket in ("srp", "srp_wild", "snp")
                    if isinstance(section.get(bucket), dict)
                }
            if not parsed_index:
                return
            self._status = LogoStatus(
                tag=str(manifest.get("tag", "")),
                downloaded_at=int(manifest.get("downloaded_at", 0)),
                logo_count=int(manifest.get("logo_count", 0)),
                total_bytes=int(manifest.get("total_bytes", 0)),
            )
            self._index = parsed_index
        except (OSError, ValueError, TypeError):
            self._status = None
            self._index = {}

    def status(self) -> LogoStatus | None:
        return self._status

    def available(self) -> bool:
        return self._status is not None and bool(self._index)

    def _lookup_hash(self, theme: str, service_ref: str, channel_name: str) -> str:
        section = self._index.get(theme)
        if not section:
            return ""
        if service_ref:
            ref = service_ref.strip().upper()
            blob = section.get("srp", {}).get(ref)
            if isinstance(blob, str) and _SHA256_RE.fullmatch(blob):
                return blob
            wild = srp_wildcard_key(ref)
            if wild:
                blob = section.get("srp_wild", {}).get(wild)
                if isinstance(blob, str) and _SHA256_RE.fullmatch(blob):
                    return blob
        if channel_name:
            snp = section.get("snp", {})
            for key in utf8_snp_candidates(channel_name):
                blob = snp.get(key)
                if isinstance(blob, str) and _SHA256_RE.fullmatch(blob):
                    return blob
        return ""

    def resolve_path(
        self,
        service_ref: str = "",
        channel_name: str = "",
        *,
        dark_ui: bool = False,
    ) -> Path | None:
        if not self.available():
            return None
        preferred = "dark_ui" if dark_ui else "light_ui"
        fallback = "light_ui" if dark_ui else "dark_ui"
        for theme in (preferred, fallback):
            blob_hash = self._lookup_hash(theme, service_ref, channel_name)
            if blob_hash:
                candidate = self.directory / "blobs" / theme / f"{blob_hash}.png"
                if candidate.is_file() and not candidate.is_symlink():
                    return candidate
        return None

    def pixmap(
        self,
        service_ref: str = "",
        channel_name: str = "",
        *,
        dark_ui: bool = False,
    ) -> Any:
        """Return a cached QPixmap for the channel and UI theme, or None."""
        if not self.available():
            return None
        preferred = "dark_ui" if dark_ui else "light_ui"
        fallback = "light_ui" if dark_ui else "dark_ui"
        chosen_theme = ""
        blob_hash = ""
        for theme in (preferred, fallback):
            blob_hash = self._lookup_hash(theme, service_ref, channel_name)
            if blob_hash:
                chosen_theme = theme
                break
        if not blob_hash:
            return None
        cache_key = (chosen_theme, blob_hash)
        if cache_key in self._pixmaps:
            self._pixmaps.move_to_end(cache_key)
            return self._pixmaps[cache_key]
        path = self.directory / "blobs" / chosen_theme / f"{blob_hash}.png"
        if not path.is_file() or path.is_symlink():
            return None
        from PySide6.QtGui import QPixmap
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            return None
        self._pixmaps[cache_key] = pixmap
        while len(self._pixmaps) > MAX_PIXMAP_CACHE:
            self._pixmaps.popitem(last=False)
        return pixmap
