"""Optional session-bus integration: screen-blank inhibition and MPRIS media controls."""
import math
import secrets
import threading
import time

from PySide6.QtCore import (
    ClassInfo,
    Property,
    Q_ARG,
    Q_RETURN_ARG,
    QMetaObject,
    QMetaType,
    QObject,
    Qt,
    Signal,
    Slot,
)

try:
    from PySide6.QtDBus import (
        QDBusAbstractAdaptor,
        QDBusArgument,
        QDBusConnection,
        QDBusInterface,
        QDBusMessage,
        QDBusObjectPath,
        QDBusPendingCallWatcher,
    )
except ImportError:  # QtDBus is optional outside the AppImage.
    QDBusConnection = None
    QDBusAbstractAdaptor = QObject
    QDBusInterface = None


MPRIS_PATH = "/org/mpris/MediaPlayer2"
MPRIS_SERVICE = "org.mpris.MediaPlayer2.satip_desktop"
PLAYER_INTERFACE = "org.mpris.MediaPlayer2.Player"

PORTAL_SERVICE = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_INHIBIT_INTERFACE = "org.freedesktop.portal.Inhibit"
PORTAL_REQUEST_INTERFACE = "org.freedesktop.portal.Request"
PORTAL_INHIBIT_IDLE = 8

SCREENSAVER_SERVICE = "org.freedesktop.ScreenSaver"
SCREENSAVER_PATH = "/org/freedesktop/ScreenSaver"
SCREENSAVER_INTERFACE = "org.freedesktop.ScreenSaver"


