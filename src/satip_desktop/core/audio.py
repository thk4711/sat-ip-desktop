"""Conservative normal-programme audio selection policy."""

GERMAN = ("deu", "ger", "de")
CODECS = ("mp2", "ac3", "eac3", "aac")


def normal_audio(track, languages=None):
    pid = track.get("src-id", track.get("demux-id"))
    return (track.get("type") == "audio" and (languages is None or track.get("lang") in languages)
            and track.get("codec") in CODECS
            and track.get("visual-impaired") is False
            and track.get("hearing-impaired") is False
            and track.get("external") is False
            and type(pid) is int and 1 <= pid <= 8191)


def choose_track(tracks, saved_pid, multichannel, languages=GERMAN, *, deterministic=False):
    audio = [track for track in tracks or [] if normal_audio(track, languages)]
    def rank(track):
        saved = track.get("src-id", track.get("demux-id")) == saved_pid
        count = track.get("demux-channel-count", track.get("audio-channels", 0))
        surround = type(count) is int and count > 2
        if multichannel:
            # Keep Dolby selected even during stereo programmes so a later
            # 5.1 transition is decoded and detected without another zap.
            return surround, track.get("codec") in ("ac3", "eac3"), saved
        return saved, track.get("codec") == "mp2", not surround
    if not audio:
        return None
    best = max(rank(track) for track in audio)
    matches = [track for track in audio if rank(track) == best]
    if deterministic:
        return min(matches, key=lambda track: track.get("src-id", track.get("demux-id")))
    return matches[0] if len(matches) == 1 else None
