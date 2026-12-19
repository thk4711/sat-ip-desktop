"""Portable, conservative media policy reused by the Qt player adapter."""
from PySide6.QtCore import QCoreApplication

from satip_desktop.core.audio import choose_track, normal_audio
from .languages import language_name, normalize_language


def _normalize_tracks(tracks):
    return [{**track, "lang": normalize_language(track.get("lang"))} for track in tracks or []]


def media_tracks(
    tracks,
    languages=None,
    *,
    multichannel=False,
    include_accessibility=False,
    saved_pid=None,
):
    videos = [track for track in tracks if track.get("type") == "video"]
    if len(videos) != 1 or videos[0].get("codec") not in ("h264", "mpeg2video"):
        raise ValueError("Only free-to-air H.264 or MPEG-2 television is supported")
    video = videos[0]
    if (video.get("demux-w", 0) > 1920 or video.get("demux-h", 0) > 1080):
        raise ValueError("Video formats above HD are not supported")
    normalized = _normalize_tracks(tracks)
    audio = None
    if saved_pid is not None:
        # Preserve an explicit runtime track choice (including accessibility or
        # secondary language) across time-shift reader transitions.
        for track in normalized:
            if (normal_audio(track, languages=None, include_accessibility=True)
                    and track.get("src-id", track.get("demux-id")) == saved_pid):
                audio = track
                break
    if audio is None:
        for language in languages or []:
            audio = choose_track(
                normalized, None, multichannel, languages=(language,),
                deterministic=True, include_accessibility=include_accessibility,
            )
            if audio is not None:
                break
    # Favourites outside the current filter still need playable audio.
    if audio is None:
        audio = choose_track(
            normalized, None, multichannel, languages=None,
            deterministic=True, include_accessibility=include_accessibility,
        )
    if audio is None:
        raise ValueError("No supported normal audio track is available")
    return video["id"], audio["id"]


def list_media_tracks(tracks):
    """Return display-ready (audio_tracks, subtitle_tracks) extracted from mpv track-list."""
    normalized = _normalize_tracks(tracks)
    audio = []
    subtitles = []
    for track in normalized:
        if normal_audio(track, languages=None, include_accessibility=True) and type(track.get("id")) is int:
            count = track.get("demux-channel-count", track.get("audio-channels", 0))
            audio.append({
                "id": track["id"],
                "pid": track.get("src-id", track.get("demux-id")),
                "lang": track["lang"],
                "codec": str(track.get("codec") or ""),
                "channels": count if type(count) is int else 0,
                "visual_impaired": bool(track.get("visual-impaired")),
                "hearing_impaired": bool(track.get("hearing-impaired")),
                "title": str(track.get("title") or "").strip(),
                "selected": bool(track.get("selected")),
            })
        elif (track.get("type") == "sub" and track.get("external") is False
              and type(track.get("id")) is int):
            subtitles.append({
                "id": track["id"],
                "pid": track.get("src-id", track.get("demux-id")),
                "lang": track["lang"],
                "codec": str(track.get("codec") or ""),
                "hearing_impaired": bool(track.get("hearing-impaired")),
                "title": str(track.get("title") or "").strip(),
                "selected": bool(track.get("selected")),
            })
    return audio, subtitles


def format_audio_track(track):
    parts = [language_name(track.get("lang", "und"))]
    if track.get("visual_impaired"):
        parts.append(QCoreApplication.translate("playback", "Audio Description"))
    elif track.get("hearing_impaired"):
        parts.append(QCoreApplication.translate("playback", "Hearing Impaired"))
    channels = track.get("channels", 0)
    codec = str(track.get("codec") or "").upper()
    codec_label = {"AC3": "Dolby", "EAC3": "Dolby+", "MP2": "MP2", "AAC": "AAC"}.get(codec, codec)
    if channels > 2:
        layout = "5.1" if channels == 6 else QCoreApplication.translate("playback", "{count}ch").format(count=channels)
        parts.append(f"{codec_label} {layout}".strip())
    elif channels == 2:
        stereo = QCoreApplication.translate("playback", "Stereo")
        parts.append(f"{stereo} ({codec})" if codec else stereo)
    elif channels == 1:
        mono = QCoreApplication.translate("playback", "Mono")
        parts.append(f"{mono} ({codec})" if codec else mono)
    elif codec:
        parts.append(codec)
    return " · ".join(parts)


def format_subtitle_track(track):
    parts = [language_name(track.get("lang", "und"))]
    if track.get("hearing_impaired"):
        parts.append(QCoreApplication.translate("playback", "Hearing Impaired"))
    codec = str(track.get("codec") or "").lower()
    if "teletext" in codec:
        parts.append(QCoreApplication.translate("playback", "Teletext"))
    elif "dvb" in codec:
        parts.append("DVB")
    elif codec:
        parts.append(codec.upper())
    return " · ".join(parts)
