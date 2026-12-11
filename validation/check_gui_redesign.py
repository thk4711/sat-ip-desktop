#!/usr/bin/env python3
"""Capture tuner-free light-theme layout checks using real Qt/libmpv playback.

Run with source or extracted AppImage Python; see validation/README.md.
Does not change desktop settings. Profiles and media connections are disposable.
Screenshots require visual review; this is not physical playback qualification.
"""
import argparse
from dataclasses import replace
from pathlib import Path
import tempfile
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from satip_desktop.appearance import (LIGHT, apply_appearance, apply_desktop_font,
                                      palette_for, stylesheet)
from satip_desktop.config import Preferences
from satip_desktop.demo import DemoServer
from satip_desktop.gui import Window


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("output", type=Path, help="Directory for screenshots")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    surface = QSurfaceFormat()
    surface.setVersion(3, 2)
    surface.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    QSurfaceFormat.setDefaultFormat(surface)
    app = QApplication([])
    apply_appearance(app)
    apply_desktop_font(app)
    errors = []

    def wait(predicate, label, check_errors=True):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            app.processEvents()
            if check_errors and errors:
                raise RuntimeError(str(errors))
            if predicate():
                return
            QTest.qWait(50)
        raise RuntimeError("Timed out: " + label)

    with tempfile.TemporaryDirectory(prefix="satip-gui-check-") as directory:
        demo = DemoServer(args.file)
        window = Window(replace(Preferences(), connection=demo.connection, mute=True),
                        Path(directory) / "preferences.json")
        window.demo_mode = True
        window.player.finite_stream = True
        window.player.error.connect(errors.append)
        window.player.ready.connect(lambda: setattr(window.player.core, "ao", "null"))
        now = time.time()
        window.guide.cache[demo.connection.channel_uuid] = [
            {"title": "Current test programme", "start": now - 900, "stop": now + 900},
            {"title": "Next test programme", "start": now + 900, "stop": now + 1800}]
        window.set_catalogue([(demo.connection.channel_uuid, "Test channel")])

        def capture(name):
            # Force only this process: the native portal can override Qt's
            # setColorScheme request with the desktop's dark preference.
            accent = app.desktop_accent.color()
            app.setStyleSheet("")
            app.setPalette(palette_for(app.palette(), False, accent))
            app.setStyleSheet(stylesheet(LIGHT, accent))
            QTest.qWait(250)
            assert app.palette().color(app.palette().ColorRole.Window).lightness() > 128
            if window.overlay_mode():
                assert window.stage.rect().contains(window.controls.geometry())
            else:
                assert window.controls.palette().color(
                    window.controls.palette().ColorRole.Window).lightness() > 128
            assert window.grab().save(str(args.output / (name + ".png")))
            print(name, "window", window.size().toTuple(), "stage", window.stage.size().toTuple(),
                  "controls", window.controls.geometry().getRect(),
                  "DPR", window.devicePixelRatioF(), flush=True)

        try:
            window.resize(960, 600)
            window.show()
            wait(lambda: window.render_ready, "renderer")
            window.play()
            wait(lambda: window.player.state == "playing" and
                 (window.player.core.time_pos or 0) > 1, "playback")
            capture("window-light")
            window.resize(600, 480)
            wait(lambda: window.width() == 600, "narrow window")
            assert window.volume.isHidden(), "Volume slider should hide below 640 px"
            capture("narrow-light")
            window.resize(960, 600)
            wait(lambda: window.width() == 960, "normal window")
            assert not window.volume.isHidden()
            window.set_sidebar_visible(True)
            capture("sidebar-light")
            window.set_sidebar_visible(False)
            window.toggle_fullscreen()
            wait(lambda: window.isFullScreen(), "fullscreen")
            window.reveal_overlay()
            capture("fullscreen-light")
            QTest.mouseClick(window.video, Qt.MouseButton.LeftButton)
            capture("fullscreen-click-light")
            window.volume.setValue(50)
            assert not window.controls.isHidden(), "Volume feedback should reveal the floating controls"
            capture("fullscreen-volume-light")
            # Synthetic status tests layout only, not delayed playback.
            status = {"enabled": True, "available": True, "paused": True,
                      "available_seconds": 120, "behind_live_seconds": 30}
            window.player.timeshift_status = status
            window.timeshift_changed(status)
            window.reveal_overlay()
            capture("fullscreen-timeshift-light")
            window.toggle_fullscreen()
            print("PASS: local light-theme playback, narrow layout and fullscreen captures on",
                  app.platformName(), flush=True)
        finally:
            window.close()
            try:
                wait(lambda: window.shutdown_complete, "shutdown", check_errors=False)
            finally:
                demo.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
