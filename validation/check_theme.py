#!/usr/bin/env python3
"""Test the packaged Qt portal integration on a private D-Bus session.

Run: dbus-run-session -- python3 validation/check_theme.py /path/to/AppDir
The host test driver needs python3-dbus and python3-gi; the AppImage does not.
No desktop settings or tuner connections are changed.
"""
import os
from pathlib import Path
import subprocess
import sys


def client():
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout
    from satip_desktop.appearance import apply_appearance

    app = QApplication([])
    apply_appearance(app)
    dialog = QDialog()
    label = QLabel("TV setup")
    label.setObjectName("heading")
    QVBoxLayout(dialog).addWidget(label)
    dialog.show()
    states = [Qt.ColorScheme.Light, Qt.ColorScheme.Dark, Qt.ColorScheme.Light]
    observed = []

    def check():
        expected = states[len(observed)]
        if app.styleHints().colorScheme() != expected:
            return
        background = dialog.palette().color(QPalette.ColorRole.Window).lightness()
        text = dialog.palette().color(QPalette.ColorRole.WindowText).lightness()
        if (background < text) != (expected == Qt.ColorScheme.Dark):
            return
        if label.palette().color(QPalette.ColorRole.WindowText) != dialog.palette().color(QPalette.ColorRole.WindowText):
            return
        observed.append(expected)
        print(expected.name, flush=True)
        if len(observed) == len(states):
            print(f"PASS: packaged {app.platformName()} portal theme, light → dark → light in an open window", flush=True)
            app.exit(0)

    timer = QTimer()
    timer.timeout.connect(check)
    timer.start(50)
    QTimer.singleShot(12000, lambda: app.exit(1))
    return app.exec()


def driver(root):
    import dbus
    import dbus.service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        raise SystemExit("Run this check under dbus-run-session.")
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    if bus.name_has_owner("org.freedesktop.portal.Desktop"):
        raise SystemExit("A desktop portal is already running. Use a new dbus-run-session.")
    name = dbus.service.BusName("org.freedesktop.portal.Desktop", bus=bus)

    class Settings(dbus.service.Object):
        scheme = 2

        def values(self):
            return {"org.freedesktop.appearance": {"color-scheme": dbus.UInt32(self.scheme)},
                    "org.gnome.desktop.interface": {"font-name": "Sans 11", "gtk-theme": "Adwaita"}}

        @dbus.service.method("org.freedesktop.portal.Settings", in_signature="as", out_signature="a{sa{sv}}")
        def ReadAll(self, namespaces):
            return self.values()

        @dbus.service.method("org.freedesktop.portal.Settings", in_signature="ss", out_signature="v")
        def Read(self, namespace, key):
            return self.values().get(namespace, {}).get(key, "")

        @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="ss", out_signature="v")
        def Get(self, interface, property_name):
            return dbus.UInt32(0)  # No file chooser is needed by this fixture.

        @dbus.service.signal("org.freedesktop.portal.Settings", signature="ssv")
        def SettingChanged(self, namespace, key, value):
            pass

    settings = Settings(name, "/org/freedesktop/portal/desktop")
    site = root / "usr/lib/python3.13/site-packages"
    env = {**os.environ, "SATIP_APPDIR": str(root), "PYTHONHOME": str(root / "usr"),
           "PYTHONPATH": str(site), "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "LD_LIBRARY_PATH": f"{root}/usr/lib:{site}/PySide6/Qt/lib",
           "QT_PLUGIN_PATH": str(site / "PySide6/Qt/plugins"), "QT_QPA_PLATFORMTHEME": "xdgdesktopportal"}
    process = subprocess.Popen([str(root / "usr/bin/python3.13"), __file__, "--client"],
                               env=env, stdout=subprocess.PIPE, text=True)
    loop = GLib.MainLoop()
    seen = []

    def output(fd, condition):
        line = process.stdout.readline().strip()
        if line:
            print(line, flush=True)
        if line in ("Light", "Dark"):
            seen.append(line)
            if len(seen) < 3:
                settings.scheme = 1 if line == "Light" else 2
                settings.SettingChanged("org.freedesktop.appearance", "color-scheme", dbus.UInt32(settings.scheme))
        if not line and condition & GLib.IO_HUP:
            loop.quit()
            return False
        return True

    GLib.io_add_watch(process.stdout.fileno(), GLib.IO_IN | GLib.IO_HUP, output)
    try:
        loop.run()
        result = process.wait(timeout=5)
        return result if result else int(seen != ["Light", "Dark", "Light"])
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


if __name__ == "__main__":
    sys.exit(client() if sys.argv[1:] == ["--client"] else driver(Path(sys.argv[1]).resolve()))