class ScreenInhibitor(QObject):
    """Keep the screen awake while TV plays.

    Prefers org.freedesktop.portal.Inhibit (suited to GNOME/Wayland) and falls
    back to org.freedesktop.ScreenSaver on desktops without the portal.
    Uses a private session-bus connection per generation so closing the
    connection also releases the inhibition cleanly.
    """
    NAME = "satip-desktop-inhibit"
    _portal_finished = Signal(int, str, str)

    def __init__(self, parent=None, enabled=True):
        super().__init__(parent)
        self.enabled = enabled
        self.connection = None
        self.connection_name = None
        self.backend = None
        self.portal_handle = None
        self.pending = None
        self.pending_stage = None
        self.portal_worker = None
        self.requested = False
        self.reason = "Watching TV"
        self.retry_at = 0.0
        self._generation = 0
        self._portal_finished.connect(self._on_portal_finished, Qt.ConnectionType.QueuedConnection)

    @property
    def active(self):
        return self.connection is not None

    @property
    def _busy(self):
        return self.pending is not None or self.portal_worker is not None

    def set_active(self, active, reason="Watching TV"):
        self.requested = active
        if active:
            self.reason = reason
            if self.connection is None and not self._busy and time.monotonic() >= self.retry_at:
                self.inhibit(reason)
        elif self.connection is not None or self._busy:
            self.release()

    def inhibit(self, reason):
        if QDBusConnection is None or not self.enabled:
            return False
        self._generation += 1
        generation = self._generation
        name = f"{self.NAME}-{generation}"
        bus = QDBusConnection.connectToBus(QDBusConnection.BusType.SessionBus, name)
        if not bus.isConnected():
            QDBusConnection.disconnectFromBus(name)
            self.retry_at = time.monotonic() + 30
            return False
        self.connection_name = name
        self.reason = reason
        # Probe portal availability asynchronously first; never block the GUI thread.
        probe = QDBusMessage.createMethodCall(
            PORTAL_SERVICE, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get"
        )
        probe.setArguments([PORTAL_INHIBIT_INTERFACE, "version"])
        watcher = QDBusPendingCallWatcher(bus.asyncCall(probe, 1000), self)
        self.pending = watcher
        self.pending_stage = "portal_probe"
        watcher.finished.connect(lambda _call: self.completed(watcher, bus, generation=generation))
        return True

    def _inhibit_screensaver(self, bus, reason, generation):
        message = QDBusMessage.createMethodCall(
            SCREENSAVER_SERVICE, SCREENSAVER_PATH, SCREENSAVER_INTERFACE, "Inhibit"
        )
        message.setArguments(["satip-desktop", reason])
        watcher = QDBusPendingCallWatcher(bus.asyncCall(message, 1000), self)
        self.pending = watcher
        self.pending_stage = "screensaver"
        watcher.finished.connect(lambda _call: self.completed(watcher, bus, generation=generation))

    def _call_portal_inhibit(self, connection_name, reason):
        if QDBusInterface is None:
            return ""
        conn = QDBusConnection(connection_name)
        iface = QDBusInterface(PORTAL_SERVICE, PORTAL_PATH, PORTAL_INHIBIT_INTERFACE, conn)
        iface.setTimeout(1000)
        if not iface.isValid():
            return ""
        token = "satip_" + secrets.token_hex(8)
        handle = QMetaObject.invokeMethod(
            iface,
            "Inhibit",
            Qt.ConnectionType.DirectConnection,
            Q_RETURN_ARG(QDBusObjectPath),
            Q_ARG(str, ""),
            Q_ARG("uint", PORTAL_INHIBIT_IDLE),
            Q_ARG("QVariantMap", {"reason": reason, "handle_token": token}),
        )
        return handle.path() if isinstance(handle, QDBusObjectPath) else ""

    def _start_portal_inhibit(self, bus, reason, generation):
        name = self.connection_name or f"{self.NAME}-{generation}"
        self._portal_bus = bus

        def worker():
            try:
                path = self._call_portal_inhibit(name, reason)
            except Exception:
                path = ""
            self._portal_finished.emit(generation, name, path)

        self.portal_worker = threading.Thread(target=worker, name="portal-inhibit", daemon=True)
        self.portal_worker.start()

    def _on_portal_finished(self, generation, connection_name, handle_path):
        if generation != self._generation:
            return
        self.portal_worker = None
        bus = getattr(self, "_portal_bus", None)
        self._portal_bus = None
        if not self.requested or bus is None:
            self._disconnect_name(connection_name)
            return
        if handle_path:
            self.connection = bus
            self.portal_handle = handle_path
            self.backend = "portal"
        else:
            # Portal inhibit call failed; fall back to ScreenSaver on the same bus.
            self._inhibit_screensaver(bus, self.reason, generation)

    def completed(self, watcher, bus, *, generation=None):
        if watcher is not self.pending:
            return
        if generation is not None and generation != self._generation:
            return
        stage = self.pending_stage
        self.pending = None
        self.pending_stage = None
        reply = watcher.reply()
        watcher.deleteLater()
        if not self.requested:
            self._disconnect_name(self.connection_name)
            return
        ok = reply.type() == QDBusMessage.MessageType.ReplyMessage
        if stage == "portal_probe":
            if ok:
                self._start_portal_inhibit(bus, self.reason, self._generation)
            else:
                self._inhibit_screensaver(bus, self.reason, self._generation)
            return
        if ok:
            self.connection = bus
            self.backend = "screensaver"
        else:
            self._disconnect_name(self.connection_name)
            self.retry_at = time.monotonic() + 30

    def _disconnect_name(self, name):
        if QDBusConnection is not None and name:
            QDBusConnection.disconnectFromBus(name)
        if name == self.connection_name:
            self.connection_name = None

    def release(self):
        self.requested = False
        self._generation += 1
        if self.pending is not None:
            self.pending.deleteLater()
            self.pending = None
            self.pending_stage = None
        self.portal_worker = None
        self._portal_bus = None
        handle, self.portal_handle = self.portal_handle, None
        bus, self.connection = self.connection, None
        self.backend = None
        if handle and bus is not None and QDBusConnection is not None:
            close_msg = QDBusMessage.createMethodCall(
                PORTAL_SERVICE, handle, PORTAL_REQUEST_INTERFACE, "Close"
            )
            bus.asyncCall(close_msg, 500)
        name = self.connection_name
        self.connection_name = None
        if QDBusConnection is not None and name:
            QDBusConnection.disconnectFromBus(name)


