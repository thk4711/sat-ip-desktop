"""Eligibility policy for free-to-air Tvheadend services."""
from collections.abc import Collection
from typing import Any

from .audio import GERMAN


class BackendError(Exception):
    pass


def candidate(
    service: dict[str, Any],
    streams: list[dict[str, Any]],
    languages: Collection[str] | None = GERMAN,
) -> dict[str, Any] | None:
    # Fail closed for unknown/encrypted status; CA components independently exclude.
    if service.get("encrypted") is not False or not service.get("enabled") or service.get("caid"):
        return None
    if any(s.get("type") == "CA" or s.get("caids") for s in streams):
        return None
    videos = [s for s in streams if s.get("type") in ("H264", "MPEG2VIDEO", "HEVC", "MPEG4VIDEO")]
    if len(videos) != 1 or videos[0]["type"] not in ("H264", "MPEG2VIDEO"):
        return None
    video = videos[0]
    if video.get("width", 0) > 1920 or video.get("height", 0) > 1080:
        return None
    # Prefer normal programme audio (0); some broadcasters tag their sole
    # programme track as clean effects (1). Reject accessibility/unknown types.
    audio = sorted([s for s in streams if s.get("type") in ("MPEG2AUDIO", "AC3", "EAC3", "AAC")
                    and (languages is None or s.get("language") in languages)
                    and s.get("audio_type") in (0, 1)],
                   key=lambda s: (s["audio_type"], s.get("type") != "MPEG2AUDIO"))
    if not audio:
        return None
    result = {"service_uuid": service["uuid"], "mux_uuid": service["multiplex_uuid"],
            "name": service.get("svcname") or "Unnamed channel",
            "video": "mpeg2" if video["type"] == "MPEG2VIDEO" else "h264",
            "audio_pid": audio[0]["pid"], "encrypted": False}
    if languages is None:
        # Desktop callers retain every eligible track for post-scan filtering.
        # Appliance callers keep their German-only policy and catalogue schema.
        result["audio_tracks"] = [{"pid": s["pid"], "language": s.get("language"),
                                   "codec": s["type"], "audio_type": s["audio_type"]}
                                  for s in audio]
    return result
