"""Native viewing window for the bundled SAT-IP receiver."""
from dataclasses import replace
import html
import math
import threading
import time

from PySide6.QtCore import QCoreApplication, Qt, QTimer, Signal, QEvent, QPoint, QSize, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QAction, QActionGroup, QKeySequence, QGuiApplication
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QMainWindow, QMenu, QLineEdit,
                              QSlider, QVBoxLayout, QWidget, QToolButton, QGridLayout,
                              QPushButton, QMessageBox, QSizePolicy)

from .config import save_preferences
from .dialogs import (
    AboutDialog,
    Fader,
    ProgrammePopover,
    ShortcutsDialog,
    StatusPage,
    StreamInfoOverlay,
)
from .playback import format_audio_track, format_subtitle_track
from .player import Player
from .video import Video
from .epg import ProgrammeGuide, current_next, programme_text
from .logos import LogoStore
from .desktop_services import MprisService, ScreenInhibitor
from .widgets import (ChannelList, ProgrammeLabel, Timeline, icon_button, recolor_icons,
                      set_button_icon, symbolic_icon, PROGRAMME_ROLE)


def wayland():
    return QGuiApplication.platformName().startswith("wayland")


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


class Window(QMainWindow):
    local_ready = Signal(object, str)
    stream_info_ready = Signal(object, object)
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
        self.receiver_problem = self.tr("Open Preferences to connect your tuner.")
        self.catalogue = []
        self.logo_store = LogoStore()
        self.channel_service_refs = {}
        self.pending_channel = None
        self.backend_worker = None
        self.settings_dialog = None
        self.guide_dialog = None
        self.settings_interrupted = False
        self._reconnect_toast = False
        self.previous_channel_uuid = None
        self._current_channel_uuid = None
        self.zap_digits = ""
        self._info_worker = None
        self.local_ready.connect(self.local_started, Qt.ConnectionType.QueuedConnection)
        self.stream_info_ready.connect(self._apply_stream_info, Qt.ConnectionType.QueuedConnection)
        self.player = player or Player(self)
        self.player.timeshift_enabled = preferences.timeshift_enabled
        self.player.timeshift_gib = preferences.timeshift_gib
        self.player.audio_languages = [] if preferences.all_languages else preferences.audio_languages
        self.player.prefer_surround = preferences.prefer_surround
        self.player.include_accessibility_audio = preferences.include_accessibility_audio
        self.player.hardware_decoding = preferences.hardware_decoding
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
        self.search.setPlaceholderText(self.tr("Search channels"))
        self.search.setAccessibleName(self.tr("Search channels"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(symbolic_icon("system-search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(lambda text: self.channel_selector.filter(text))
        self.search.returnPressed.connect(self.activate_search)
        side.addWidget(self.search)
        self.channel_selector = ChannelList()
        self.channel_selector.set_logo_store(self.logo_store)
        self.channel_selector.setAccessibleName(self.tr("Favourite channel"))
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
        self.zap_osd = QLabel(self.stage)
        self.zap_osd.setObjectName("osd")
        self.zap_osd.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.zap_osd.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.zap_osd.setTextFormat(Qt.TextFormat.PlainText)
        self.zap_osd.setMargin(12)
        self.zap_osd.hide()
        self.zap_timer = QTimer(self, singleShot=True, interval=1200, timeout=self.commit_zap)
        self.stream_info = StreamInfoOverlay(self.stage)
        self.info_timer = QTimer(self, interval=1500, timeout=self.refresh_stream_info)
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
        self.live_button = QPushButton(self.tr("LIVE"))
        self.live_button.setProperty("pill", True)
        self.live_button.setAccessibleName(self.tr("Return to live TV"))
        self.live_button.setToolTip(self.tr("Return to live TV and clear buffered history"))
        self.live_button.setCursor(Qt.CursorShape.PointingHandCursor)
        timeline.addWidget(self.live_button)
        self.timeline_row.setVisible(False)
        controls.addWidget(self.timeline_row)
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(6)
        controls.addLayout(self.toolbar)
        self.sidebar_button = icon_button(self.tr("Show channel list"), "sidebar-show")
        self.sidebar_button.setCheckable(True)
        self.sidebar_button.toggled.connect(self.set_sidebar_visible)
        self.guide_button = icon_button(self.tr("TV Guide"), "view-list")
        self.guide_button.setToolTip(self.tr("Show TV Guide (G)"))
        self.guide_button.setEnabled(False)
        self.guide_button.clicked.connect(self.toggle_guide)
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
        self.programme.set_programme(
            QCoreApplication.translate("epg", "Programme information unavailable"),
            QCoreApplication.translate("epg", "Next programme information unavailable"),
        )
        self.programme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.programme.installEventFilter(self)
        self.programme_popover = ProgrammePopover(self)
        self.programme_popover.guide_requested.connect(self.show_guide)
        titles.addWidget(self.channel)
        titles.addWidget(self.programme)
        self.pause_button = icon_button(self.tr("Pause"), "media-playback-pause")
        self.pause_button.setIconSize(QSize(20, 20))
        self.pause_button.setMinimumSize(42, 42)
        self.back_button = icon_button(self.tr("Back 30 seconds"), "media-seek-backward")
        self.forward_button = icon_button(self.tr("Forward 30 seconds"), "media-seek-forward")
        self.pause_button.clicked.connect(lambda: self.player.timeshift_action("pause"))
        self.back_button.clicked.connect(lambda: self.player.timeshift_action("seek", -30))
        self.forward_button.clicked.connect(lambda: self.player.timeshift_action("seek", 30))
        self.live_button.clicked.connect(lambda: self.player.timeshift_action("live"))
        for button in (self.pause_button, self.back_button, self.forward_button, self.live_button):
            button.setEnabled(False)
        self.retry_button = QPushButton(self.tr("Retry playback"))
        self.retry_button.setProperty("suggested", True)
        self.retry_button.setAccessibleName(self.tr("Retry playback"))
        self.retry_button.setToolTip(self.tr("Try opening the selected channel again"))
        self.retry_button.hide()
        self.retry_button.clicked.connect(self.play)
        self.setup_button = QPushButton(self.tr("Set Up TV"))
        self.setup_button.setProperty("suggested", True)
        self.setup_button.setAccessibleName(self.tr("Set up your tuner"))
        self.setup_button.hide()
        self.setup_button.clicked.connect(lambda: self.configure_receiver())
        self.status_page.add_action(self.retry_button)
        self.status_page.add_action(self.setup_button)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(preferences.volume)
        self.volume.setAccessibleName(self.tr("Volume"))
        self.volume.setFixedWidth(110)
        self.volume.setToolTip(self.tr("Volume"))
        self.tracks_button = QToolButton()
        self.tracks_button.setText(self.tr("Tracks"))
        self.tracks_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.tracks_button.setAccessibleName(self.tr("Audio and subtitles"))
        self.tracks_button.setToolTip(self.tr("Switch audio tracks and subtitles"))
        self.tracks_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.tracks_button.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.tracks_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tracks_button.setEnabled(False)
        self.tracks_menu = QMenu(self)
        self.tracks_button.setMenu(self.tracks_menu)
        self.mute = icon_button(self.tr("Mute"), "audio-volume-high")
        self.mute.setCheckable(True)
        self.mute.setChecked(preferences.mute)
        self.update_mute_icon()
        self.fullscreen_button = icon_button(self.tr("Fullscreen"), "view-fullscreen")
        self.menu_button = icon_button(self.tr("Main menu"), "open-menu")
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_button.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.menu = QMenu(self)
        self.guide_action = self.add_action(self.tr("TV Guide"), None, self.toggle_guide)
        self.info_action = self.add_action(self.tr("Stream Info"), None, self.toggle_stream_info)
        self.receiver_button = self.add_action(self.tr("Preferences"), "Ctrl+,", self.configure_receiver)
        self.menu.addSeparator()
        self.add_action(self.tr("Keyboard Shortcuts"), "Ctrl+?", self.show_shortcuts)
        self.add_action(self.tr("About SAT-IP Desktop"), None, self.show_about)
        self.add_action(self.tr("Quit"), QKeySequence.StandardKey.Quit, self.close)
        self.menu_button.setMenu(self.menu)
        for keys, slot in (("F9", lambda: self.sidebar_button.toggle()), ("Ctrl+F", self.focus_search),
                           ("Ctrl+W", self.close)):
            action = QAction(self, shortcut=QKeySequence(keys), triggered=slot)
            self.addAction(action)
        for key, direction in ((Qt.Key.Key_MediaNext, 1), (Qt.Key.Key_MediaPrevious, -1)):
            action = QAction(self, shortcut=QKeySequence(key))
            action.setAutoRepeat(False)
            action.triggered.connect(lambda _checked=False, step=direction: self.step_channel(step))
            self.addAction(action)
        self.toolbar.addWidget(self.sidebar_button)
        self.toolbar.addWidget(self.guide_button)
        self.toolbar.addSpacing(6)
        self.toolbar.addLayout(titles, 1)
        for control in (self.back_button, self.pause_button, self.forward_button):
            self.toolbar.addWidget(control)
        self.toolbar.addStretch(1)
        for control in (self.tracks_button, self.mute, self.volume, self.fullscreen_button, self.menu_button):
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
        self.player.notice.connect(self.show_toast)
        self.player.tracks_changed.connect(self.tracks_changed)
        self.player.closed.connect(self.finish_shutdown, Qt.ConnectionType.QueuedConnection)
        self.player.timeshift_changed.connect(self.timeshift_changed)
        self.player.timeshift_changed.connect(self.timeshift_feedback)
        self.volume.valueChanged.connect(self.mpris.refresh)
        self.mute.toggled.connect(self.mpris.refresh)
        self.restore_sidebar = preferences.sidebar_visible
        self.search.installEventFilter(self)
        self.channel_selector.installEventFilter(self)
        self.status_page.show_state("tv", self.tr("Getting Ready…"), "")

    def add_action(self, text, shortcut, slot):
        action = QAction(text, self)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(lambda _checked=False: slot())
        self.menu.addAction(action)
        self.addAction(action)
        return action

    def show_shortcuts(self):
        ShortcutsDialog(self).exec()

    def show_about(self):
        AboutDialog(self).exec()

    def update_mute_icon(self):
        muted = self.mute.isChecked()
        set_button_icon(self.mute, self.tr("Unmute") if muted else self.tr("Mute"),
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

    def _active_channel_uuid(self):
        connection = self.player.connection
        if connection and self.player.state in ("loading", "playing", "reconnecting"):
            return connection.channel_uuid
        return self.channel_selector.currentData() or ""

    def show_guide(self):
        if self.shutting_down:
            return
        if self.guide_dialog is None:
            from .guide_dialog import GuideDialog
            self.guide_dialog = GuideDialog(
                self.guide,
                self.catalogue,
                self._active_channel_uuid(),
                self,
                logo_store=self.logo_store,
                service_refs=self.channel_service_refs,
            )
            self.guide_dialog.tune_requested.connect(self.tune_channel)
        active = self._active_channel_uuid()
        self.guide_dialog.set_catalogue(self.catalogue, active, service_refs=self.channel_service_refs)
        self.guide_dialog.open_for_channel(active)

    def toggle_guide(self):
        if self.guide_dialog is not None and self.guide_dialog.isVisible():
            self.guide_dialog.close()
            self.video.setFocus()
        else:
            self.show_guide()

    def tune_channel(self, channel_uuid):
        if self.shutting_down:
            return
        index = self.channel_selector.findData(channel_uuid)
        if index < 0:
            return
        if index == self.channel_selector.currentIndex():
            if self.player.state in ("idle", "error"):
                self.select_favourite(index)
        else:
            self.channel_selector.setCurrentIndex(index)
        if self.guide_dialog is not None:
            self.guide_dialog.set_active_channel(channel_uuid)

    def set_sidebar_visible(self, visible):
        if self.overlay_mode():
            self.slide_panel(visible)
        else:
            self.panel_animation.stop()
            self.side_panel.setVisible(visible)
        set_button_icon(self.sidebar_button, self.tr("Hide channel list") if visible else self.tr("Show channel list"), "sidebar-show")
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
        if hasattr(self, "zap_osd") and self.zap_osd.isVisible():
            self.zap_osd.adjustSize()
            self.zap_osd.move(max(24, width - self.zap_osd.width() - 24), 24)
        if hasattr(self, "stream_info") and self.stream_info.isVisible():
            self.stream_info.adjustSize()
            self.stream_info.move(24, 24)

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
        if (self.controls.underMouse() or self.menu.isVisible() or self.tracks_menu.isVisible()
                or self.programme_popover.isVisible()
                or (self.guide_dialog is not None and self.guide_dialog.isVisible())
                or (self.settings_dialog is not None and self.settings_dialog.isVisible())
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
        return QCoreApplication.translate(
            "Window", "Reconnecting to channel (attempt {attempt} of {total})…"
        ).format(attempt=attempt, total=total)

    def state_changed(self, state):
        available = self.demo_mode or (self.local_backend is not None and self.receiver_ready)
        reconnecting = (state == "reconnecting"
                        or (state in ("loading", "stopping") and self.player.recovering()))
        if hasattr(self, "tracks_button"):
            self.tracks_button.setEnabled(state == "playing" and bool(self.player.available_audio_tracks))
        self.retry_button.setVisible(state == "error")
        self.retry_button.setEnabled(self.render_ready and available and self.backend_worker is None and state == "error")
        self.receiver_button.setEnabled(self.backend_worker is None and (reconnecting or state not in ("stopping", "broken")))
        self.timeshift_changed(self.player.timeshift_status)
        connection = self.player.connection
        active_channel = connection.channel_uuid if connection and (state in ("loading", "playing") or reconnecting) else ""
        self.guide.select(self.local_backend if not self.demo_mode else None, active_channel)
        if self.guide_dialog is not None:
            self.guide_dialog.set_active_channel(active_channel)
        if reconnecting:
            attempt = self.player.recovery_attempt or 1
            total = len(self.player.RECOVERY_DELAYS)
            description = self.reconnect_message(attempt, total)
            page = ("network-wired", self.tr("Reconnecting…"))
        else:
            description = {
                "idle": self.tr("Choose a favourite channel to watch."),
            }.get(state, "")
            page = {
                "idle": ("tv", self.tr("No Channel Playing")),
                "loading": ("tv", self.tr("Opening Channel…")),
                "stopping": ("tv", self.tr("Stopping…")),
                "error": ("dialog-warning", self.tr("Playback Ended")),
                "broken": ("dialog-warning", self.tr("Restart Required")),
            }.get(state, ("tv", ""))
        if self.backend_worker is not None:
            description = self.tr("Connecting to your tuner…")
            page = ("network-wired", self.tr("Connecting…"))
        elif not available:
            description = self.receiver_problem
            page = ("network-wired", self.tr("No Tuner Connected"))
        self.status_page.show_state(*page, description)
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
        if hasattr(self, "stream_info") and self.stream_info.isVisible():
            if state == "playing":
                if not self.info_timer.isActive():
                    self.info_timer.start()
                self.refresh_stream_info()
            else:
                self.info_timer.stop()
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
        self.guide_button.setEnabled(bool(entries))
        if not entries:
            self.set_sidebar_visible(False)
        elif self.restore_sidebar:
            self.restore_sidebar = False
            if self.isFullScreen():
                self.sidebar_was_visible = True
            else:
                self.set_sidebar_visible(True)
        self._refresh_service_refs(entries)
        self.channel_selector.set_service_refs(self.channel_service_refs)
        self.guide.configure(self.local_backend, [uuid for uuid, _name in entries])
        self.guide.request_refresh()
        self.refresh_channel_titles()
        if self.guide_dialog is not None:
            self.guide_dialog.set_catalogue(
                entries, self._active_channel_uuid(), service_refs=self.channel_service_refs
            )
        self.update_desktop_services()

    def _refresh_service_refs(self, entries=None):
        entries = self.catalogue if entries is None else entries
        if self.local_backend is None or not entries or not self.logo_store.available():
            self.channel_service_refs = {}
            return
        try:
            from .receiver import Receiver
            from .resources import appdir
            tables = (appdir() / "usr/share/dvb/dvb-s") if appdir() is not None else self.local_backend.directory
            receiver = Receiver(self.local_backend, tables)
            self.channel_service_refs = receiver.channel_service_refs([uuid for uuid, _name in entries])
        except Exception:
            self.channel_service_refs = {}

    def refresh_logos(self):
        self.logo_store.reload()
        self._refresh_service_refs()
        self.channel_selector.set_logo_store(self.logo_store)
        self.channel_selector.set_service_refs(self.channel_service_refs)
        if self.guide_dialog is not None:
            self.guide_dialog.set_logo_store(self.logo_store, self.channel_service_refs)

    def programme_changed(self, text, tooltip):
        connection = self.player.connection
        self.channel.setText(connection.channel_name
                             if connection and self.player.state in ("loading", "playing", "reconnecting")
                             else self.channel.text())
        self.setWindowTitle(f"{self.channel.text()} – SAT-IP Desktop" if self.channel.text() != "SAT-IP Desktop"
                            else "SAT-IP Desktop")
        if self.delayed():
            prefix = self.tr("Live programme information · ")
            text = prefix + text
            tooltip = prefix + tooltip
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
        can_seek = playing and bool(status.get("enabled", False)) and not self.shutting_down
        timeline = (max(0.0, float(status.get("timeline_seconds", status.get("available_seconds", 0.0)) or 0.0))
                    if can_seek else 0.0)
        behind = max(0.0, float(status.get("behind_live_seconds", 0.0) or 0.0)) if can_seek else 0.0
        length_us = round(timeline) * 1_000_000 if can_seek else 0
        position_us = max(0, min(length_us, round((timeline - behind) * 1_000_000))) if can_seek else 0
        return {"channel_uuid": connection.channel_uuid if connection and state in ("loading", "playing", "reconnecting") else "",
                "channel": self.channel.text(), "title": current["title"] if current else "", "art": "",
                "status": "Paused" if paused else "Playing" if playing else "Stopped",
                "volume": 0.0 if self.mute.isChecked() else self.volume.value() / 100,
                "can_switch": (len(self.catalogue) > 1 and not self.shutting_down
                               and not self._settings_blocking_playback()),
                "can_play": not self.shutting_down and (paused or (state == "error" and available)),
                "can_pause": playing and not paused and status.get("available", False),
                "can_seek": can_seek, "position_us": position_us, "length_us": length_us}

    def step_channel(self, direction):
        if self.catalogue and not self.shutting_down and not self._settings_blocking_playback():
            if self.zap_digits:
                self.cancel_zap()
            self.channel_selector.setCurrentIndex((self.channel_selector.currentIndex() + direction)
                                                  % len(self.catalogue))
            self.reveal_overlay()

    def switch_last_channel(self):
        if not self.catalogue or self.shutting_down or not self.previous_channel_uuid:
            return False
        target = self.previous_channel_uuid
        index = self.channel_selector.findData(target)
        if index < 0 or target == self._active_channel_uuid():
            return False
        self.channel_selector.setCurrentIndex(index)
        self.reveal_overlay()
        return True

    def _update_zap_osd(self):
        if not self.zap_digits:
            self.zap_osd.hide()
            return
        number = int(self.zap_digits)
        if 1 <= number <= len(self.catalogue):
            text = f"{number} · {self.catalogue[number - 1][1]}"
        else:
            text = self.tr("{number} · No channel").format(number=number)
        self.zap_osd.setText(text)
        self.zap_osd.show()
        self.zap_osd.raise_()
        self.place_overlays()

    def handle_zap_digit(self, digit):
        if not self.catalogue or self.shutting_down:
            return
        if len(self.zap_digits) >= 4:
            self.zap_digits = digit
        else:
            self.zap_digits += digit
        self._update_zap_osd()
        self.zap_timer.start()

    def cancel_zap(self):
        self.zap_timer.stop()
        self.zap_digits = ""
        self.zap_osd.hide()

    def commit_zap(self):
        self.zap_timer.stop()
        digits, self.zap_digits = self.zap_digits, ""
        self.zap_osd.hide()
        if not digits or not self.catalogue or self.shutting_down:
            return False
        number = int(digits)
        if 1 <= number <= len(self.catalogue):
            index = number - 1
            if index != self.channel_selector.currentIndex():
                self.channel_selector.setCurrentIndex(index)
            elif self.player.state in ("idle", "error"):
                self.select_favourite(index)
            self.reveal_overlay()
            return True
        self.show_toast(self.tr("Channel {number} is not in your favourites.").format(number=number))
        return False

    def toggle_stream_info(self):
        if self.shutting_down:
            return
        if self.stream_info.isVisible():
            self.info_timer.stop()
            self.stream_info.hide()
        else:
            self.stream_info.update_info(self.channel.text(), {}, {})
            self.stream_info.show()
            self.stream_info.raise_()
            self.place_overlays()
            if self.player.state == "playing":
                self.info_timer.start()
                self.refresh_stream_info()

    def refresh_stream_info(self):
        if (self.shutting_down or not self.stream_info.isVisible()
                or self.player.state != "playing"):
            return
        if self._info_worker is not None and self._info_worker.is_alive():
            return
        backend = self.local_backend if not self.demo_mode else None
        def collect():
            player_info = self.player.read_stream_info()
            tuner_info = {}
            if backend is not None and getattr(backend, "running", False):
                try:
                    from .receiver import format_input_status
                    tuner_info = format_input_status(backend.api().grid("status/inputs"))
                except Exception:
                    tuner_info = {}
            self.stream_info_ready.emit(player_info, tuner_info)
        self._info_worker = threading.Thread(target=collect, name="stream-info", daemon=True)
        self._info_worker.start()

    def _apply_stream_info(self, player_info, tuner_info):
        if self.shutting_down or not self.stream_info.isVisible():
            return
        self.stream_info.update_info(self.channel.text(), player_info or {}, tuner_info or {})
        self.stream_info.raise_()
        self.place_overlays()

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

    def media_seek(self, delta_seconds):
        if self.shutting_down or self.player.state != "playing":
            return False
        if not self.player.timeshift_status.get("enabled"):
            return False
        try:
            delta = float(delta_seconds)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(delta) or delta == 0:
            return False
        self.player.timeshift_action("seek", delta)
        return True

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
        set_button_icon(self.pause_button, self.tr("Resume") if paused else self.tr("Pause"),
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
            delay_text = f"{delay // 60}:{delay % 60:02d}"
            behind = (
                self.tr("{time} behind live").format(time=delay_text)
                if delay > 5
                else self.tr("Live")
            )
            text = self.tr("Paused · {status}").format(status=behind) if paused else behind
            if status.get("warning"):
                expiry = status.get("position_expires_seconds")
                text += " · " + status["warning"] + (f" ({expiry}s)" if expiry is not None else "")
            self.timeshift_label.setText(text)
            self.timeshift_label.setToolTip(
                self.tr("{time} buffered").format(time=f"{history // 60}:{history % 60:02d}")
            )
        elif preparing:
            self.timeshift_label.setText(self.tr("Preparing time shifting…"))
        elif problem:
            self.timeshift_label.setText(problem)
            self.timeshift_label.setWordWrap(True)
        if not status.get("available"):
            self.pause_button.setToolTip(problem or self.tr("Preparing time shifting…"))
        if hasattr(self, "guide"):
            self.programme_changed(*programme_text(self.guide.events, time.time()))

    def timeshift_feedback(self, status):
        # Time-shift feedback uses the floating controls; pausing keeps them visible.
        if self.player.state == "playing" and (status.get("reveal") or status.get("paused")):
            self.reveal_overlay()

    def save_timeshift(self, enabled, budget):
        if not self.preferences_writable and not self.demo_mode:
            self.show_error(self.tr("Preferences cannot be saved: close the app and repair or move the malformed preferences file."))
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

    def tracks_changed(self, audio_tracks, subtitle_tracks):
        self.tracks_menu.clear()
        playing = self.player.state == "playing"
        self.tracks_button.setEnabled(playing and bool(audio_tracks))
        if not audio_tracks:
            self.tracks_button.setText(self.tr("Tracks"))
            return
        audio_header = self.tracks_menu.addAction(self.tr("Audio"))
        audio_header.setEnabled(False)
        audio_group = QActionGroup(self.tracks_menu)
        audio_group.setExclusive(True)
        for track in audio_tracks:
            action = QAction(format_audio_track(track), self.tracks_menu)
            action.setCheckable(True)
            action.setChecked(bool(track.get("selected")))
            track_id = track["id"]
            action.triggered.connect(lambda _checked=False, tid=track_id: self.player.select_audio(tid))
            audio_group.addAction(action)
            self.tracks_menu.addAction(action)
        self.tracks_menu.addSeparator()
        sub_header = self.tracks_menu.addAction(self.tr("Subtitles"))
        sub_header.setEnabled(False)
        sub_group = QActionGroup(self.tracks_menu)
        sub_group.setExclusive(True)
        off_action = QAction(self.tr("Off"), self.tracks_menu)
        off_action.setCheckable(True)
        active_sub = any(t.get("selected") for t in subtitle_tracks)
        off_action.setChecked(not active_sub)
        off_action.triggered.connect(lambda _checked=False: self.player.select_subtitle(None))
        sub_group.addAction(off_action)
        self.tracks_menu.addAction(off_action)
        for track in subtitle_tracks:
            action = QAction(format_subtitle_track(track), self.tracks_menu)
            action.setCheckable(True)
            action.setChecked(bool(track.get("selected")))
            track_id = track["id"]
            action.triggered.connect(lambda _checked=False, tid=track_id: self.player.select_subtitle(tid))
            sub_group.addAction(action)
            self.tracks_menu.addAction(action)
        self.tracks_button.setText(self.tr("Tracks · CC") if active_sub else self.tr("Tracks"))

    def save_playback(self, hardware_decoding, prefer_surround, include_accessibility):
        if not self.preferences_writable and not self.demo_mode:
            self.show_error(self.tr("Preferences cannot be saved: close the app and repair or move the malformed preferences file."))
            return False
        preferences = replace(
            self.preferences,
            hardware_decoding=hardware_decoding,
            prefer_surround=prefer_surround,
            include_accessibility_audio=include_accessibility,
        )
        if not self.demo_mode:
            try:
                save_preferences(self.path, preferences)
            except (OSError, ValueError):
                return False
        self.preferences = preferences
        self.player.hardware_decoding = hardware_decoding
        self.player.set_audio_policy(prefer_surround, include_accessibility)
        return True

    def save_languages(self, all_languages, languages):
        if not self.preferences_writable:
            self.show_error(self.tr("Preferences cannot be saved: close the app and repair or move the malformed preferences file."))
            return False
        preferences = replace(self.preferences, all_languages=all_languages, audio_languages=languages)
        try:
            save_preferences(self.path, preferences)
        except (OSError, ValueError):
            return False
        self.preferences = preferences
        self.player.audio_languages = [] if all_languages else languages
        return True

    def save_ui_language(self, ui_language):
        if not self.preferences_writable and not self.demo_mode:
            self.show_error(self.tr("Preferences cannot be saved: close the app and repair or move the malformed preferences file."))
            return False
        preferences = replace(self.preferences, ui_language=ui_language)
        if not self.demo_mode:
            try:
                save_preferences(self.path, preferences)
            except (OSError, ValueError):
                return False
        self.preferences = preferences
        return True

    def refresh_channel_titles(self):
        if not hasattr(self, "channel_selector"):
            return
        now = time.time()
        self.channel_selector.blockSignals(True)
        changed = False
        for i, (uuid, name) in enumerate(self.catalogue):
            current, _following = current_next(self.guide.for_channel(uuid), now)
            title = current["title"] if current else ""
            if self.channel_selector.itemData(i, PROGRAMME_ROLE) != title:
                self.channel_selector.setItemData(i, title, PROGRAMME_ROLE)
                changed = True
            text = f"{name} — {title}" if title else name
            tooltip = "<qt>" + html.escape(text) + "</qt>"
            if self.channel_selector.itemData(i, Qt.ItemDataRole.ToolTipRole) != tooltip:
                self.channel_selector.setItemData(i, tooltip, Qt.ItemDataRole.ToolTipRole)
                changed = True
        self.channel_selector.blockSignals(False)
        if changed:
            self.channel_selector.viewport().update()
        if changed or self.search.text():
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
                    raise ValueError(self.tr("Your tuner is unavailable. Check its power and network connection, then open Preferences to retry."))
                if frontend:
                    receiver.remember(frontend, tuners[frontend], saved.get("position", 1))
                path = self.local_backend.directory / "channels.json"
                entries = json.loads(path.read_text()).get("channels", [])
                receiver.enable_epg([uuid for uuid, _name in entries])
                self.local_ready.emit(entries, "")
            except Exception as error:
                self.local_ready.emit([], str(error) if isinstance(error, ValueError) else
                                      self.tr("Could not connect to your tuner. Open Preferences to retry."))
        self.backend_cancelled = threading.Event()
        self.receiver_ready = False
        self.receiver_button.setEnabled(False)
        self.retry_button.setEnabled(False)
        self.status_page.set_description(self.tr("Connecting to your tuner…"))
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
            self._current_channel_uuid = uuid
            connection, self.password = self.local_backend.playback(uuid, name)
            self.preferences = replace(self.preferences, connection=connection)
            self.channel.setText(name)
            self.pending_channel = connection
            self.state_changed(self.player.state)

    def _settings_blocking_playback(self):
        dialog = self.settings_dialog
        if dialog is None:
            return False
        if self.settings_interrupted:
            return True
        busy = getattr(dialog, "is_busy", None)
        return bool(busy()) if callable(busy) else False

    def select_favourite(self, index):
        if (index < 0 or index >= len(self.catalogue) or self.local_backend is None
                or not self.receiver_ready or self._settings_blocking_playback()):
            return
        uuid, name = self.catalogue[index]
        if self._current_channel_uuid and self._current_channel_uuid != uuid:
            self.previous_channel_uuid = self._current_channel_uuid
        self._current_channel_uuid = uuid
        connection, self.password = self.local_backend.playback(uuid, name)
        self.preferences = replace(self.preferences, connection=connection)
        self.channel.setText(name)
        self.pending_channel = connection
        if self.guide_dialog is not None:
            self.guide_dialog.set_active_channel(uuid)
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
        if (not self.shutting_down and not self._settings_blocking_playback() and self.render_ready
                and self.pending_channel is not None and self.player.state in ("idle", "error")):
            connection, self.pending_channel = self.pending_channel, None
            self.player.play(connection, self.password)

    def configure_receiver(self, *, timeshift=False):
        if self.settings_dialog is not None:
            if timeshift:
                self.settings_dialog.show_page("timeshift")
            self.settings_dialog.show()
            self.settings_dialog.raise_()
            self.settings_dialog.activateWindow()
            return
        if self.local_backend is None and not self.demo_mode:
            self.show_error(self.tr("The bundled TV backend is unavailable. Use the AppImage to set up TV."))
            return
        if self.player.recovering():
            self.player.cancel_recovery(to_error=True)
        from .receiver_gui import ReceiverDialog, LocalSettingsDialog
        from .resources import appdir
        try:
            if self.demo_mode:
                dialog = LocalSettingsDialog(self.preferences, self.save_timeshift, self,
                                             save_playback=self.save_playback,
                                             logo_store=self.logo_store,
                                             on_logos_changed=self.refresh_logos)
            else:
                dialog = ReceiverDialog(self.local_backend, appdir() / "usr/share/dvb/dvb-s", self,
                                        source_ready=self.receiver_ready, before_change=self.interrupt_for_settings,
                                        preferences=self.preferences, save_timeshift=self.save_timeshift,
                                        save_languages=self.save_languages, save_playback=self.save_playback,
                                        save_ui_language=self.save_ui_language,
                                        logo_store=self.logo_store,
                                        on_logos_changed=self.refresh_logos,
                                        first_run=not timeshift and not (self.local_backend.directory / "channels.json").exists())
            if timeshift:
                dialog.show_page("timeshift")
            self.settings_dialog = dialog
            self.settings_interrupted = False
            dialog.setModal(False)
            dialog.finished.connect(lambda result, dlg=dialog: self._finish_receiver_settings(dlg, result))
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
        except (OSError, ValueError):
            self.settings_dialog = None
            self.show_error(self.tr("Could not open Preferences. Check that your settings folder is readable and try again."))

    def _finish_receiver_settings(self, dialog, result):
        if self.settings_dialog is not dialog:
            return
        interrupted = self.settings_interrupted
        self.settings_dialog = None
        self.settings_interrupted = False
        if self.shutting_down:
            return
        accepted = result == QDialog.DialogCode.Accepted and not self.demo_mode and bool(dialog.selected)
        if accepted:
            self.receiver_ready = True
            current = self.player.connection
            self.set_catalogue(dialog.selected)
            uuid = self.channel_selector.currentData()
            if (not interrupted and current and current.channel_uuid == uuid
                    and self.player.state in ("loading", "playing")):
                # Favourite ordering/metadata does not require a reader or tuner reload.
                name = self.catalogue[self.channel_selector.currentIndex()][1]
                self.player.connection = replace(current, channel_name=name)
                self.preferences = replace(self.preferences, connection=self.player.connection)
                self.guide.publish()
            else:
                self.select_favourite(self.channel_selector.currentIndex())
        elif interrupted and self.catalogue:
            if dialog.source_ready:
                self.select_favourite(self.channel_selector.currentIndex())
            else:
                self.receiver_ready = False
                self.show_error(self.tr("TV setup could not apply the tuner settings. Open Preferences to retry."))
        else:
            self.play_pending()
        dialog.deleteLater()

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
        answer = QMessageBox.question(
            self.settings_dialog or self,
            self.tr("Interrupt TV?"),
            self.tr(
                "{reason} This stops TV and discards buffered history. "
                "TV resumes live when you close Preferences. Continue?"
            ).format(reason=reason),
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
        self.status_page.set_description(message)
        self._reconnect_toast = True
        self.show_toast(message)

    def show_error(self, message):
        self._reconnect_toast = False
        self.status_page.set_description(message)
        # Failures remain visible over video and in fullscreen, like a GNOME toast.
        self.show_toast(message)

    def play(self):
        if self._settings_blocking_playback():
            return
        if not self.demo_mode and (self.local_backend is None or not self.receiver_ready):
            self.configure_receiver()
            return
        try:
            self.preferences.connection.validate()
        except ValueError:
            if self.local_backend:
                self.configure_receiver()
            else:
                self.show_error(self.tr("The bundled TV backend is unavailable. Use the AppImage to watch TV."))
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
        set_button_icon(self.fullscreen_button, self.tr("Leave fullscreen") if fullscreen else self.tr("Fullscreen"),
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
            if self.zap_digits:
                self.cancel_zap()
            elif self.overlay_mode() and self.panel_open():
                self.set_sidebar_visible(False)
            elif self.isFullScreen():
                self.toggle_fullscreen()
        elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9 and self.catalogue:
            self.handle_zap_digit(str(key - Qt.Key.Key_0))
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.zap_digits:
            self.commit_zap()
        elif key == Qt.Key.Key_Backspace:
            if self.zap_digits:
                self.zap_digits = self.zap_digits[:-1]
                if self.zap_digits:
                    self._update_zap_osd()
                    self.zap_timer.start()
                else:
                    self.cancel_zap()
            elif not event.isAutoRepeat():
                self.switch_last_channel()
        elif key == Qt.Key.Key_L:
            if not event.isAutoRepeat():
                self.switch_last_channel()
        elif key == Qt.Key.Key_I:
            if not event.isAutoRepeat():
                self.toggle_stream_info()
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
        elif key == Qt.Key.Key_G:
            if not event.isAutoRepeat():
                self.toggle_guide()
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
        self.zap_timer.stop()
        self.info_timer.stop()
        if self.settings_dialog is not None:
            dialog, self.settings_dialog = self.settings_dialog, None
            dialog.force_close()
        if self.guide_dialog is not None:
            self.guide_dialog.close()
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
                self.show_error(self.tr("Cannot save preferences during exit"))
        self.password = ""
        self.controls.setEnabled(False)
        self.side_panel.setEnabled(False)
        self.show_error(self.tr("Closing TV…"))
        self.video.shutdown()
        self.player.shutdown()

    def finish_shutdown(self):
        self.shutdown_complete = True
        QTimer.singleShot(0, self.close)
