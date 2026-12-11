"""Portable, conservative media policy reused by the Qt player adapter."""
from satip_desktop.core.audio import choose_track
from .languages import normalize_language


def media_tracks(tracks, languages=None):
    videos = [track for track in tracks if track.get("type") == "video"]
    if len(videos) != 1 or videos[0].get("codec") not in ("h264", "mpeg2video"):
        raise ValueError("Only free-to-air H.264 or MPEG-2 television is supported")
    video = videos[0]
    if (video.get("demux-w", 0) > 1920 or video.get("demux-h", 0) > 1080):
        raise ValueError("Video formats above HD are not supported")
    normalized = [{**track, "lang": normalize_language(track.get("lang"))} for track in tracks]
    audio = None
    for language in languages or []:
        audio = choose_track(normalized, None, False, languages=(language,), deterministic=True)
        if audio is not None:
            break
    # Favourites outside the current filter still need playable audio.
    if audio is None:
        audio = choose_track(normalized, None, False, languages=None, deterministic=True)
    if audio is None:
        raise ValueError("No supported normal audio track is available")
    return video["id"], audio["id"]
