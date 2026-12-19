"""Qt/libmpv boundary: callbacks emit signals; GUI work stays on Qt's thread."""
import threading
import locale
import math

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from .playback import list_media_tracks, media_tracks
from .stream import TVStream


def mpv_options(*, hardware_decoding=False, hwdec_interop="auto", prefer_surround=False):
    """Build libmpv constructor options for software or safe hardware decoding."""
    return {
        "config": False,
        "vo": "libmpv",
        "hwdec": "auto-safe" if hardware_decoding else "no",
        "idle": True,
        "pause": True,
        "vid": "auto",
        "aid": "no",
        "sid": "no",
        "audio_channels": "auto-safe" if prefer_surround else "stereo",
        "audio_spdif": "",
        "volume_max": 100,
        "deinterlace": True,
        "input_default_bindings": False,
        "input_vo_keyboard": False,
        "osc": False,
        "load_scripts": False,
        "ytdl": False,
        "terminal": False,
        "msg_level": "all=no",
        "demuxer_lavf_format": "mpegts",
        "dither_depth": "no",
        "fbo_format": "rgba8",
        "gpu_dumb_mode": not hardware_decoding,
        "gpu_hwdec_interop": hwdec_interop if hardware_decoding else "no",
        "cache": True,
        "cache_secs": 3,
        "demuxer_max_bytes": 16 * 1024 * 1024,
    }


