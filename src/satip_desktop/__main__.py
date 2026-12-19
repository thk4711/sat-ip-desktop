"""Desktop entry point. Never start appliance services or grab global input."""
import argparse
from pathlib import Path
import sys
from dataclasses import replace

from .config import load_preferences, Preferences, preferences_path


SHUTDOWN_JOIN_TIMEOUT = 5


def main():
    parser = argparse.ArgumentParser(description="SAT-IP Desktop television")
    parser.add_argument("--preferences", type=Path, default=preferences_path(),
                        help="Override the desktop preferences file for isolated testing")
    parser.add_argument("--demo-file", type=Path,
                        help="Play a local MPEG-TS fixture through an isolated loopback server (no tuner)")
    parser.add_argument("--check-runtime", action="store_true",
                        help="Check Python/Qt/libmpv installation without opening a window or stream")
    parser.add_argument("--check-backend", action="store_true",
                        help="Test bundled Tvheadend startup/authentication/cleanup using a temporary profile (no tuner)")
    parser.add_argument("--install-desktop-entry", action="store_true",
                        help="Install a per-user launcher and icon for this AppImage (no TV startup)")
    parser.add_argument("--language", choices=("system", "en", "de"), default=None,
                        help="Override the interface language for this session (system, en, de)")
    parser.add_argument("--check-updates", action="store_true",
                        help="Check for a newer published release over HTTPS without opening a window")
    args = parser.parse_args()
    if args.check_updates:
        from .dialogs import application_version
        from .updates import check_for_updates
        current = application_version()
        try:
            info = check_for_updates(current)
        except ValueError as failure:
            print(f"Update check failed: {failure}", file=sys.stderr)
            return 1
        if info.available:
            print(f"Update available: {info.latest_version} (current: {info.current_version})")
            if info.release_url:
                print(f"Release: {info.release_url}")
            if info.zsync_url:
                print(f"Delta (.zsync): {info.zsync_url}")
        else:
            print(f"SAT-IP Desktop {info.current_version} is up to date (latest: {info.latest_version}).")
        return 0
    if args.install_desktop_entry:
        import os
        from .desktop_entry import install_desktop_entry
        image = os.environ.get("APPIMAGE")
        if not image:
            print("Run this option through the AppImage, not from a checkout.", file=sys.stderr)
            return 1
        try:
            launcher = install_desktop_entry(image)
        except (OSError, ValueError) as failure:
            print(f"Desktop integration failed: {failure}", file=sys.stderr)
            return 1
        print(f"Installed desktop launcher: {launcher}")
        return 0
    if args.check_backend:
        import tempfile
        from .resources import backend_binary
        from .local_backend import LocalBackend
        binary = backend_binary()
        if binary is None:
            print("This command requires the AppImage's bundled backend; no host Tvheadend is used.", file=sys.stderr)
            return 1
        with tempfile.TemporaryDirectory(prefix="satip-desktop-backend-check-") as directory:
            backend = LocalBackend(binary, Path(directory))
            try:
                api = backend.start()
                api.grid("access/entry/grid")
                print("Bundled Tvheadend started, authenticated and stopped; no tuner discovery or scan.")
            except (OSError, ValueError):
                print("Bundled backend self-test failed (check ports 19981/19982).", file=sys.stderr)
                return 1
            finally:
                backend.close()
        return 0
    if args.check_runtime:
        try:
            import PySide6
            from .resources import import_mpv, appdir, ffmpeg_binary
            import_mpv()
            if appdir() and ffmpeg_binary() is None:
                raise OSError("Bundled FFmpeg is missing")
            print(f"Python {sys.version.split()[0]}, Qt/PySide6 {PySide6.__version__}, libmpv loaded")
            print("FFmpeg time-shift capture available" if ffmpeg_binary() else
                  "FFmpeg not installed; checkout time shifting is unavailable")
        except (ImportError, OSError):
            print("Missing desktop dependency. Run scripts/setup.sh and install libmpv2.", file=sys.stderr)
            return 1
        return 0
    from .qt_messages import install_qt_message_filter
    install_qt_message_filter()
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QSurfaceFormat
    from PySide6.QtWidgets import QApplication
    try:
        from .gui import Window
    except ImportError:
        print("Install this project with scripts/setup.sh (see README.md).", file=sys.stderr)
        return 1
    # Request desktop OpenGL rather than relying on X11 window-ID embedding.
    surface = QSurfaceFormat()
    surface.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
    surface.setVersion(3, 2)
    surface.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    QSurfaceFormat.setDefaultFormat(surface)
    app = QApplication([sys.argv[0]])
    app.setApplicationName("satip-desktop")
    from .desktop_entry import configure_application
    configure_application(app)
    from .appearance import apply_appearance
    apply_appearance(app)
    from .resources import appdir
    if appdir():
        from PySide6.QtGui import QFontDatabase
        for font in sorted((appdir() / "usr/share/fonts").glob("*.[ot]tf")):
            QFontDatabase.addApplicationFont(str(font))
        from .appearance import apply_desktop_font
        apply_desktop_font(app)
    error = None
    try:
        preferences = load_preferences(args.preferences)
    except ValueError as failure:
        preferences, error = Preferences(), str(failure)
    from .i18n import install_translations
    install_translations(app, args.language or preferences.ui_language)
    demo = None
    if args.demo_file:
        from .demo import DemoServer
        try:
            demo = DemoServer(args.demo_file)
        except (OSError, ValueError):
            print("Cannot open the requested MPEG-TS demo file", file=sys.stderr)
            return 1
        preferences = replace(preferences, connection=demo.connection)
    window = Window(preferences, args.preferences, preferences_writable=error is None)
    from .resources import backend_binary, data_directory
    local = None
    if backend_binary() and not demo:
        from .local_backend import LocalBackend
        local = LocalBackend(backend_binary(), data_directory() / "backend")
        window.local_backend = local
    window.demo_mode = demo is not None
    window.player.finite_stream = demo is not None
    if demo:
        window.player.ready.connect(lambda: QTimer.singleShot(0, window.play))
    window.show()
    if error:
        window.show_error(error)
    elif local:
        if (local.directory / "channels.json").exists():
            QTimer.singleShot(0, window.restore_receiver)
        else:
            QTimer.singleShot(0, window.configure_receiver)
    elif not demo:
        from PySide6.QtCore import QCoreApplication
        window.show_error(
            QCoreApplication.translate(
                "main",
                "The bundled TV backend is unavailable. Use the AppImage for TV setup and playback.",
            )
        )
    try:
        return app.exec()
    finally:
        window.guide.close()
        guide_worker = window.guide.worker
        if guide_worker:
            guide_worker.join(timeout=SHUTDOWN_JOIN_TIMEOUT)
        if demo:
            demo.close()
        if local:
            backend_worker = window.backend_worker
            if backend_worker:
                backend_worker.join(timeout=SHUTDOWN_JOIN_TIMEOUT)
            local.close()


if __name__ == "__main__":
    sys.exit(main())
