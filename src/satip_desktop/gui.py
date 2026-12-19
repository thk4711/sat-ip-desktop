"""Native viewing window for the bundled SAT-IP receiver."""
from dataclasses import replace
import threading
import time
import html

from PySide6.QtCore import Qt, QTimer, Signal, QEvent, QSize, QPoint, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QAction, QKeySequence, QGuiApplication
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QMainWindow, QMenu, QLineEdit,
                              QSlider, QVBoxLayout, QWidget, QToolButton, QGridLayout, QFrame,
                              QPushButton, QMessageBox, QDialogButtonBox, QSizePolicy,
                              QGraphicsOpacityEffect, QTabWidget, QTextBrowser)

from .config import save_preferences
from .player import Player
from .video import Video
from .epg import ProgrammeGuide, current_next, programme_text
from .desktop_services import MprisService, ScreenInhibitor
from .widgets import (ChannelList, ProgrammeLabel, Timeline, icon_button, recolor_icons,
                      set_button_icon, symbolic_icon, PROGRAMME_ROLE)


SHORTCUTS = (
    ("Playback", (("Space", "Pause or resume"), ("Page Up / Page Down", "Skip back or forward 30 seconds"),
                  ("Home", "Return to live TV"), ("↑ / ↓", "Previous or next channel"),
                  ("← / →", "Volume down or up"), ("M", "Mute"))),
    ("Window", (("F / F11", "Toggle fullscreen"), ("Esc", "Leave fullscreen"), ("F9", "Show channel list"),
                ("Ctrl+F", "Search channels"), ("Tab", "Show and focus the controls in fullscreen"),
                ("Ctrl+,", "Preferences"),
                ("Ctrl+?", "Keyboard shortcuts"), ("Ctrl+Q", "Quit"))),
)


def wayland():
    return QGuiApplication.platformName().startswith("wayland")


def application_version():
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("satip-desktop")
    except PackageNotFoundError:
        from . import __version__
        return __version__


class Fader:
    """Fade a floating widget in and out instead of popping it."""
    def __init__(self, widget, duration):
        self.widget = widget
        self.effect = QGraphicsOpacityEffect(widget)
        self.effect.setOpacity(1.0)
        self.effect.setEnabled(False)
        widget.setGraphicsEffect(self.effect)
        self.animation = QPropertyAnimation(self.effect, b"opacity", widget)
        self.animation.setDuration(duration)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.finished.connect(self.finished)
        self.hiding = False

    def run(self, end):
        self.animation.stop()
        duration = self.animation.duration()
        if duration <= 0:
            self.effect.setOpacity(end)
            self.finished()
            return
        self.effect.setEnabled(True)
        self.animation.setStartValue(self.effect.opacity())
        self.animation.setEndValue(end)
        self.animation.start()

    def fade_in(self):
        if self.widget.isVisible() and not self.hiding:
            return
        if self.widget.isHidden():
            self.effect.setOpacity(0.0)
        self.hiding = False
        self.widget.show()
        self.widget.raise_()
        self.run(1.0)

    def fade_out(self):
        if self.widget.isHidden() or self.hiding:
            return
        self.hiding = True
        self.run(0.0)

    def finished(self):
        if self.hiding:
            self.widget.hide()
            self.hiding = False
        self.effect.setOpacity(1.0)
        # A disabled effect avoids off-screen rendering of a fully opaque widget.
        self.effect.setEnabled(False)

    def stop(self):
        self.animation.stop()
        self.hiding = False
        self.effect.setOpacity(1.0)
        self.effect.setEnabled(False)


class ProgrammePopover(QFrame):
    """Now and next programmes, opened from the programme line."""
    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("popover")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QGridLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setHorizontalSpacing(16)
        layout.setVerticalSpacing(6)
        self.rows = []
        for row, heading in enumerate(("Now", "Next")):
            label = QLabel(heading)
            label.setObjectName("title")
            text = QLabel()
            text.setTextFormat(Qt.TextFormat.PlainText)
            text.setWordWrap(True)
            text.setMinimumWidth(280)
            layout.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
            layout.addWidget(text, row, 1)
            self.rows.append(text)

    def show_programmes(self, events, now, anchor):
        def describe(event):
            from datetime import datetime
            return (datetime.fromtimestamp(event["start"]).strftime("%H:%M") + "–" +
                    datetime.fromtimestamp(event["stop"]).strftime("%H:%M") + "  " + event["title"])
        current, following = current_next(events, now)
        self.rows[0].setText(describe(current) if current else "No information")
        self.rows[1].setText(describe(following) if following else "No information")
        self.adjustSize()
        point = anchor.mapToGlobal(QPoint(0, 0))
        self.move(point.x(), point.y() - self.height() - 6)
        self.show()


def repolish(widget):
    for child in (widget, *widget.findChildren(QWidget)):
        child.style().unpolish(child)
        child.style().polish(child)
        child.update()


class Stage(QWidget):
    """Video area that keeps floating overlays positioned above the video surface."""
    resized = Signal()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resized.emit()


