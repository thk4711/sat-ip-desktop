#!/usr/bin/env python3
"""Opt-in local-file render smoke test. Never connects to a SAT-IP tuner."""
import argparse
from dataclasses import replace
from pathlib import Path
import tempfile
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from satip_desktop.config import Preferences
from satip_desktop.demo import DemoServer
from satip_desktop.gui import Window
from satip_desktop.appearance import apply_appearance
from satip_desktop.languages import normalize_language
from satip_desktop.playback import media_tracks
from satip_desktop.widgets import PROGRAMME_ROLE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="MPEG-TS fixture with MPEG-2/H.264 and supported normal audio")
    parser.add_argument("--audio-languages", nargs="+", type=normalize_language, default=["deu"],
                        help="Ordered audio-language preferences, e.g. eng deu")
    parser.add_argument("--null-audio", action="store_true", help="Use a null audio output for a container with no sound device")
    parser.add_argument("--check-epg", action="store_true", help="Inject synthetic current/next metadata; never query or tune another channel")
    args = parser.parse_args()
    surface = QSurfaceFormat()
    surface.setVersion(3, 2)
    surface.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    QSurfaceFormat.setDefaultFormat(surface)
    app = QApplication([])
    apply_appearance(app)
    errors, progress, colors = [], [], []
    with tempfile.TemporaryDirectory() as directory:
        demo = DemoServer(args.file)
        window = Window(replace(Preferences(), connection=demo.connection, mute=True,
                                audio_languages=args.audio_languages),
                        Path(directory) / "preferences.json")
        window.demo_mode = True
        window.player.finite_stream = True
        if args.check_epg:
            now = time.time()
            window.guide.cache[demo.connection.channel_uuid] = [
                {"title": "Fixture current programme", "start": now - 900, "stop": now + 900},
                {"title": "Fixture next programme", "start": now + 900, "stop": now + 1800}]
            window.set_catalogue([(demo.connection.channel_uuid, "EPG fixture")])
        window.player.error.connect(errors.append)
        if args.null_audio:
            window.player.ready.connect(lambda: setattr(window.player.core, "ao", "null"))
        window.player.ready.connect(lambda: QTimer.singleShot(0, window.play))
        overlay_commands = []
        window.player.ready.connect(lambda: wrap_commands(window.player))

        def wrap_commands(player):
            original = player.commands
            def commands(items, success=None):
                overlay_commands.extend(item for item in items if item[0] == "osd-overlay")
                return original(items, success)
            player.commands = commands

        def osd_overlay_sent():
            return bool(overlay_commands)

        def inspect():
            if window.player.core and window.player.state == "playing":
                try:
                    if args.check_epg:
                        if ("Fixture current programme" not in str(window.channel_selector.itemData(
                                    window.channel_selector.currentIndex(), PROGRAMME_ROLE))
                                or "Fixture current programme" not in window.programme.accessibleDescription()
                                or "Fixture next programme" not in window.programme.toolTip()):
                            errors.append("Synthetic EPG is missing from channel list or programme controls")
                        if osd_overlay_sent():
                            errors.append("Channel startup unexpectedly showed a banner")
                        QTest.mouseClick(window.video, Qt.MouseButton.LeftButton)
                        if osd_overlay_sent():
                            errors.append("Clicking video unexpectedly showed a banner")
                    progress.append(window.player.core.time_pos)
                    tracks = window.player.core.track_list
                    _, expected_audio = media_tracks(tracks, args.audio_languages)
                    if window.player.core.aid != expected_audio:
                        errors.append("Player did not select the preferred audio track")
                    image = window.video.grabFramebuffer()
                    if image.isNull():
                        errors.append("No rendered framebuffer")
                    else:
                        samples = [image.pixelColor(x, y)
                                   for x in range(0, image.width(), max(1, image.width() // 32))
                                   for y in range(0, image.height(), max(1, image.height() // 32))]
                        colors.append(len({pixel.rgb() for pixel in samples}))
                        triples = [(p.red(), p.green(), p.blue()) for p in samples]
                        if not all(any(rgb[channel] > 150 and
                                       rgb[channel] > max(rgb[(channel + 1) % 3], rgb[(channel + 2) % 3]) + 60
                                       for rgb in triples) for channel in range(3)):
                            errors.append("Rendered test pattern lacks expected red/green/blue regions")
                    window.resize(900, 600)
                    QTest.mouseDClick(window.video, Qt.MouseButton.LeftButton)
                    if not window.isFullScreen():
                        errors.append("Double-click did not enter fullscreen")
                    if args.check_epg:
                        QTest.mouseClick(window.video, Qt.MouseButton.LeftButton)
                        if osd_overlay_sent():
                            errors.append("Clicking fullscreen video unexpectedly showed a banner")
                    QTest.mouseDClick(window.video, Qt.MouseButton.LeftButton)
                    if window.isFullScreen():
                        errors.append("Double-click did not leave fullscreen")
                except Exception:
                    errors.append("Cannot inspect playback progress")
        QTimer.singleShot(4000, inspect)
        QTimer.singleShot(7000, inspect)
        QTimer.singleShot(9000, window.close)
        window.show()
        try:
            app.exec()
        finally:
            demo.close()
    print("Playback time samples:", progress)
    print("Distinct framebuffer color samples:", colors)
    for error in errors:
        print("ERROR:", error)
    success = (not errors and len(progress) == 2
               and all(isinstance(p, (float, int)) for p in progress)
               and progress[1] > progress[0] and len(colors) == 2 and min(colors) > 4)
    print("PASS: local HTTP/demux/audio-selection/render lifecycle" if success else "FAIL: local playback smoke test")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
