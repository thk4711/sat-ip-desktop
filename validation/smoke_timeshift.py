#!/usr/bin/env python3
"""Opt-in headless local-storage/libmpv check. No tuner, display or audible audio."""
import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time

from satip_desktop.config import Connection
from satip_desktop.playback import media_tracks
from satip_desktop.resources import ffmpeg_binary, import_mpv
from satip_desktop.timeshift import DesktopTimeshift
from satip_desktop.timeshift_storage import LocalStorage
from satip_desktop.languages import normalize_language


def check_qt_player(connection, startup_jitter=False, audio_languages=None):
    from dataclasses import replace
    from unittest.mock import Mock, patch
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QWidget
    from satip_desktop.config import Preferences
    from satip_desktop.gui import Window
    from satip_desktop.player import Player
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication.instance() or QApplication([])
    class Surface(QWidget):
        def __init__(self, _player, parent=None):
            super().__init__(parent)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        def shutdown(self):
            pass
    player = Player()
    window = None
    errors = []
    allowed_errors = []
    player.error.connect(errors.append)
    player.initialize()
    player.core.vo, player.core.ao = "null", "null"
    previous_cache = os.environ.get("XDG_CACHE_HOME")
    try:
        with tempfile.TemporaryDirectory(prefix="desktop-qt-timeshift-") as temp:
            os.environ["XDG_CACHE_HOME"] = temp
            cache_parent = Path(temp) / "satip-desktop"
            cache_parent.mkdir(mode=0o775)
            cache_parent.chmod(0o775)
            backend = Mock(directory=Path(temp) / "backend", running=True, source="")
            backend.directory.mkdir()
            (backend.directory / "source.json").write_text(json.dumps(
                {"frontend": "synthetic", "name": "Synthetic tuner", "position": 1}))
            (backend.directory / "channels.json").write_text(json.dumps(
                {"channels": [(connection.channel_uuid, connection.channel_name)]}))
            backend.api.return_value.request.return_value = {"entries": []}
            backend.playback.return_value = (connection, "fixture-only")
            window = Window(replace(Preferences(), connection=connection, audio_languages=audio_languages or ["deu"]),
                            Path(temp) / "preferences.json",
                            player=player, video_factory=Surface)
            window.local_backend = backend
            window.backend_worker = Mock()
            window.local_started([(connection.channel_uuid, connection.channel_name)], "")
            window.show()
            player.ready.emit()
            def wait(predicate, label):
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    app.processEvents()
                    if any(error not in allowed_errors for error in errors):
                        raise RuntimeError("Qt player: " + str(errors))
                    if predicate():
                        return
                    time.sleep(.02)
                raise RuntimeError("Qt player timed out: " + label)
            wait(lambda: player.state == "playing", "automatic initial playback")
            def check_audio():
                _, expected = media_tracks(player.core.track_list, audio_languages)
                assert player.core.aid == expected, "Preferred audio track was not preserved"
            check_audio()
            if startup_jitter:
                # The server inserts a 650 ms delivery gap a few seconds after
                # tuning. Observe continuity, not merely eventual progress.
                initial = player.core.time_pos
                minimum_cache = float("inf")
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline:
                    app.processEvents()
                    assert not errors, "Startup produced a playback error"
                    duration = player.core.demuxer_cache_duration
                    assert duration is not None and duration > .1, "Startup cache drained"
                    minimum_cache = min(minimum_cache, duration)
                    assert not player.core.paused_for_cache, "Startup paused to refill cache"
                    time.sleep(.02)
                assert player.core.time_pos > initial + 5, "Startup picture did not advance"
                print(f"PASS: startup delivery gap, minimum selected-stream cache {minimum_cache:.2f}s")
            assert not hasattr(window, "play_button") and not hasattr(window, "stop_button")
            assert window.live_button.text() == "LIVE"
            wait(lambda: player.timeshift_status.get("ram_prebuffer_seconds", 0) >= 6, "RAM prebuffer")
            assert window.pause_button.isEnabled(), "Pause remained greyed out"
            assert cache_parent.stat().st_mode & 0o777 == 0o775, "Cache-parent permissions changed"
            window.pause_button.click()
            wait(lambda: player.timeshift_status.get("paused"), "pause")
            saved_pause = player.core.time_pos
            def close_settings():
                dialog = window.settings_dialog
                assert dialog is not None and dialog.isVisible(), "Preferences did not open"
                try:
                    assert not dialog.isModal(), "Preferences blocked the main window"
                    assert list(dialog.page_info) == ["tuner", "channels", "languages", "playback", "timeshift", "logos"], "Preferences is missing a page"
                    assert dialog.timeshift_page is not None, "Time shifting is not integrated into Preferences"
                finally:
                    dialog.reject()
                assert window.settings_dialog is None, "Preferences did not close"
            with patch("satip_desktop.resources.appdir", return_value=Path(temp)):
                window.configure_receiver()
                close_settings()
                window.configure_receiver(timeshift=True)
                assert window.settings_dialog.current_page() == "timeshift", "Wrong Preferences page"
                close_settings()
            assert player.state == "playing" and player.timeshift_status["paused"], "Settings changed playback state"
            assert abs(player.core.time_pos - saved_pause) < .2, "Opening settings lost the paused picture"
            backend.start.assert_not_called()
            window.pause_button.click()
            wait(lambda: not player.timeshift_status.get("paused"), "first raw-to-archive resume")
            check_audio()
            assert abs(player.core.time_pos - saved_pause) < .5, "First resume lost the pause point"
            player.timeshift_action("pause")
            wait(lambda: player.timeshift_status.get("paused"), "pause archive playback")
            position = player.core.time_pos
            player.timeshift_action("seek", -2)
            wait(lambda: player.timeshift_engine.seek_target is None and player.core.time_pos is not None
                 and abs(player.core.time_pos - (position - 2)) < .3, "paused exact seek")
            player.timeshift_action("pause")
            wait(lambda: not player.timeshift_status.get("paused"), "resume")
            window.live_button.click()
            wait(lambda: not player.timeshift_status.get("enabled"), "return to live")
            check_audio()
            player.stop()
            wait(lambda: player.state == "idle", "stop with capture cleanup")
            window.play()
            wait(lambda: player.state == "playing", "fresh channel session")
            wait(lambda: player.timeshift_status.get("ram_prebuffer_seconds", 0) >= 4, "fresh RAM buffer")
            player.timeshift_action("pause")
            wait(lambda: player.timeshift_status.get("paused"), "pause before storage failure")
            allowed_errors.append("Local time-shift storage unavailable – returning to live TV")
            player.timeshift_engine.storage.identity = None  # Synthetic readiness loss, never fill a real disk.
            wait(lambda: player.state == "playing" and player.timeshift_engine.ts.buffer is None,
                 "storage failure recovery to direct live")
            assert not player.core.pause, "Storage failure left direct live TV paused"
            check_audio()
            # Returning to live and emitting the queued Qt notice are separate
            # callbacks; wait for both before checking the exact notice count.
            wait(lambda: errors == allowed_errors, "storage failure notice")
            assert errors == allowed_errors, "Storage failure did not produce exactly one notice"
            window.close()
            player.shutdown_thread.join(timeout=20)
            assert not player.shutdown_thread.is_alive(), "Shutdown did not finish"
            assert not list(Path(temp).rglob("segment-*.ts")), "Qt player retained history"
            print("PASS: automatic TV startup, enabled Pause with 0775 cache parent, settings during pause, LIVE and recovery")
    finally:
        if window is not None:
            window.close()
            if window.guide.worker:
                window.guide.worker.join()
        player.shutdown()
        player.shutdown_thread.join()
        app.processEvents()
        if previous_cache is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = previous_cache


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="Synthetic TS fixture with supported normal audio")
    parser.add_argument("--audio-languages", nargs="+", type=normalize_language, default=["deu"],
                        help="Ordered audio-language preferences, e.g. eng deu")
    parser.add_argument("--qt-player", action="store_true", help="Also exercise actual Qt/Player callbacks without a display")
    parser.add_argument("--startup-jitter", action="store_true",
                        help="With --qt-player, verify startup through a brief synthetic delivery gap")
    args = parser.parse_args()
    if args.startup_jitter and not args.qt_player:
        parser.error("--startup-jitter requires --qt-player")
    subscriptions = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            subscriptions.append(1)
            self.send_response(200)
            self.end_headers()
            process = subprocess.Popen([ffmpeg_binary(), "-nostdin", "-loglevel", "error",
                                        "-re", "-stream_loop", "-1", "-i", str(args.file),
                                        "-map", "0", "-c", "copy", "-f", "mpegts", "pipe:1"],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            started, delayed = time.monotonic(), False
            try:
                while data := process.stdout.read1(64 * 1024):
                    if args.startup_jitter and not delayed and time.monotonic() - started >= 2.5:
                        delayed = True
                        time.sleep(.65)
                    self.wfile.write(data)
            except (OSError, BrokenPipeError):
                pass
            finally:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                process.stdout.close()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    core = import_mpv().MPV(config=False, vo="null", ao="null", pause=True, idle=True,
                            aid="no", sid="no", demuxer_lavf_format="mpegts",
                            input_default_bindings=False, terminal=False, msg_level="all=no",
                            cache=True, cache_secs=3)
    paths, statuses, notices, failures = queue.Queue(), [], [], []
    engine = None
    try:
        with tempfile.TemporaryDirectory(prefix="desktop-timeshift-") as temp:
            storage = LocalStorage(Path(temp) / "history")
            connection = Connection(address=f"http://127.0.0.1:{server.server_port}",
                                    channel_uuid="a" * 32, username="synthetic")
            engine = DesktopTimeshift(core, connection, "fixture-only", 4 * 1024**3,
                                      paths.put, statuses.append, notices.append, failures.append, storage=storage,
                                      audio_languages=args.audio_languages)
            def wait(predicate, label, timeout=20):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if failures:
                        raise RuntimeError(failures[-1])
                    if predicate():
                        return
                    time.sleep(.05)
                raise RuntimeError("Timed out: " + label + "; notices: " + str(notices))
            path = paths.get(timeout=15)
            if path is None:
                raise RuntimeError("No local prebuffer: " + str(notices))
            core.command("loadfile", path, "replace")
            wait(lambda: bool(core.track_list) and core.time_pos is not None, "initial stream")
            video, audio = media_tracks(core.track_list, args.audio_languages)
            core.vid, core.aid, core.pause = video, audio, False
            engine.started()
            wait(lambda: statuses and statuses[-1]["ram_prebuffer_seconds"] >= 6, "RAM prebuffer")
            assert not list(storage.directory.glob("rolling-*")), "Live TV wrote disk history"
            engine.request("pause")
            wait(lambda: statuses[-1]["enabled"] and statuses[-1]["paused"], "pause activation")
            position = core.time_pos
            time.sleep(3)
            assert abs(core.time_pos - position) < .2, "Paused picture advanced"
            assert list(storage.directory.glob("rolling-*")), "Pause did not start disk capture"
            engine.request("seek", -2)
            wait(lambda: engine.seek_target is None and core.time_pos is not None
                 and abs(core.time_pos - (position - 2)) < .3, "paused exact backward seek")
            assert core.pause, "Seeking resumed paused playback"
            engine.request("pause")
            wait(lambda: not statuses[-1]["paused"], "resume")
            resumed = core.time_pos
            wait(lambda: core.time_pos > resumed + 1, "resumed playback progress")
            engine.request("live")
            wait(lambda: not statuses[-1]["enabled"] and not core.pause, "return to live")
            assert not list(storage.directory.glob("rolling-*")), "Return to live retained disk history"
            assert len(subscriptions) == 1, "Reader handover retuned the source"
            runtime = engine.runtime
            engine.stop()
            engine.join()
            assert not runtime.exists(), "Shutdown retained RAM history"
            print("PASS: RAM-only live, local pause capture, paused seek, resume, return to live and cleanup")
            print("Upstream subscriptions:", len(subscriptions))
            if args.qt_player:
                check_qt_player(connection, startup_jitter=args.startup_jitter, audio_languages=args.audio_languages)
    finally:
        if engine:
            engine.stop()
            engine.join()
        core.terminate()
        server.shutdown()
        server.server_close()
        thread.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