class StatusPage(QWidget):
    """GNOME-style empty/error state: icon, title, one sentence and one action."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("statusPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 36, 36, 36)
        layout.setSpacing(12)
        layout.addStretch()
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.icon)
        layout.addSpacing(12)
        self.title = QLabel()
        self.title.setObjectName("heading")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title)
        self.description = QLabel()
        self.description.setProperty("dim", True)
        self.description.setTextFormat(Qt.TextFormat.PlainText)
        self.description.setWordWrap(True)
        self.description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.description.setFixedWidth(440)
        self.description.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.description, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(12)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(12)
        self.actions.addStretch()
        self.actions.addStretch()
        layout.addLayout(self.actions)
        layout.addStretch()
        self.set_icon("tv")

    def add_action(self, button):
        self.actions.insertWidget(self.actions.count() - 1, button)

    def set_icon(self, name):
        dim = self.palette().color(self.palette().ColorRole.PlaceholderText)
        self.icon.setPixmap(symbolic_icon(name, dim.name()).pixmap(QSize(96, 96), self.devicePixelRatioF()))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "icon_name"):
            self.set_icon(self.icon_name)

    def show_state(self, icon, title):
        self.icon_name = icon
        self.set_icon(icon)
        self.title.setText(title)


class AboutDialog(QDialog):
    """GNOME-style About window: identity, links, credits and licences."""
    LICENCES = (
        ("SAT-IP Desktop", "MIT License"),
        ("Adwaita symbolic icons", "GNOME Project · LGPL-3.0 (elected upstream option)"),
        ("Qt and PySide6", "The Qt Company and contributors · LGPL/GPL and component-specific terms; see bundled notices"),
        ("python-mpv", "jaseg and contributors · LGPL-2.1-or-later (elected upstream option)"),
        ("mpv and libmpv", "mpv developers · build-dependent LGPL/GPL; see bundled notices"),
        ("Tvheadend", "Tvheadend contributors · GPL-3.0"),
        ("FFmpeg", "FFmpeg developers · build-dependent LGPL/GPL; see bundled notices"),
        ("Cantarell font", "Dave Crossland and contributors · SIL OFL 1.1"),
        ("DejaVu Sans", "Bitstream and DejaVu contributors · Bitstream Vera / DejaVu terms"),
        ("Python, ICU, scan tables and native libraries", "Respective contributors · see bundled per-component notices"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        from .desktop_entry import icon_path
        from PySide6.QtGui import QIcon
        self.setWindowTitle("About SAT-IP Desktop")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 16)
        layout.setSpacing(6)
        icon = QLabel()
        icon.setPixmap(QIcon(str(icon_path())).pixmap(QSize(96, 96), self.devicePixelRatioF()))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon)
        name = QLabel("SAT-IP Desktop")
        name.setObjectName("heading")
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(name)
        self.version = QLabel(application_version())
        self.version.setProperty("pill", True)
        self.version.setProperty("dim", True)
        self.version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.version)
        summary = QLabel("Watch and pause free-to-air satellite TV from your SAT-IP tuner.")
        summary.setWordWrap(True)
        summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(summary)
        layout.addSpacing(6)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        credits = QTextBrowser()
        credits.setOpenExternalLinks(True)
        credits.setHtml("<p>Built with <a href='https://www.qt.io/qt-for-python'>Qt for Python</a>, "
                        "<a href='https://mpv.io'>mpv</a> and <a href='https://tvheadend.org'>Tvheadend</a>.</p>"
                        "<p>Icons from the <a href='https://gitlab.gnome.org/GNOME/adwaita-icon-theme'>"
                        "Adwaita icon theme</a> by the GNOME Project.</p>")
        self.tabs.addTab(credits, "Credits")
        licences = QTextBrowser()
        licences.setHtml("".join(f"<p><b>{html.escape(component)}</b><br>{html.escape(terms)}</p>"
                                   for component, terms in self.LICENCES) +
                         "<p>The AppImage includes licence texts in usr/share/licenses. "
                         "Release assets include LICENSES.tar.gz and both source archives. "
                         "Original MIT code does not relicense bundled dependencies.</p>")
        self.tabs.addTab(licences, "Legal")
        layout.addWidget(self.tabs, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(460, 520)


class Window(QMainWindow):
    local_ready = Signal(object, str)
    OVERLAY_TIMEOUT = 3000
    FADE_DURATION = 150
    SIDE_PANEL_WIDTH = 300

    def __init__(self, preferences, path, player=None, video_factory=Video, *, preferences_writable=True):
        super().__init__()
        self.preferences, self.path = preferences, path
        self.preferences_writable = preferences_writable
        self.password = ""
        self.shutting_down = False
        self.shutdown_complete = False
        self.render_ready = False
        self.demo_mode = False
        self.local_backend = None
        self.receiver_ready = False
        self.receiver_problem = "Open Preferences to connect your tuner."
        self.catalogue = []
        self.pending_channel = None
        self.backend_worker = None
        self.settings_dialog = None
        self.settings_interrupted = False
        self._reconnect_toast = False
        self.local_ready.connect(self.local_started, Qt.ConnectionType.QueuedConnection)
        self.player = player or Player(self)
        self.player.timeshift_enabled = preferences.timeshift_enabled
        self.player.timeshift_gib = preferences.timeshift_gib
        self.player.audio_languages = [] if preferences.all_languages else preferences.audio_languages
        self.setWindowTitle("SAT-IP Desktop")
        self.resize(preferences.width, preferences.height)
        if (preferences.x is not None and not wayland()
                and QGuiApplication.screenAt(QPoint(preferences.x + 40, preferences.y + 40)) is not None):
            self.move(preferences.x, preferences.y)
        if preferences.maximized:
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)
        central = QWidget()
        self.setCentralWidget(central)
        body = QHBoxLayout(central)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # Sidebar: searchable favourite channels with their current programme.
        self.side_panel = QWidget()
        self.side_panel.setObjectName("sidePanel")
        self.side_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.side_panel.setFixedWidth(self.SIDE_PANEL_WIDTH)
        side = QVBoxLayout(self.side_panel)
        side.setContentsMargins(6, 12, 6, 6)
        side.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search channels")
        self.search.setAccessibleName("Search channels")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(symbolic_icon("system-search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(lambda text: self.channel_selector.filter(text))
        self.search.returnPressed.connect(self.activate_search)
        side.addWidget(self.search)
        self.channel_selector = ChannelList()
        self.channel_selector.setAccessibleName("Favourite channel")
        self.channel_selector.currentIndexChanged.connect(self.select_favourite)
        side.addWidget(self.channel_selector, 1)
        self.side_panel.setVisible(False)
        body.addWidget(self.side_panel)

        main = self.main_layout = QVBoxLayout()
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        body.addLayout(main, 1)
        self.stage = Stage()
        self.stage.resized.connect(self.place_overlays)
        stage = QGridLayout(self.stage)
        stage.setContentsMargins(0, 0, 0, 0)
        self.video = video_factory(self.player, self.stage)
        self.video.installEventFilter(self)
        self.video.setMouseTracking(True)
        stage.addWidget(self.video, 0, 0)
        self.status_page = StatusPage()
        self.status_page.installEventFilter(self)
        self.status_page.setMouseTracking(True)
        stage.addWidget(self.status_page, 0, 0)
        self.status = self.status_page.description
        self.toast = QLabel(self.stage)
        self.toast.setObjectName("osd")
        self.toast.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.toast.setTextFormat(Qt.TextFormat.PlainText)
        self.toast.setWordWrap(True)
        self.toast.setMargin(12)
        self.toast.hide()
        self.toast_fader = Fader(self.toast, self.FADE_DURATION)
        self.toast_timer = QTimer(self, singleShot=True, interval=5000, timeout=self.toast_fader.fade_out)
        main.addWidget(self.stage, 1)

        # One control bar: docked below the video in a window, floating over it in fullscreen.
        self.controls = QWidget()
        self.controls.setObjectName("controlBar")
        self.controls.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.controls.installEventFilter(self)
        controls = QVBoxLayout(self.controls)
        controls.setContentsMargins(12, 8, 12, 8)
        controls.setSpacing(4)
        self.timeline_row = QWidget()
        timeline = QHBoxLayout(self.timeline_row)
        timeline.setContentsMargins(0, 0, 0, 0)
        timeline.setSpacing(12)
        self.timeline = Timeline()
        self.timeline.seek_requested.connect(lambda delta: self.player.timeshift_action("seek", delta))
        timeline.addWidget(self.timeline, 1)
        self.timeshift_label = QLabel()
        self.timeshift_label.setProperty("dim", True)
        self.timeshift_label.setTextFormat(Qt.TextFormat.PlainText)
        self.timeshift_label.setWordWrap(True)
        self.timeshift_label.setVisible(False)
        timeline.addWidget(self.timeshift_label)
        self.live_button = QPushButton("LIVE")
        self.live_button.setProperty("pill", True)
        self.live_button.setAccessibleName("Return to live TV")
        self.live_button.setToolTip("Return to live TV and clear buffered history")
        self.live_button.setCursor(Qt.CursorShape.PointingHandCursor)
        timeline.addWidget(self.live_button)
        self.timeline_row.setVisible(False)
        controls.addWidget(self.timeline_row)
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(6)
        controls.addLayout(self.toolbar)
        self.sidebar_button = icon_button("Show channel list", "sidebar-show")
        self.sidebar_button.setCheckable(True)
        self.sidebar_button.toggled.connect(self.set_sidebar_visible)
        self.guide = ProgrammeGuide(self)
        self.guide.changed.connect(self.programme_changed)
        self.guide.catalogue_changed.connect(self.refresh_channel_titles)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.channel = QLabel(preferences.connection.channel_name or "SAT-IP Desktop")
        self.channel.setObjectName("title")
        self.channel.setTextFormat(Qt.TextFormat.PlainText)
        self.channel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.programme = ProgrammeLabel()
        self.programme.setObjectName("subtitle")
        self.programme.set_programme("Programme information unavailable", "Next programme information unavailable")
        self.programme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.programme.installEventFilter(self)
        self.programme_popover = ProgrammePopover(self)
        titles.addWidget(self.channel)
        titles.addWidget(self.programme)
        self.pause_button = icon_button("Pause", "media-playback-pause")
        self.pause_button.setIconSize(QSize(20, 20))
        self.pause_button.setMinimumSize(42, 42)
        self.back_button = icon_button("Back 30 seconds", "media-seek-backward")
        self.forward_button = icon_button("Forward 30 seconds", "media-seek-forward")
        self.pause_button.clicked.connect(lambda: self.player.timeshift_action("pause"))
        self.back_button.clicked.connect(lambda: self.player.timeshift_action("seek", -30))
        self.forward_button.clicked.connect(lambda: self.player.timeshift_action("seek", 30))
        self.live_button.clicked.connect(lambda: self.player.timeshift_action("live"))
        for button in (self.pause_button, self.back_button, self.forward_button, self.live_button):
            button.setEnabled(False)
        self.retry_button = QPushButton("Retry playback")
        self.retry_button.setProperty("suggested", True)
        self.retry_button.setAccessibleName("Retry playback")
        self.retry_button.setToolTip("Try opening the selected channel again")
        self.retry_button.hide()
        self.retry_button.clicked.connect(self.play)
        self.setup_button = QPushButton("Set Up TV")
        self.setup_button.setProperty("suggested", True)
        self.setup_button.setAccessibleName("Set up your tuner")
        self.setup_button.hide()
        self.setup_button.clicked.connect(lambda: self.configure_receiver())
        self.status_page.add_action(self.retry_button)
        self.status_page.add_action(self.setup_button)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(preferences.volume)
        self.volume.setAccessibleName("Volume")
        self.volume.setFixedWidth(110)
        self.volume.setToolTip("Volume")
        self.mute = icon_button("Mute", "audio-volume-high")
        self.mute.setCheckable(True)
        self.mute.setChecked(preferences.mute)
        self.update_mute_icon()
        self.fullscreen_button = icon_button("Fullscreen", "view-fullscreen")
        self.menu_button = icon_button("Main menu", "open-menu")
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_button.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.menu = QMenu(self)
        self.receiver_button = self.add_action("Preferences", "Ctrl+,", self.configure_receiver)
        self.menu.addSeparator()
        self.add_action("Keyboard Shortcuts", "Ctrl+?", self.show_shortcuts)
        self.add_action("About SAT-IP Desktop", None, self.show_about)
        self.add_action("Quit", QKeySequence.StandardKey.Quit, self.close)
        self.menu_button.setMenu(self.menu)
        for keys, slot in (("F9", lambda: self.sidebar_button.toggle()), ("Ctrl+F", self.focus_search),
                           ("Ctrl+W", self.close)):
            action = QAction(self, shortcut=QKeySequence(keys), triggered=slot)
            self.addAction(action)
        self.toolbar.addWidget(self.sidebar_button)
        self.toolbar.addSpacing(6)
        self.toolbar.addLayout(titles, 1)
        for control in (self.back_button, self.pause_button, self.forward_button):
            self.toolbar.addWidget(control)
        self.toolbar.addStretch(1)
        for control in (self.mute, self.volume, self.fullscreen_button, self.menu_button):
            self.toolbar.addWidget(control)
        main.addWidget(self.controls)
        self.overlay_timer = QTimer(self, singleShot=True, interval=self.OVERLAY_TIMEOUT,
                                    timeout=self.hide_overlay)
        self.controls_fader = Fader(self.controls, self.FADE_DURATION)
        self.panel_animation = QPropertyAnimation(self.side_panel, b"pos", self)
        self.panel_animation.setDuration(self.FADE_DURATION + 50)
        self.panel_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.panel_animation.finished.connect(self.panel_animation_finished)
        QApplication.instance().focusChanged.connect(self.focus_changed)
        # Headless test and CI sessions must not inhibit or publish to the user's real desktop.
        services = QGuiApplication.platformName() != "offscreen"
        self.inhibitor = ScreenInhibitor(self, enabled=services)
        self.mpris = MprisService(self, enabled=services)
        self.fullscreen_button.clicked.connect(self.toggle_fullscreen)
        self.volume.valueChanged.connect(self.volume_changed)
        self.mute.toggled.connect(self.volume_changed)
        self.player.ready.connect(self.ready)
        self.player.state_changed.connect(self.state_changed)
        self.player.reconnecting.connect(self.reconnecting_changed)
        self.player.error.connect(self.show_error)
        self.player.closed.connect(self.finish_shutdown, Qt.ConnectionType.QueuedConnection)
        self.player.timeshift_changed.connect(self.timeshift_changed)
        self.player.timeshift_changed.connect(self.timeshift_feedback)
        self.volume.valueChanged.connect(self.mpris.refresh)
        self.mute.toggled.connect(self.mpris.refresh)
        self.restore_sidebar = preferences.sidebar_visible
        self.search.installEventFilter(self)
        self.channel_selector.installEventFilter(self)
        self.status_page.show_state("tv", "Getting Ready…")
        self.status.setText("Getting ready…")

    def add_action(self, text, shortcut, slot):
        action = QAction(text, self)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(lambda _checked=False: slot())
        self.menu.addAction(action)
        self.addAction(action)
        return action

    def show_shortcuts(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Keyboard Shortcuts")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(6)
        for section, rows in SHORTCUTS:
            heading = QLabel(section)
            heading.setObjectName("title")
            layout.addSpacing(6)
            layout.addWidget(heading)
            grid = QGridLayout()
            grid.setHorizontalSpacing(24)
            for row, (keys, description) in enumerate(rows):
                label = QLabel(description)
                key = QLabel(keys)
                key.setProperty("dim", True)
                grid.addWidget(label, row, 0)
                grid.addWidget(key, row, 1, Qt.AlignmentFlag.AlignRight)
            layout.addLayout(grid)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addSpacing(12)
        layout.addWidget(buttons)
        dialog.exec()

    def show_about(self):
        AboutDialog(self).exec()

    def update_mute_icon(self):
        muted = self.mute.isChecked()
        set_button_icon(self.mute, "Unmute" if muted else "Mute",
                        "audio-volume-muted" if muted else "audio-volume-high")

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.KeyPress and watched in (self.search, self.channel_selector)
                and event.key() == Qt.Key.Key_Escape and self.overlay_mode() and self.panel_open()):
            self.set_sidebar_visible(False)
            self.video.setFocus()
            return True
        if (watched is getattr(self, "programme", None) and event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton):
            self.show_programme_popover()
            return True
        if hasattr(self, "overlay_timer") and watched in (self.video, self.status_page, self.controls) and event.type() in (
                QEvent.Type.MouseMove, QEvent.Type.Enter):
            self.reveal_overlay()
        if watched is self.video:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.video.setFocus(Qt.FocusReason.MouseFocusReason)
            elif (event.type() == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton
                  and not self.shutting_down):
                self.toggle_fullscreen()
                return True
        return super().eventFilter(watched, event)

    def show_programme_popover(self):
        self.overlay_timer.stop()
        self.programme_popover.show_programmes(self.guide.events, time.time(), self.programme)

    def set_sidebar_visible(self, visible):
        if self.overlay_mode():
            self.slide_panel(visible)
        else:
            self.panel_animation.stop()
            self.side_panel.setVisible(visible)
        set_button_icon(self.sidebar_button, "Hide channel list" if visible else "Show channel list", "sidebar-show")
        if self.sidebar_button.isChecked() != visible:
            self.sidebar_button.setChecked(visible)
        if visible and self.channel_selector.currentItem() is not None:
            self.channel_selector.scrollToItem(self.channel_selector.currentItem())

    def panel_open(self):
        return self.side_panel.isVisible() and self.panel_animation.endValue() != self.panel_hidden_pos()

    def panel_hidden_pos(self):
        return QPoint(-self.SIDE_PANEL_WIDTH, 0)

    def slide_panel(self, visible):
        """In fullscreen the channel list slides in over the video from the left."""
        panel = self.side_panel
        if not visible and panel.isHidden():
            return
        if visible:
            panel.resize(self.SIDE_PANEL_WIDTH, self.stage.height())
            if panel.isHidden():
                panel.move(self.panel_hidden_pos())
                panel.show()
            panel.raise_()
        self.panel_animation.stop()
        self.panel_animation.setStartValue(panel.pos())
        self.panel_animation.setEndValue(QPoint(0, 0) if visible else self.panel_hidden_pos())
        if self.FADE_DURATION <= 0:
            panel.move(self.panel_animation.endValue())
            self.panel_animation_finished()
        else:
            self.panel_animation.start()
        if not visible and panel.isAncestorOf(self.focusWidget()):
            self.video.setFocus()

    def panel_animation_finished(self):
        if self.overlay_mode() and self.side_panel.pos().x() < 0:
            self.side_panel.hide()

    def dock_side_panel(self, overlay):
        self.panel_animation.stop()
        panel = self.side_panel
        body = self.centralWidget().layout()
        panel.hide()
        if overlay:
            body.removeWidget(panel)
            panel.setParent(self.stage)
            panel.setObjectName("overlayPanel")
        else:
            panel.setParent(None)
            panel.setObjectName("sidePanel")
            body.insertWidget(0, panel)
        repolish(panel)

    def focus_search(self):
        self.set_sidebar_visible(True)
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def activate_search(self):
        index = self.channel_selector.first_visible()
        if index >= 0:
            self.channel_selector.setCurrentIndex(index)
            self.search.clear()
            self.video.setFocus()

    def overlay_mode(self):
        return self.controls.objectName() == "osd"

    def place_overlays(self):
        width = self.stage.width()
        if self.overlay_mode():
            bar = min(width - 48, 960)
            height = self.controls.sizeHint().height()
            self.controls.setGeometry((width - bar) // 2, self.stage.height() - height - 24, bar, height)
        if self.overlay_mode() and self.side_panel.isVisible():
            self.side_panel.resize(self.SIDE_PANEL_WIDTH, self.stage.height())
        toast = min(width - 48, 520)
        self.toast.setFixedWidth(max(120, toast))
        self.toast.adjustSize()
        self.toast.move((width - self.toast.width()) // 2, 24)

    def reveal_overlay(self):
        if not self.overlay_mode() or self.shutting_down:
            return
        self.video.unsetCursor()
        self.status_page.unsetCursor()
        if self.controls.isHidden() or self.controls_fader.hiding:
            self.place_overlays()
            self.controls_fader.fade_in()
        self.overlay_timer.start()

    def hide_overlay(self):
        if not self.overlay_mode():
            return
        if (self.controls.underMouse() or self.menu.isVisible() or self.programme_popover.isVisible()
                or self.controls.isAncestorOf(self.focusWidget()) or self.player.timeshift_status.get("paused")):
            self.overlay_timer.start()
            return
        self.controls_fader.fade_out()
        if self.player.state == "playing" and not self.panel_open():
            self.video.setCursor(Qt.CursorShape.BlankCursor)
        if not self.side_panel.isAncestorOf(self.focusWidget()):
            self.video.setFocus()

    def focus_changed(self, _old, new):
        # Tabbing through the floating controls keeps them on screen.
        if new is not None and self.overlay_mode() and self.controls.isAncestorOf(new):
            self.reveal_overlay()

    def focusNextPrevChild(self, next_child):
        if (self.overlay_mode() and not self.shutting_down and self.focusWidget() is self.video
                and (self.controls.isHidden() or self.controls_fader.hiding)):
            self.reveal_overlay()
            first = next((button for button in (self.sidebar_button, self.mute) if button.isEnabled()), None)
            if first is not None:
                first.setFocus(Qt.FocusReason.TabFocusReason)
                return True
        return super().focusNextPrevChild(next_child)

    def dock_controls(self, overlay):
        self.overlay_timer.stop()
        self.controls_fader.stop()
        self.controls.setObjectName("osd" if overlay else "controlBar")
        if overlay:
            self.main_layout.removeWidget(self.controls)
            self.controls.setParent(self.stage)
            self.controls.hide()
            self.place_overlays()
        else:
            self.controls.setParent(None)
            self.main_layout.addWidget(self.controls)
            self.controls.show()
            self.video.unsetCursor()
            self.status_page.unsetCursor()
        recolor_icons(self.controls, "#ffffff" if overlay else None)
        repolish(self.controls)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "volume"):
            # GNOME-style breakpoint: narrow windows drop the volume slider.
            self.volume.setVisible(self.width() >= 640)

    def ready(self):
        self.render_ready = True
        self.player.volume(self.volume.value(), self.mute.isChecked())
        self.state_changed(self.player.state)

    @staticmethod
    def reconnect_message(attempt, total):
        return f"Reconnecting to channel (attempt {attempt} of {total})…"

    def state_changed(self, state):
        available = self.demo_mode or (self.local_backend is not None and self.receiver_ready)
        reconnecting = (state == "reconnecting"
                        or (state in ("loading", "stopping") and self.player.recovering()))
        self.retry_button.setVisible(state == "error")
        self.retry_button.setEnabled(self.render_ready and available and self.backend_worker is None and state == "error")
        self.receiver_button.setEnabled(self.backend_worker is None and (reconnecting or state not in ("stopping", "broken")))
        self.timeshift_changed(self.player.timeshift_status)
        connection = self.player.connection
        active_channel = connection.channel_uuid if connection and (state in ("loading", "playing") or reconnecting) else ""
        self.guide.select(self.local_backend if not self.demo_mode else None, active_channel)
        if reconnecting:
            attempt = self.player.recovery_attempt or 1
            total = len(self.player.RECOVERY_DELAYS)
            self.status.setText(self.reconnect_message(attempt, total))
            page = ("network-wired", "Reconnecting…")
        else:
            self.status.setText({"idle": "Choose a favourite channel to watch.",
                                 "loading": "Opening channel…", "playing": "Playing",
                                 "stopping": "Stopping…", "error": "Playback ended"}.get(state, state))
            page = {"idle": ("tv", "No Channel Playing"), "loading": ("tv", "Opening Channel…"),
                    "stopping": ("tv", "Stopping…"), "error": ("dialog-warning", "Playback Ended"),
                    "broken": ("dialog-warning", "Restart Required")}.get(state, ("tv", ""))
        if self.backend_worker is not None:
            self.status.setText("Connecting to your tuner…")
            page = ("network-wired", "Connecting…")
        elif not available:
            self.status.setText(self.receiver_problem)
            page = ("network-wired", "No Tuner Connected")
        self.status_page.show_state(*page)
        self.setup_button.setVisible(not available and self.backend_worker is None and not self.demo_mode
                                     and self.local_backend is not None and state not in ("stopping", "broken"))
        self.status_page.setVisible(state != "playing")
        if state in ("playing", "idle") and self._reconnect_toast:
            self._reconnect_toast = False
            self.toast_timer.stop()
            self.toast_fader.fade_out()
        self.update_desktop_services()
        if state != "playing":
            self.video.unsetCursor()
        if state == "idle" and self.render_ready and self.pending_channel is not None:
            QTimer.singleShot(0, self.play_pending)
        elif state in ("error", "broken"):
            self.pending_channel = None

    def set_catalogue(self, entries):
        self.catalogue = entries
        self.channel_selector.blockSignals(True)
        self.channel_selector.clear()
        for uuid, name in entries:
            self.channel_selector.addItem(name, uuid)
        index = self.channel_selector.findData(self.preferences.connection.channel_uuid)
        self.channel_selector.setCurrentIndex(max(0, index))
        self.channel_selector.blockSignals(False)
        self.sidebar_button.setEnabled(bool(entries))
        if not entries:
            self.set_sidebar_visible(False)
        elif self.restore_sidebar:
            self.restore_sidebar = False
            if self.isFullScreen():
                self.sidebar_was_visible = True
            else:
                self.set_sidebar_visible(True)
        self.guide.configure(self.local_backend, [uuid for uuid, _name in entries])
        self.refresh_channel_titles()

    def programme_changed(self, text, tooltip):
        connection = self.player.connection
        self.channel.setText(connection.channel_name
                             if connection and self.player.state in ("loading", "playing", "reconnecting")
                             else self.channel.text())
        self.setWindowTitle(f"{self.channel.text()} – SAT-IP Desktop" if self.channel.text() != "SAT-IP Desktop"
                            else "SAT-IP Desktop")
        if self.delayed():
            text = "Live programme information · " + text
            tooltip = "Live programme information · " + tooltip
        self.programme.set_programme(text, tooltip)
        self.update_desktop_services()

    def update_desktop_services(self):
        if not hasattr(self, "mpris"):
            return
        status = self.player.timeshift_status
        self.inhibitor.set_active(self.player.state == "playing" and not status.get("paused", False)
                                  and not self.shutting_down)
        self.mpris.refresh()

    def media_state(self):
        state = self.player.state
        status = self.player.timeshift_status
        connection = self.player.connection
        playing = state == "playing"
        paused = playing and status.get("paused", False)
        current, _following = current_next(self.guide.events, time.time())
        available = self.demo_mode or (self.local_backend is not None and self.receiver_ready)
        return {"channel_uuid": connection.channel_uuid if connection and state in ("loading", "playing", "reconnecting") else "",
                "channel": self.channel.text(), "title": current["title"] if current else "", "art": "",
                "status": "Paused" if paused else "Playing" if playing else "Stopped",
                "volume": 0.0 if self.mute.isChecked() else self.volume.value() / 100,
                "can_switch": len(self.catalogue) > 1 and not self.shutting_down,
                "can_play": not self.shutting_down and (paused or (state == "error" and available)),
                "can_pause": playing and not paused and status.get("available", False)}

    def step_channel(self, direction):
        if self.catalogue and not self.shutting_down:
            self.channel_selector.setCurrentIndex((self.channel_selector.currentIndex() + direction)
                                                  % len(self.catalogue))
            self.reveal_overlay()

    def media_play(self):
        if self.player.state == "playing" and self.player.timeshift_status.get("paused"):
            self.player.timeshift_action("pause")
        elif self.player.state == "error" and self.retry_button.isEnabled():
            self.play()

    def media_pause(self):
        status = self.player.timeshift_status
        if self.player.state == "playing" and status.get("available") and not status.get("paused"):
            self.player.timeshift_action("pause")

    def media_play_pause(self):
        if self.player.state == "playing" and self.player.timeshift_status.get("available"):
            self.player.timeshift_action("pause")
        else:
            self.media_play()

    def set_volume_fraction(self, value):
        if self.shutting_down:
            return
        self.volume.setValue(round(max(0.0, min(1.0, float(value))) * 100))
        if value > 0 and self.mute.isChecked():
            self.mute.setChecked(False)

    def bring_to_front(self):
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def delayed(self):
        status = self.player.timeshift_status
        return status.get("enabled") and (status.get("paused") or status.get("behind_live_seconds", 0) > 5)

    def timeshift_changed(self, status):
        playing = self.player.state == "playing"
        self.pause_button.setEnabled(playing and status.get("available", False))
        active = playing and status.get("enabled", False)
        for button in (self.back_button, self.forward_button, self.live_button):
            button.setEnabled(active)
        paused = status.get("paused", False)
        set_button_icon(self.pause_button, "Resume" if paused else "Pause",
                        "media-playback-start" if paused else "media-playback-pause")
        problem = status.get("problem", "")
        preparing = status.get("preparing", False)
        self.timeshift_label.setVisible(active or preparing or bool(playing and problem))
        delay = round(status.get("behind_live_seconds", 0))
        history = round(status.get("available_seconds", 0))
        self.timeline_row.setVisible(active or preparing or bool(playing and problem))
        self.timeline.setVisible(active)
        self.live_button.setVisible(active)
        self.timeline.set_position(history, delay)
        at_live = active and not paused and delay <= 5
        self.live_button.setProperty("live", at_live)
        self.live_button.style().unpolish(self.live_button)
        self.live_button.style().polish(self.live_button)
        if active:
            behind = f"{delay // 60}:{delay % 60:02d} behind live" if delay > 5 else "Live"
            text = f"Paused · {behind}" if paused else behind
            if status.get("warning"):
                expiry = status.get("position_expires_seconds")
                text += " · " + status["warning"] + (f" ({expiry}s)" if expiry is not None else "")
            self.timeshift_label.setText(text)
            self.timeshift_label.setToolTip(f"{history // 60}:{history % 60:02d} buffered")
        elif preparing:
            self.timeshift_label.setText("Preparing time shifting…")
        elif problem:
            self.timeshift_label.setText(problem)
            self.timeshift_label.setWordWrap(True)
        if not status.get("available"):
            self.pause_button.setToolTip(problem or "Preparing time shifting…")
        if hasattr(self, "guide"):
            self.programme_changed(*programme_text(self.guide.events, time.time()))

    def timeshift_feedback(self, status):
        # Time-shift feedback uses the floating controls; pausing keeps them visible.
        if self.player.state == "playing" and (status.get("reveal") or status.get("paused")):
            self.reveal_overlay()

    def configure_timeshift(self):
        self.configure_receiver(timeshift=True)

    def save_timeshift(self, enabled, budget):
        if not self.preferences_writable and not self.demo_mode:
            self.show_error("Preferences cannot be saved: close the app and repair or move the malformed preferences file.")
            return False
        preferences = replace(self.preferences, timeshift_enabled=enabled, timeshift_gib=budget)
        if not self.demo_mode:
            try:
                save_preferences(self.path, preferences)
            except (OSError, ValueError):
                return False
        self.preferences = preferences
        self.player.timeshift_enabled = enabled
        self.player.timeshift_gib = budget
        return True

    def save_languages(self, all_languages, languages):
        if not self.preferences_writable:
            self.show_error("Preferences cannot be saved: close the app and repair or move the malformed preferences file.")
            return False
        preferences = replace(self.preferences, all_languages=all_languages, audio_languages=languages)
        try:
            save_preferences(self.path, preferences)
        except (OSError, ValueError):
            return False
        self.preferences = preferences
        self.player.audio_languages = [] if all_languages else languages
        return True

    def refresh_channel_titles(self):
        if not hasattr(self, "channel_selector"):
            return
        now = time.time()
        self.channel_selector.blockSignals(True)
        for i, (uuid, name) in enumerate(self.catalogue):
            current, _following = current_next(self.guide.for_channel(uuid), now)
            text = f"{name} — {current['title']}" if current else name
            self.channel_selector.setItemData(i, current["title"] if current else "", PROGRAMME_ROLE)
            tooltip = "<qt>" + html.escape(text) + "</qt>"
            if self.channel_selector.itemData(i, Qt.ItemDataRole.ToolTipRole) != tooltip:
                self.channel_selector.setItemData(i, tooltip, Qt.ItemDataRole.ToolTipRole)
        self.channel_selector.blockSignals(False)
        self.channel_selector.viewport().update()
        self.channel_selector.filter(self.search.text())

    def restore_receiver(self):
        import json
        def restore():
            try:
                from .receiver import Receiver
                from .resources import appdir
                receiver = Receiver(self.local_backend, appdir() / "usr/share/dvb/dvb-s")
                saved = receiver.selection()
                result = receiver.connect(saved.get("url", ""), self.backend_cancelled, lambda _: None, rediscover=True)
                tuners = dict(result["tuners"])
                frontend = saved.get("frontend")
                if not tuners or (frontend and frontend not in tuners):
                    raise ValueError("Your tuner is unavailable. Check its power and network connection, then open Preferences to retry.")
                if frontend:
                    receiver.remember(frontend, tuners[frontend], saved.get("position", 1))
                path = self.local_backend.directory / "channels.json"
                entries = json.loads(path.read_text()).get("channels", [])
                receiver.enable_epg([uuid for uuid, _name in entries])
                self.local_ready.emit(entries, "")
            except Exception as error:
                self.local_ready.emit([], str(error) if isinstance(error, ValueError) else
                                      "Could not connect to your tuner. Open Preferences to retry.")
        self.backend_cancelled = threading.Event()
        self.receiver_ready = False
        self.receiver_button.setEnabled(False)
        self.retry_button.setEnabled(False)
        self.status.setText("Connecting to your tuner…")
        self.backend_worker = threading.Thread(target=restore, name="receiver-start", daemon=True)
        self.backend_worker.start()

    def local_started(self, entries, error):
        self.backend_worker.join()
        self.backend_worker = None
        if self.shutting_down:
            return
        self.receiver_button.setEnabled(True)
        if error:
            self.receiver_problem = error
            self.state_changed(self.player.state)
            self.show_error(error)
            return
        self.receiver_ready = True
        self.set_catalogue(entries)
        if entries:
            uuid, name = entries[self.channel_selector.currentIndex()]
            connection, self.password = self.local_backend.playback(uuid, name)
            self.preferences = replace(self.preferences, connection=connection)
            self.channel.setText(name)
            self.pending_channel = connection
            self.state_changed(self.player.state)

    def select_favourite(self, index):
        if index < 0 or index >= len(self.catalogue) or self.local_backend is None or not self.receiver_ready:
            return
        uuid, name = self.catalogue[index]
        connection, self.password = self.local_backend.playback(uuid, name)
        self.preferences = replace(self.preferences, connection=connection)
        self.channel.setText(name)
        self.pending_channel = connection
        if self.player.state in ("loading", "playing"):
            self.player.stop()
        elif self.player.state == "reconnecting":
            self.player.cancel_recovery()
            self.play_pending()
        elif self.player.state == "stopping":
            self.player.cancel_recovery()
        elif self.player.state in ("idle", "error"):
            self.play_pending()

    def play_pending(self):
        if (not self.shutting_down and self.settings_dialog is None and self.render_ready
                and self.pending_channel is not None and self.player.state in ("idle", "error")):
            connection, self.pending_channel = self.pending_channel, None
            self.player.play(connection, self.password)

    def configure_receiver(self, *, timeshift=False):
        if self.settings_dialog is not None:
            return
        if self.local_backend is None and not self.demo_mode:
            self.show_error("The bundled TV backend is unavailable. Use the AppImage to set up TV.")
            return
        if self.player.recovering():
            self.player.cancel_recovery(to_error=True)
        from .receiver_gui import ReceiverDialog, LocalSettingsDialog
        from .resources import appdir
        try:
            if self.demo_mode:
                dialog = LocalSettingsDialog(self.preferences, self.save_timeshift, self)
            else:
                dialog = ReceiverDialog(self.local_backend, appdir() / "usr/share/dvb/dvb-s", self,
                                        source_ready=self.receiver_ready, before_change=self.interrupt_for_settings,
                                        preferences=self.preferences, save_timeshift=self.save_timeshift,
                                        save_languages=self.save_languages,
                                        first_run=not timeshift and not (self.local_backend.directory / "channels.json").exists())
            if timeshift:
                dialog.show_page("timeshift")
            self.settings_dialog = dialog
            self.settings_interrupted = False
            accepted = dialog.exec() == QDialog.DialogCode.Accepted and not self.demo_mode and bool(dialog.selected)
            self.settings_dialog = None
            if self.shutting_down:
                return
            if accepted:
                self.receiver_ready = True
                current = self.player.connection
                self.set_catalogue(dialog.selected)
                uuid = self.channel_selector.currentData()
                if (not self.settings_interrupted and current and current.channel_uuid == uuid
                        and self.player.state in ("loading", "playing")):
                    # Favourite ordering/metadata does not require a reader or tuner reload.
                    name = self.catalogue[self.channel_selector.currentIndex()][1]
                    self.player.connection = replace(current, channel_name=name)
                    self.preferences = replace(self.preferences, connection=self.player.connection)
                    self.guide.publish()
                else:
                    self.select_favourite(self.channel_selector.currentIndex())
            elif self.settings_interrupted and self.catalogue:
                if dialog.source_ready:
                    self.select_favourite(self.channel_selector.currentIndex())
                else:
                    self.receiver_ready = False
                    self.show_error("TV setup could not apply the tuner settings. Open Preferences to retry.")
            else:
                self.play_pending()
        except (OSError, ValueError):
            self.show_error("Could not open Preferences. Check that your settings folder is readable and try again.")
        finally:
            self.settings_dialog = None

    def interrupt_for_settings(self, reason, completed):
        if self.shutting_down or self.player.state in ("broken", "stopping"):
            completed(False)
            return
        if self.player.state == "reconnecting":
            self.player.cancel_recovery()
            completed(True)
            return
        if self.player.state in ("idle", "error"):
            completed(True)
            return
        answer = QMessageBox.question(self.settings_dialog or self, "Interrupt TV?",
                                      reason + " This stops TV and discards buffered history. "
                                      "TV resumes live when you close Preferences. Continue?",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            completed(False)
            return
        self.settings_interrupted = True
        self.pending_channel = None
        def stopped(state):
            if state in ("idle", "error", "broken"):
                self.player.state_changed.disconnect(stopped)
                completed(state == "idle" and not self.shutting_down)
        self.player.state_changed.connect(stopped)
        self.player.stop()

    def show_toast(self, message):
        self.toast.setText(message)
        self.place_overlays()
        self.toast_fader.fade_in()
        self.toast.raise_()
        self.toast_timer.start()

    def reconnecting_changed(self, attempt, total):
        message = self.reconnect_message(attempt, total)
        self.status.setText(message)
        self._reconnect_toast = True
        self.show_toast(message)

    def show_error(self, message):
        self._reconnect_toast = False
        self.status.setText(message)
        # Failures remain visible over video and in fullscreen, like a GNOME toast.
        self.show_toast(message)

    def play(self):
        if not self.demo_mode and (self.local_backend is None or not self.receiver_ready):
            self.configure_receiver()
            return
        try:
            self.preferences.connection.validate()
        except ValueError:
            if self.local_backend:
                self.configure_receiver()
            else:
                self.show_error("The bundled TV backend is unavailable. Use the AppImage to watch TV.")
            return
        self.player.play(self.preferences.connection, self.password)
        self.video.setFocus()

    def volume_changed(self, _value=None):
        self.update_mute_icon()
        self.preferences = replace(self.preferences, volume=self.volume.value(), mute=self.mute.isChecked())
        self.player.volume(self.preferences.volume, self.preferences.mute)
        if self.player.state == "playing":
            self.reveal_overlay()

    def toggle_fullscreen(self):
        fullscreen = not self.isFullScreen()
        if fullscreen:
            self.remember_window()
            self.was_maximized = self.isMaximized()
            self.sidebar_was_visible = self.side_panel.isVisible()
            self.showFullScreen()
        elif getattr(self, "was_maximized", False):
            self.showMaximized()
        else:
            self.showNormal()
        set_button_icon(self.fullscreen_button, "Leave fullscreen" if fullscreen else "Fullscreen",
                        "view-restore" if fullscreen else "view-fullscreen")
        self.dock_side_panel(fullscreen)
        self.dock_controls(fullscreen)
        self.set_sidebar_visible(not fullscreen and getattr(self, "sidebar_was_visible", False))
        self.video.setFocus()
        self.mpris.refresh()

    def remember_window(self):
        if self.isFullScreen():
            return  # Captured when entering fullscreen.
        maximized = self.isMaximized()
        geometry = self.normalGeometry() if maximized and self.normalGeometry().isValid() else self.geometry()
        values = {"width": max(480, min(7680, geometry.width())),
                  "height": max(320, min(4320, geometry.height())), "maximized": maximized}
        if not maximized and not wayland():
            # Wayland clients cannot read or restore their window position.
            values.update(x=max(-32768, min(32767, self.x())), y=max(-32768, min(32767, self.y())))
        self.preferences = replace(self.preferences, **values)

    def keyPressEvent(self, event):
        # Text fields, sliders and dialogs keep their own native key handling.
        if (self.focusWidget() is not self.video or not self.isActiveWindow()
                or event.modifiers() != Qt.KeyboardModifier.NoModifier):
            super().keyPressEvent(event)
            return
        key = event.key()
        if key in (Qt.Key.Key_F, Qt.Key.Key_F11):
            if not event.isAutoRepeat():
                self.toggle_fullscreen()
        elif key == Qt.Key.Key_Escape:
            if self.overlay_mode() and self.panel_open():
                self.set_sidebar_visible(False)
            elif self.isFullScreen():
                self.toggle_fullscreen()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.volume.setValue(self.volume.value() + (5 if key == Qt.Key.Key_Right else -5))
        elif key in (Qt.Key.Key_Space, Qt.Key.Key_Pause, Qt.Key.Key_MediaTogglePlayPause):
            if not event.isAutoRepeat():
                self.player.timeshift_action("pause")
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            self.player.timeshift_action("seek", -30 if key == Qt.Key.Key_PageUp else 30)
        elif key == Qt.Key.Key_Home:
            if not event.isAutoRepeat():
                self.player.timeshift_action("live")
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.catalogue:
            self.step_channel(1 if key == Qt.Key.Key_Down else -1)
        elif key == Qt.Key.Key_M:
            if not event.isAutoRepeat():
                self.mute.setChecked(not self.mute.isChecked())
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def closeEvent(self, event):
        if self.shutdown_complete:
            event.accept()
            return
        event.ignore()
        if self.shutting_down:
            return
        self.shutting_down = True
        self.guide.close()
        if self.backend_worker is not None:
            self.backend_cancelled.set()
        self.pending_channel = None
        self.remember_window()
        sidebar = getattr(self, "sidebar_was_visible", False) if self.isFullScreen() else self.side_panel.isVisible()
        self.preferences = replace(self.preferences, sidebar_visible=sidebar)
        self.inhibitor.set_active(False)
        self.mpris.close()
        if self.preferences_writable and self.preferences.connection.channel_uuid and not self.demo_mode:
            try:
                save_preferences(self.path, self.preferences)
            except (OSError, ValueError):
                self.show_error("Cannot save preferences during exit")
        self.password = ""
        self.controls.setEnabled(False)
        self.side_panel.setEnabled(False)
        self.show_error("Closing TV…")
        self.video.shutdown()
        self.player.shutdown()

    def finish_shutdown(self):
        self.shutdown_complete = True
        QTimer.singleShot(0, self.close)