class Player(QObject):
    RECOVERY_DELAYS = (1000, 2000, 4000)

    ready = Signal()
    error = Signal(str)
    notice = Signal(str)
    reconnecting = Signal(int, int)
    state_changed = Signal(str)
    tracks_changed = Signal(object, object)
    closed = Signal()
    _event = Signal(str, int)
    _native_event = Signal(str, int, int)
    _tracks = Signal(int, object)
    _startup_cache = Signal(int, int, object, bool)
    _result = Signal(int, str)
    _stream_ready = Signal(int, object)
    _timeshift_changed = Signal(int, object)
    _timeshift_notice = Signal(int, str)
    timeshift_changed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.core = None
        self.binding = None
        self.generation = 0
        self.connection = None
        self.password = ""
        self.session = None
        self.state = "idle"
        self.closing = False
        self.failure = None
        self.finite_stream = False
        self.had_playback = False
        self.recovery_attempt = 0
        self._recovery_target = None
        self._recovery_message = None
        self._pending_recovery = False
        self.timeshift_enabled = True
        self.timeshift_gib = 4
        self.audio_languages = ["deu"]
        self.playback_audio_languages = list(self.audio_languages)
        self.prefer_surround = False
        self.include_accessibility_audio = False
        self.hardware_decoding = False
        self.active_hardware_decoding = False
        self.playback_prefer_surround = False
        self.playback_include_accessibility = False
        self.available_audio_tracks = []
        self.available_subtitle_tracks = []
        self.selected_audio_id = None
        self.selected_audio_pid = None
        self.selected_subtitle_id = None
        self.selected_subtitle_pid = None
        self.timeshift_engine = None
        self.retiring_timeshift = None
        self.timeshift_status = {"enabled": False, "available": False, "paused": False}
        self.volume_value = 60
        self.muted = False
        self.startup_pending = False
        self.startup_epoch = 0
        self.track_thread = None
        self.track_key = None
        self.tracks_pending = False
        self.cache_thread = None
        self.retire_thread = None
        self._event.connect(self._handle_event, Qt.ConnectionType.QueuedConnection)
        self._native_event.connect(self._handle_native_event, Qt.ConnectionType.QueuedConnection)
        self._tracks.connect(self._handle_tracks, Qt.ConnectionType.QueuedConnection)
        self._startup_cache.connect(self._handle_startup_cache, Qt.ConnectionType.QueuedConnection)
        self._result.connect(self._handle_result, Qt.ConnectionType.QueuedConnection)
        self._stream_ready.connect(self._handle_stream_ready, Qt.ConnectionType.QueuedConnection)
        self._timeshift_changed.connect(self._handle_timeshift, Qt.ConnectionType.QueuedConnection)
        self._timeshift_notice.connect(self._handle_timeshift_notice, Qt.ConnectionType.QueuedConnection)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.setInterval(15000)
        self.timeout.timeout.connect(lambda: self.fail("Channel load timed out"))
        self.track_timer = QTimer(self)
        self.track_timer.setSingleShot(True)
        self.track_timer.setInterval(50)
        self.track_timer.timeout.connect(self._read_tracks)
        self.cache_timer = QTimer(self)
        self.cache_timer.setSingleShot(True)
        self.cache_timer.setInterval(50)
        self.cache_timer.timeout.connect(self._check_startup_cache)
        self.stop_deadline = QTimer(self)
        self.stop_deadline.setSingleShot(True)
        self.stop_deadline.setInterval(8000)
        self.stop_deadline.timeout.connect(self.stop_failed)
        self.recovery_timer = QTimer(self)
        self.recovery_timer.setSingleShot(True)
        self.recovery_timer.timeout.connect(self._retry_playback)

    def reset_core(self):
        core, self.core = self.core, None
        self.active_hardware_decoding = False
        if core is not None:
            try:
                core.terminate()
            except Exception:
                pass

    def initialize(self, *, force_software=False, hwdec_interop="auto"):
        from .resources import import_mpv
        mpv = import_mpv()  # Lazy; package lookup never needs a host mpv/linker.
        # QApplication may reset LC_NUMERIC after python-mpv has been imported.
        # libmpv can abort the process unless its numeric locale is C.
        locale.setlocale(locale.LC_NUMERIC, "C")
        self.binding = mpv
        use_hw = bool(self.hardware_decoding) and not force_software
        self.active_hardware_decoding = use_hw
        self.core = mpv.MPV(**mpv_options(
            hardware_decoding=use_hw,
            hwdec_interop=hwdec_interop,
            prefer_surround=self.prefer_surround,
        ))

        native_generation = self.generation
        @self.core.event_callback("start-file", "file-loaded", "end-file")
        def event(event):
            nonlocal native_generation
            if event.event_id.value == mpv.MpvEventID.START_FILE:
                native_generation = self.generation
            elif event.event_id.value == mpv.MpvEventID.FILE_LOADED:
                if self.timeshift_engine and self.timeshift_engine.handover.is_set():
                    return
                self._native_event.emit("loaded", 0, native_generation)
            else:
                if self.timeshift_engine and self.timeshift_engine.handover.is_set():
                    return
                self._native_event.emit("ended", event.data.reason, native_generation)

        def open_stream(uri):
            session = self.session
            if self.closing or session is None or uri != f"satiptv://{session[0]}":
                raise ValueError("Stream is no longer selected")
            generation, connection, password = session
            try:
                return TVStream(connection, password,
                                lambda _message: self._result.emit(generation, "stream-error"),
                                finite=self.finite_stream)
            except ValueError:
                self._result.emit(generation, "stream-error")
                raise

        self.core.register_stream_protocol("satiptv", open_stream)

    def set_state(self, state):
        if state == "playing":
            self.had_playback = True
            self.recovery_attempt = 0
            self._recovery_target = None
            self._recovery_message = None
            self._pending_recovery = False
            self.recovery_timer.stop()
        self.state = state
        self.state_changed.emit(state)

    def recovering(self):
        return (self.state == "reconnecting" or self._pending_recovery
                or (self.state == "loading" and self.recovery_attempt > 0))

    def _clear_recovery(self):
        self.recovery_timer.stop()
        self.had_playback = False
        self.recovery_attempt = 0
        self._recovery_target = None
        self._recovery_message = None
        self._pending_recovery = False

    def _can_recover(self):
        return (not self.closing and not self.finite_stream
                and self.core is not None and self.had_playback
                and self.connection is not None
                and self.recovery_attempt < len(self.RECOVERY_DELAYS))

    def _schedule_recovery(self, target, message):
        self._pending_recovery = False
        self._recovery_target = target
        self._recovery_message = message
        self.recovery_attempt += 1
        delay = self.RECOVERY_DELAYS[self.recovery_attempt - 1]
        self.set_state("reconnecting")
        self.reconnecting.emit(self.recovery_attempt, len(self.RECOVERY_DELAYS))
        self.recovery_timer.start(delay)

    def _retry_playback(self):
        if self.closing or self.state != "reconnecting" or self._recovery_target is None:
            return
        connection, password = self._recovery_target
        self._recovery_target = None
        self._start_playback(connection, password)

    def cancel_recovery(self, *, to_error=False):
        if not self.recovering():
            self._clear_recovery()
            return
        message = self._recovery_message or "Playback stopped. Check the tuner and network connection, then try again."
        if self.state == "reconnecting":
            self._clear_recovery()
            self.generation += 1
            if to_error:
                self.failure = message
                self.set_state("error")
                self.error.emit(message)
            else:
                self.failure = None
                self.set_state("idle")
        elif self.state == "stopping":
            self._clear_recovery()
            if to_error:
                self.failure = message
                self.error.emit(message)
            else:
                self.failure = None
        elif self.state == "loading":
            if to_error:
                self.fail(message, recoverable=False)
            else:
                self.stop()

    def commands(self, commands, success=None):
        if self.core is None or self.closing:
            return
        generation = self.generation
        pending = iter(commands)

        def advance(future=None):
            if self.closing or generation != self.generation:
                return
            try:
                if future is not None:
                    future.result()
                command = next(pending, None)
                if command is None:
                    if success:
                        self._result.emit(generation, success)
                    return
                # JSON IPC's set_property is not a libmpv command.
                if command[0] == "set_property":
                    command = ("set", *command[1:])
                self.core.command_async(*command).add_done_callback(advance)
            except Exception:
                self._result.emit(generation, "command-error")
        advance()

    def play(self, connection, password):
        if self.core is None or self.state not in ("idle", "error", "reconnecting") or self.closing:
            return
        connection.validate()
        self._clear_recovery()
        self._start_playback(connection, password)

    def _clear_tracks(self):
        changed = bool(self.available_audio_tracks or self.available_subtitle_tracks
                       or self.selected_audio_id is not None or self.selected_subtitle_id is not None)
        self.available_audio_tracks = []
        self.available_subtitle_tracks = []
        self.selected_audio_id = None
        self.selected_audio_pid = None
        self.selected_subtitle_id = None
        self.selected_subtitle_pid = None
        if changed:
            self.tracks_changed.emit([], [])

    def _timeshift_track_policy(self):
        return {
            "languages": tuple(self.playback_audio_languages),
            "multichannel": bool(self.playback_prefer_surround),
            "include_accessibility": bool(self.playback_include_accessibility),
            "saved_pid": self.selected_audio_pid,
            "subtitle_id": self.selected_subtitle_id,
            "subtitle_pid": self.selected_subtitle_pid,
        }

    def set_audio_policy(self, prefer_surround, include_accessibility):
        self.prefer_surround = bool(prefer_surround)
        self.include_accessibility_audio = bool(include_accessibility)
        if self.core is not None and not self.closing:
            self.commands([("set_property", "audio-channels",
                            "auto-safe" if self.prefer_surround else "stereo")])

    def _start_playback(self, connection, password):
        if self.core is None or self.state not in ("idle", "error", "reconnecting") or self.closing:
            return
        connection.validate()
        self.playback_audio_languages = list(self.audio_languages)
        self.playback_prefer_surround = bool(self.prefer_surround)
        self.playback_include_accessibility = bool(self.include_accessibility_audio)
        self._clear_tracks()
        self.generation += 1
        self.failure = None
        self.connection, self.password = connection, password
        self.session = (self.generation, connection, password)
        self.set_state("loading")
        self.timeout.start()
        if self.timeshift_enabled and not self.finite_stream and self.binding is not None:
            self.timeshift_status = {"enabled": False, "available": False, "paused": False,
                                     "preparing": True}
            self.timeshift_changed.emit(self.timeshift_status)
            from .timeshift import DesktopTimeshift
            generation = self.generation
            self.timeshift_engine = DesktopTimeshift(
                self.core, connection, password, self.timeshift_gib * 1024**3,
                lambda path: self._stream_ready.emit(generation, path),
                lambda status: self._timeshift_changed.emit(generation, status),
                lambda message: self._timeshift_notice.emit(generation, message),
                lambda _message: self._result.emit(generation, "command-error"),
                audio_languages=self.playback_audio_languages,
                track_policy=self._timeshift_track_policy)
        else:
            self.timeshift_status = {"enabled": False, "available": False, "paused": False,
                                     "problem": "Time shifting disabled." if not self.timeshift_enabled else
                                                "Time shifting is unavailable for this playback mode."}
            self.timeshift_changed.emit(self.timeshift_status)
            self._load_stream(None)

    def _handle_stream_ready(self, generation, path):
        if generation != self.generation or self.closing or self.state not in ("loading", "playing"):
            return
        self.set_state("loading")
        self.timeout.start()
        self._load_stream(path)

    def _load_stream(self, path):
        self._cancel_startup_cache()
        self.commands([("set_property", "volume", self.volume_value),
                       ("set_property", "mute", self.muted),
                       ("set_property", "audio-channels",
                        "auto-safe" if self.playback_prefer_surround else "stereo"),
                       ("set_property", "pause", True),
                       ("set_property", "vid", "auto"),
                       ("set_property", "aid", "no"),
                       ("set_property", "sid", "no"),
                       ("loadfile", path or f"satiptv://{self.generation}", "replace")])

    def _handle_native_event(self, event, reason, generation):
        if generation == self.generation:
            self._handle_event(event, reason)

    def _handle_event(self, event, reason):
        if self.closing or self.state == "broken":
            return
        if event == "loaded" and self.state == "loading":
            self.tracks_pending = True
            self._read_tracks()
        elif event == "ended":
            if self.state == "stopping" and self.retiring_timeshift is not None:
                return  # Capture cleanup, not an old reader event, completes Stop.
            if self.state in ("idle", "error", "reconnecting"):
                return
            if self.timeshift_engine and self.state in ("loading", "playing"):
                if reason not in (2, 3):
                    self.timeshift_engine.request("recover")
                return
            self.timeout.stop()
            target = (self.connection, self.password)
            self.password = ""
            self._cancel_startup_cache()
            self.session = None
            if self.state == "stopping" or reason in (2, 3) or (self.finite_stream and reason == 0):
                self.stopped()
            else:
                message = "Playback stopped. Check the tuner and network connection, then try again."
                if self._can_recover():
                    self.generation += 1  # Discard trailing errors from the ended stream.
                    self._schedule_recovery(target, message)
                else:
                    self._clear_recovery()
                    self.set_state("error")
                    self.error.emit(message)

    def _read_tracks(self):
        if not self.tracks_pending or self.state != "loading" or self.closing or self.startup_pending:
            return
        key = (self.generation, self.startup_epoch)
        if self.track_thread is not None and self.track_thread.is_alive():
            if self.track_key == key:
                self.tracks_pending = False
                return
            # Cancellation cannot interrupt a native read. Wait for the previous
            # read to exit rather than overwriting self.track_thread.
            self.track_timer.start()
            return
        self.tracks_pending = False
        self.track_key = key
        generation, core = self.generation, self.core
        def tracks():
            try:
                self._tracks.emit(generation, core.track_list)
            except Exception:
                self._result.emit(generation, "command-error")
        self.track_thread = threading.Thread(target=tracks, name="mpv-tracks")
        self.track_thread.start()

    def _handle_tracks(self, generation, tracks):
        if generation != self.generation or self.state != "loading" or self.closing or self.startup_pending:
            return
        self.tracks_pending = False
        self.track_timer.stop()
        try:
            video, audio = media_tracks(
                tracks,
                self.playback_audio_languages,
                multichannel=self.playback_prefer_surround,
                include_accessibility=self.playback_include_accessibility,
                saved_pid=self.selected_audio_pid,
            )
        except (ValueError, TypeError, KeyError):
            self.fail("Channel needs H.264/MPEG-2 video and supported normal audio", recoverable=False)
            return
        audio_list, sub_list = list_media_tracks(tracks)
        self.selected_audio_id = audio
        self.selected_audio_pid = next((t["pid"] for t in audio_list if t["id"] == audio), None)
        for item in audio_list:
            item["selected"] = item["id"] == audio
        for item in sub_list:
            item["selected"] = item["id"] == self.selected_subtitle_id
        self.available_audio_tracks = audio_list
        self.available_subtitle_tracks = sub_list
        self.tracks_changed.emit([dict(t) for t in audio_list], [dict(t) for t in sub_list])
        sub = self.selected_subtitle_id if self.selected_subtitle_id is not None else "no"
        commands = [("set_property", "vid", video), ("set_property", "aid", audio),
                    ("set_property", "sid", sub)]
        if self.finite_stream:
            # Short demo files may reach EOF before accumulating a second.
            self.commands([*commands, ("set_property", "pause", False)], success="playing")
        else:
            # Selecting audio rebuilds its packet queue. Track discovery (or
            # cache-secs) is not readiness: build the one-second startup cushion
            # AFTER selection rather than stalling shortly after first output.
            self.startup_pending = True
            self.commands(commands, success="tracks-selected")

    def select_audio(self, track_id):
        if self.core is None or self.closing or self.state != "playing":
            return False
        chosen = next((t for t in self.available_audio_tracks if t["id"] == track_id), None)
        if chosen is None:
            return False
        self.selected_audio_id = chosen["id"]
        self.selected_audio_pid = chosen["pid"]
        for item in self.available_audio_tracks:
            item["selected"] = item["id"] == chosen["id"]
        self.commands([("set_property", "aid", chosen["id"])])
        self.tracks_changed.emit([dict(t) for t in self.available_audio_tracks],
                                 [dict(t) for t in self.available_subtitle_tracks])
        return True

    def select_subtitle(self, track_id):
        if self.core is None or self.closing or self.state != "playing":
            return False
        if track_id is None:
            self.selected_subtitle_id = None
            self.selected_subtitle_pid = None
            value = "no"
        else:
            chosen = next((t for t in self.available_subtitle_tracks if t["id"] == track_id), None)
            if chosen is None:
                return False
            self.selected_subtitle_id = chosen["id"]
            self.selected_subtitle_pid = chosen["pid"]
            value = chosen["id"]
        for item in self.available_subtitle_tracks:
            item["selected"] = item["id"] == self.selected_subtitle_id
        self.commands([("set_property", "sid", value)])
        self.tracks_changed.emit([dict(t) for t in self.available_audio_tracks],
                                 [dict(t) for t in self.available_subtitle_tracks])
        return True

    def _cancel_startup_cache(self):
        self.startup_pending = False
        self.tracks_pending = False
        self.startup_epoch += 1
        self.track_timer.stop()
        self.cache_timer.stop()

    def _check_startup_cache(self):
        if not self.startup_pending or self.state != "loading" or self.closing:
            return
        if self.cache_thread is not None and self.cache_thread.is_alive():
            # Cancellation cannot interrupt a native read. Never accumulate
            # blocked workers when switching channels; the tune deadline wins.
            self.cache_timer.start()
            return
        generation, epoch, core = self.generation, self.startup_epoch, self.core
        def read():
            try:
                duration = core.demuxer_cache_duration
            except Exception:
                self._startup_cache.emit(generation, epoch, None, True)
            else:
                self._startup_cache.emit(generation, epoch, duration, False)
        self.cache_thread = threading.Thread(target=read, name="mpv-startup-cache")
        self.cache_thread.start()

    def _handle_startup_cache(self, generation, epoch, duration, failed):
        if (generation != self.generation or epoch != self.startup_epoch
                or not self.startup_pending or self.state != "loading" or self.closing):
            return
        if failed:
            self.fail("Player startup buffer could not be read; try again")
        elif type(duration) in (int, float) and math.isfinite(duration) and duration >= 1:
            self._cancel_startup_cache()
            self.commands([("set_property", "pause", False)], success="playing")
        else:
            self.cache_timer.start()

    def _handle_result(self, generation, result):
        if generation != self.generation or self.closing or self.state == "broken":
            return
        if result == "tracks-selected" and self.state == "loading":
            self._check_startup_cache()
        elif result == "playing" and self.state == "loading":
            self.timeout.stop()
            self._cancel_startup_cache()
            self.set_state("playing")
            if self.timeshift_engine:
                self.timeshift_engine.started()
        elif result == "buffer-stopped" and self.state == "stopping":
            self.retiring_timeshift = None
            self.commands([("stop",)], success="stopped")
        elif result == "stopped" and self.state == "stopping":
            self.stopped()
        elif result in ("command-error", "stream-error") and self.state not in ("idle", "stopping", "error", "reconnecting"):
            self.fail("Player or stream failed; check backend access and tuner availability")
        elif result == "command-error" and self.state == "stopping":
            self.stop_failed()

    def fail(self, message, *, recoverable=True):
        if recoverable and self._can_recover():
            target = (self.connection, self.password)
            self._pending_recovery = True
            self._recovery_target = target
            self._recovery_message = message
            self._stop_stream(preserve_recovery=True)
            if self.state != "stopping" and not self.closing:
                self._schedule_recovery(target, message)
            return
        self._clear_recovery()
        self.stop()
        self.failure = message
        self.error.emit(message)

    def stopped(self):
        self.stop_deadline.stop()
        if self._pending_recovery and not self.closing and self._recovery_target is not None:
            self._schedule_recovery(self._recovery_target, self._recovery_message)
            return
        self.set_state("error" if self.failure else "idle")
        if self.failure:
            self.error.emit(self.failure)

    def stop_failed(self):
        self.stop_deadline.stop()
        self._clear_recovery()
        self.set_state("broken")
        self.error.emit("Player could not stop safely; restart the desktop application")

    def stop(self):
        self._clear_recovery()
        if self.state == "reconnecting":
            self.failure = None
            self.generation += 1
            self.set_state("idle")
            return
        self._stop_stream()

    def _stop_stream(self, *, preserve_recovery=False):
        self._cancel_startup_cache()
        if self.state == "stopping":
            return
        self.failure = None
        self.timeout.stop()
        self._clear_tracks()
        self.timeshift_status = {"enabled": False, "available": False, "paused": False}
        self.timeshift_changed.emit(self.timeshift_status)
        self.password = ""
        self.session = None
        self.generation += 1  # Discard replies from the cancelled load.
        if not preserve_recovery:
            self._clear_recovery()
        if self.core is not None and not self.closing:
            self.set_state("stopping")
            engine, self.timeshift_engine = self.timeshift_engine, None
            self.stop_deadline.setInterval(20000 if engine else 8000)
            self.stop_deadline.start()
            if engine:
                engine.stop()
                self.retiring_timeshift = engine
                generation = self.generation
                def retire():
                    engine.join()
                    self._result.emit(generation, "buffer-stopped")
                self.retire_thread = threading.Thread(target=retire, name="timeshift-stop")
                self.retire_thread.start()
            elif self.retiring_timeshift is None:
                self.commands([("stop",)], success="stopped")

    def volume(self, value, mute):
        self.volume_value, self.muted = value, mute
        self.commands([("set_property", "volume", value),
                       ("set_property", "mute", mute)])

    def read_stream_info(self):
        """Read current playback telemetry from libmpv (call from a worker thread)."""
        core = self.core
        if core is None or self.closing:
            return {}
        def prop(name):
            try:
                return getattr(core, name)
            except Exception:
                return None
        vparams = prop("video_params") or {}
        aparams = prop("audio_params") or {}
        width = vparams.get("w") if isinstance(vparams, dict) else None
        height = vparams.get("h") if isinstance(vparams, dict) else None
        fps = prop("estimated_vf_fps") or prop("container_fps")
        return {
            "video_codec": prop("video_codec_name") or prop("video_codec"),
            "width": width if isinstance(width, int) and width > 0 else None,
            "height": height if isinstance(height, int) and height > 0 else None,
            "fps": float(fps) if isinstance(fps, (int, float)) and math.isfinite(fps) and fps > 0 else None,
            "video_bitrate": prop("video_bitrate"),
            "hwdec": prop("hwdec_current"),
            "audio_codec": prop("audio_codec_name"),
            "audio_channels": aparams.get("channel-count") if isinstance(aparams, dict) else None,
            "audio_bitrate": prop("audio_bitrate"),
            "dropped_frames": prop("frame_drop_count"),
            "decoder_dropped": prop("decoder_frame_drop_count"),
            "cache_duration": prop("demuxer_cache_duration"),
        }

    def timeshift_action(self, action, delta=0):
        if self.state != "playing":
            return
        if self.timeshift_engine:
            self.timeshift_engine.request(action, delta)
        else:
            self.error.emit("Time shifting unavailable. Enable local time shifting in its settings and restart playback.")

    def _handle_timeshift_notice(self, generation, message):
        if generation == self.generation and not self.closing:
            if not self.timeshift_status.get("available") or "returning to live" in message:
                self.timeshift_status = {**self.timeshift_status, "problem": message, "preparing": False}
                self.timeshift_changed.emit(self.timeshift_status)
            self.error.emit(message)

    def _handle_timeshift(self, generation, status):
        if generation != self.generation or self.closing or self.state not in ("loading", "playing"):
            return
        if not status.get("available") and self.timeshift_status.get("problem"):
            status = {**status, "problem": self.timeshift_status["problem"]}
        self.timeshift_status = status
        self.timeshift_changed.emit(status)

    def shutdown(self):
        if self.closing:
            return
        self.closing = True
        self._clear_recovery()
        self._cancel_startup_cache()
        self.generation += 1
        self.timeout.stop()
        self.stop_deadline.stop()
        self.password = ""
        self.session = None
        core, self.core = self.core, None
        engine, self.timeshift_engine = self.timeshift_engine, None
        if engine:
            engine.stop()
        def terminate():
            try:
                for buffer in (engine, self.retiring_timeshift):
                    if buffer:
                        buffer.join()
                if self.retire_thread is not None:
                    self.retire_thread.join()
                if self.track_thread is not None:
                    self.track_thread.join()
                if self.cache_thread is not None:
                    self.cache_thread.join()
                if core is not None:
                    core.terminate()
            finally:
                self.closed.emit()
        # The video surface must free its GL render context BEFORE this method.
        # Network teardown stays off Qt's GUI thread; no external process is touched.
        self.shutdown_thread = threading.Thread(target=terminate, name="mpv-shutdown")
        self.shutdown_thread.start()