@ClassInfo({"D-Bus Interface": "org.mpris.MediaPlayer2"})
class RootAdaptor(QDBusAbstractAdaptor):
    def __init__(self, service):
        super().__init__(service)
        self.service = service

    Identity = Property(str, lambda self: "SAT-IP Desktop")
    DesktopEntry = Property(str, lambda self: "satip-desktop")
    CanQuit = Property(bool, lambda self: True)
    CanRaise = Property(bool, lambda self: True)
    CanSetFullscreen = Property(bool, lambda self: True)

    def _set_fullscreen(self, fullscreen):
        if bool(fullscreen) != self.service.window.isFullScreen():
            self.service.window.toggle_fullscreen()

    Fullscreen = Property(bool, lambda self: self.service.window.isFullScreen(), _set_fullscreen)
    HasTrackList = Property(bool, lambda self: False)
    SupportedUriSchemes = Property("QStringList", lambda self: [])
    SupportedMimeTypes = Property("QStringList", lambda self: [])

    @Slot()
    def Raise(self):
        self.service.window.bring_to_front()

    @Slot()
    def Quit(self):
        self.service.window.close()


@ClassInfo({"D-Bus Interface": PLAYER_INTERFACE})
class PlayerAdaptor(QDBusAbstractAdaptor):
    def __init__(self, service):
        super().__init__(service)
        self.service = service

    def _volume(self):
        return self.service.snapshot()["Volume"]

    def _set_volume(self, value):
        self.service.window.set_volume_fraction(value)

    PlaybackStatus = Property(str, lambda self: self.service.snapshot()["PlaybackStatus"])
    Metadata = Property("QVariantMap", lambda self: self.service.snapshot()["Metadata"])
    Volume = Property(float, _volume, _set_volume)
    Position = Property("qlonglong", lambda self: self.service.position())
    Rate = Property(float, lambda self: 1.0)
    MinimumRate = Property(float, lambda self: 1.0)
    MaximumRate = Property(float, lambda self: 1.0)
    CanGoNext = Property(bool, lambda self: self.service.snapshot()["CanGoNext"])
    CanGoPrevious = Property(bool, lambda self: self.service.snapshot()["CanGoPrevious"])
    CanPlay = Property(bool, lambda self: self.service.snapshot()["CanPlay"])
    CanPause = Property(bool, lambda self: self.service.snapshot()["CanPause"])
    CanSeek = Property(bool, lambda self: self.service.snapshot()["CanSeek"])
    CanControl = Property(bool, lambda self: True)

    @Slot()
    def Next(self):
        self.service.window.step_channel(1)

    @Slot()
    def Previous(self):
        self.service.window.step_channel(-1)

    @Slot()
    def Play(self):
        self.service.window.media_play()

    @Slot()
    def Pause(self):
        self.service.window.media_pause()

    @Slot()
    def PlayPause(self):
        self.service.window.media_play_pause()

    @Slot()
    def Stop(self):
        self.service.window.media_pause()

    @Slot("qlonglong")
    def Seek(self, offset):
        self.service.seek(offset)

    @Slot(QDBusObjectPath if QDBusConnection else object, "qlonglong")
    def SetPosition(self, track, position):
        self.service.set_position(track, position)

    @Slot(str)
    def OpenUri(self, _uri):
        pass


def track_path(channel_uuid):
    return "/org/satip_desktop/channel/" + (channel_uuid if channel_uuid.isalnum() else "none")


