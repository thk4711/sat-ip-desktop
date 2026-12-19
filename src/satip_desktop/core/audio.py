"""Conservative normal-programme audio selection policy."""
from collections.abc import Collection
from typing import Any

GERMAN = ("deu", "ger", "de")
CODECS = ("mp2", "ac3", "eac3", "aac")


def normal_audio(
    track: dict[str, Any],
    languages: Collection[str] | None = None,
    *,
    include_accessibility: bool = False,
) -> bool:
    pid = track.get("src-id", track.get("demux-id"))
    vi = track.get("visual-impaired", False)
    hi = track.get("hearing-impaired", False)
    accessibility_ok = (isinstance(vi, bool) and isinstance(hi, bool)) if include_accessibility else (vi is False and hi is False)
    return (track.get("type") == "audio" and (languages is None or track.get("lang") in languages)
            and track.get("codec") in CODECS
            and accessibility_ok
            and track.get("external") is False
            and type(pid) is int and 1 <= pid <= 8191)


def choose_track(
    tracks: list[dict[str, Any]] | None,
    saved_pid: int | None,
    multichannel: bool,
    languages: Collection[str] | None = GERMAN,
    *,
    deterministic: bool = False,
    include_accessibility: bool = False,
) -> dict[str, Any] | None:
    audio = [track for track in tracks or []
             if normal_audio(track, languages, include_accessibility=include_accessibility)]
    def rank(track):
        saved = saved_pid is not None and track.get("src-id", track.get("demux-id")) == saved_pid
        normal = track.get("visual-impaired") is False and track.get("hearing-impaired") is False
        count = track.get("demux-channel-count", track.get("audio-channels", 0))
        surround = type(count) is int and count > 2
        if multichannel:
            # Keep Dolby selected even during stereo programmes so a later
            # 5.1 transition is decoded and detected without another zap.
            return saved, normal, surround, track.get("codec") in ("ac3", "eac3")
        return saved, normal, track.get("codec") == "mp2", not surround
    if not audio:
        return None
    best = max(rank(track) for track in audio)
    matches = [track for track in audio if rank(track) == best]
    if deterministic:
        return min(matches, key=lambda track: int(track.get("src-id", track.get("demux-id", 0))))
    return matches[0] if len(matches) == 1 else None
