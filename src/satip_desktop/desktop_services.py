"""Optional session-bus integration: screen-blank inhibition and MPRIS media controls."""
import time

from PySide6.QtCore import QObject, Property, Slot, ClassInfo, QMetaType

try:
    from PySide6.QtDBus import (QDBusAbstractAdaptor, QDBusArgument, QDBusConnection,
                                QDBusMessage, QDBusObjectPath, QDBusPendingCallWatcher)
except ImportError:  # QtDBus is optional outside the AppImage.
    QDBusConnection = None
    QDBusAbstractAdaptor = QObject


MPRIS_PATH = "/org/mpris/MediaPlayer2"
MPRIS_SERVICE = "org.mpris.MediaPlayer2.satip_desktop"
PLAYER_INTERFACE = "org.mpris.MediaPlayer2.Player"


class ScreenInhibitor(QObject):
    """Keep the screen awake while TV plays.

    PySide6 cannot marshal the uint32 flags of org.freedesktop.portal.Inhibit, so
    this uses org.freedesktop.ScreenSaver on a private bus connection. Closing that
    connection releases the inhibition, also if the uint32 cookie cannot be sent back.
    """
    NAME = "satip-desktop-inhibit"

    def __init__(self, parent=None, enabled=True):
        super().__init__(parent)
        self.enabled = enabled
        self.connection = None
        self.pending = None
        self.requested = False
        self.retry_at = 0.0

    @property
    def active(self):
        return self.connection is not None

    def set_active(self, active, reason="Watching TV"):
        self.requested = active
        if active and self.connection is None and self.pending is None and time.monotonic() >= self.retry_at:
            self.inhibit(reason)
        elif not active and (self.connection is not None or self.pending is not None):
            self.release()

    def inhibit(self, reason):
        if QDBusConnection is None or not self.enabled:
            return False
        bus = QDBusConnection.connectToBus(QDBusConnection.BusType.SessionBus, self.NAME)
        if not bus.isConnected():
            QDBusConnection.disconnectFromBus(self.NAME)
            self.retry_at = time.monotonic() + 30
            return False
        message = QDBusMessage.createMethodCall("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver",
                                                "org.freedesktop.ScreenSaver", "Inhibit")
        message.setArguments(["satip-desktop", reason])
        watcher = QDBusPendingCallWatcher(bus.asyncCall(message, 1000), self)
        self.pending = watcher
        watcher.finished.connect(lambda _call: self.completed(watcher, bus))
        return True

    def completed(self, watcher, bus):
        if watcher is not self.pending:
            return
        self.pending = None
        reply = watcher.reply()
        watcher.deleteLater()
        if self.requested and reply.type() == QDBusMessage.MessageType.ReplyMessage:
            self.connection = bus
        else:
            QDBusConnection.disconnectFromBus(self.NAME)
            self.retry_at = time.monotonic() + 30

    def release(self):
        self.requested = False
        if self.pending is not None:
            self.pending.deleteLater()
            self.pending = None
        self.connection = None
        if QDBusConnection is not None:
            QDBusConnection.disconnectFromBus(self.NAME)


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
    Position = Property("qlonglong", lambda self: 0)
    Rate = Property(float, lambda self: 1.0)
    MinimumRate = Property(float, lambda self: 1.0)
    MaximumRate = Property(float, lambda self: 1.0)
    CanGoNext = Property(bool, lambda self: self.service.snapshot()["CanGoNext"])
    CanGoPrevious = Property(bool, lambda self: self.service.snapshot()["CanGoPrevious"])
    CanPlay = Property(bool, lambda self: self.service.snapshot()["CanPlay"])
    CanPause = Property(bool, lambda self: self.service.snapshot()["CanPause"])
    CanSeek = Property(bool, lambda self: False)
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
    def Seek(self, _offset):
        pass

    @Slot(QDBusObjectPath if QDBusConnection else object, "qlonglong")
    def SetPosition(self, _track, _position):
        pass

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
        return {"PlaybackStatus": state["status"], "Metadata": metadata, "Volume": state["volume"],
                "CanGoNext": state["can_switch"], "CanGoPrevious": state["can_switch"],
                "CanPlay": state["can_play"], "CanPause": state["can_pause"]}

    @staticmethod
    def comparable(values):
        return {key: (str(value["mpris:trackid"].path()), value.get("xesam:title"), value.get("xesam:artist"),
                      value.get("mpris:artUrl"))
                if key == "Metadata" else value for key, value in values.items()}

    def refresh(self):
        if not self.registered:
            return
        current = self.snapshot()
        before, after = self.comparable(self.published), self.comparable(current)
        changed = {key: current[key] for key in current if before.get(key) != after[key]}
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