class MprisService(QObject):
    """GNOME media controls and media keys for the viewing window."""

    def __init__(self, window, enabled=True):
        super().__init__(window)
        self.window = window
        self.published = {}
        self.registered = False
        if QDBusConnection is None or not enabled:
            return
        RootAdaptor(self)
        PlayerAdaptor(self)
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return
        if not bus.registerObject(MPRIS_PATH, self, QDBusConnection.RegisterOption.ExportAdaptors):
            return
        if not bus.registerService(MPRIS_SERVICE):
            bus.unregisterObject(MPRIS_PATH)
            return
        self.registered = True
        self.published = self.snapshot()

    def snapshot(self):
        state = self.window.media_state()
        metadata = {"mpris:trackid": QDBusObjectPath(track_path(state["channel_uuid"])),
                    "xesam:title": state["title"] or state["channel"],
                    "xesam:artist": [state["channel"]]}
        if state["art"]:
            metadata["mpris:artUrl"] = state["art"]
        can_seek = bool(state.get("can_seek", False))
        length_us = int(state.get("length_us", 0)) if can_seek else 0
        if can_seek and length_us > 0:
            metadata["mpris:length"] = length_us
        return {"PlaybackStatus": state["status"], "Metadata": metadata, "Volume": state["volume"],
                "CanGoNext": state["can_switch"], "CanGoPrevious": state["can_switch"],
                "CanPlay": state["can_play"], "CanPause": state["can_pause"],
                "CanSeek": can_seek}

    def position(self):
        state = self.window.media_state()
        return int(state.get("position_us", 0)) if state.get("can_seek") else 0

    def seek(self, offset_us):
        state = self.window.media_state()
        if not state.get("can_seek"):
            return
        try:
            delta_seconds = float(offset_us) / 1_000_000
        except (TypeError, ValueError):
            return
        if not math.isfinite(delta_seconds) or delta_seconds == 0:
            return
        if self.window.media_seek(delta_seconds):
            length_us = int(state.get("length_us", 0))
            current_us = int(state.get("position_us", 0))
            target_us = max(0, min(length_us, current_us + int(offset_us))) if length_us > 0 else max(0, current_us + int(offset_us))
            self.emit_seeked(target_us)

    def set_position(self, track, position_us):
        state = self.window.media_state()
        if not state.get("can_seek"):
            return
        expected = track_path(state["channel_uuid"])
        actual = track.path() if hasattr(track, "path") else str(track)
        if actual != expected:
            return
        length_us = int(state.get("length_us", 0))
        if position_us < 0 or (length_us > 0 and position_us > length_us):
            return
        current_us = int(state.get("position_us", 0))
        delta_seconds = (int(position_us) - current_us) / 1_000_000
        if delta_seconds == 0:
            return
        if self.window.media_seek(delta_seconds):
            self.emit_seeked(int(position_us))

    def emit_seeked(self, position_us):
        if not self.registered or QDBusConnection is None:
            return
        signal = QDBusMessage.createSignal(MPRIS_PATH, PLAYER_INTERFACE, "Seeked")
        signal.setArguments([int(position_us)])
        QDBusConnection.sessionBus().send(signal)

    @staticmethod
    def comparable(values):
        return {key: (str(value["mpris:trackid"].path()), value.get("xesam:title"), value.get("xesam:artist"),
                      value.get("mpris:artUrl"), value.get("mpris:length"))
                if key == "Metadata" else value for key, value in values.items()}

    def refresh(self):
        if not self.registered:
            return
        current = self.snapshot()
        before, after = self.comparable(self.published), self.comparable(current)
        changed = {key: current[key] for key in current if before.get(key) != after.get(key)}
        self.published = current
        if not changed:
            return
        signal = QDBusMessage.createSignal(MPRIS_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged")
        invalidated = QDBusArgument()
        invalidated.beginArray(QMetaType(QMetaType.Type.QString))
        invalidated.endArray()
        signal.setArguments([PLAYER_INTERFACE, changed, invalidated])
        QDBusConnection.sessionBus().send(signal)

    def close(self):
        if self.registered:
            bus = QDBusConnection.sessionBus()
            bus.unregisterService(MPRIS_SERVICE)
            bus.unregisterObject(MPRIS_PATH)
            self.registered = False
