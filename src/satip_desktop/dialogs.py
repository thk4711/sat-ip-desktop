"""Secondary dialogs, popovers, status page and animation helpers."""
from datetime import datetime
import html
import threading

from PySide6.QtCore import (
    QCoreApplication,
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QSize,
    QT_TRANSLATE_NOOP,
    Qt,
    Signal,
)
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .epg import current_next, event_genres, event_synopsis
from .widgets import symbolic_icon


SHORTCUTS = (
    (QT_TRANSLATE_NOOP("ShortcutsDialog", "Playback"), (
        ("Space", QT_TRANSLATE_NOOP("ShortcutsDialog", "Pause or resume")),
        ("Page Up / Page Down", QT_TRANSLATE_NOOP("ShortcutsDialog", "Skip back or forward 30 seconds")),
        ("Home", QT_TRANSLATE_NOOP("ShortcutsDialog", "Return to live TV")),
        ("↑ / ↓ / ⏮ / ⏭", QT_TRANSLATE_NOOP("ShortcutsDialog", "Previous or next channel")),
        ("0–9", QT_TRANSLATE_NOOP("ShortcutsDialog", "Jump to channel number")),
        ("Backspace / L", QT_TRANSLATE_NOOP("ShortcutsDialog", "Return to previous channel")),
        ("← / →", QT_TRANSLATE_NOOP("ShortcutsDialog", "Volume down or up")),
        ("M", QT_TRANSLATE_NOOP("ShortcutsDialog", "Mute")),
    )),
    (QT_TRANSLATE_NOOP("ShortcutsDialog", "Window"), (
        ("F / F11", QT_TRANSLATE_NOOP("ShortcutsDialog", "Toggle fullscreen")),
        ("Esc", QT_TRANSLATE_NOOP("ShortcutsDialog", "Leave fullscreen")),
        ("F9", QT_TRANSLATE_NOOP("ShortcutsDialog", "Show channel list")),
        ("G", QT_TRANSLATE_NOOP("ShortcutsDialog", "Show TV Guide")),
        ("I", QT_TRANSLATE_NOOP("ShortcutsDialog", "Toggle stream and signal info")),
        ("Ctrl+F", QT_TRANSLATE_NOOP("ShortcutsDialog", "Search channels")),
        ("Tab", QT_TRANSLATE_NOOP("ShortcutsDialog", "Show and focus the controls in fullscreen")),
        ("Ctrl+,", QT_TRANSLATE_NOOP("ShortcutsDialog", "Preferences")),
        ("Ctrl+?", QT_TRANSLATE_NOOP("ShortcutsDialog", "Keyboard shortcuts")),
        ("Ctrl+Q", QT_TRANSLATE_NOOP("ShortcutsDialog", "Quit")),
    )),
)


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
    guide_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("popover")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setMaximumWidth(460)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(10)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)
        self.rows = []
        self.subtitles = []
        self.synopsis = QLabel()
        self.synopsis.setProperty("dim", True)
        self.synopsis.setTextFormat(Qt.TextFormat.PlainText)
        self.synopsis.setWordWrap(True)
        self.synopsis.setVisible(False)
        for row, heading in enumerate((self.tr("Now"), self.tr("Next"))):
            label = QLabel(heading)
            label.setObjectName("title")
            column = QVBoxLayout()
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(2)
            text = QLabel()
            text.setTextFormat(Qt.TextFormat.PlainText)
            text.setWordWrap(True)
            text.setMinimumWidth(280)
            subtitle = QLabel()
            subtitle.setProperty("dim", True)
            subtitle.setTextFormat(Qt.TextFormat.PlainText)
            subtitle.setWordWrap(True)
            subtitle.setVisible(False)
            column.addWidget(text)
            column.addWidget(subtitle)
            if row == 0:
                column.addWidget(self.synopsis)
            grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addLayout(column, row, 1)
            self.rows.append(text)
            self.subtitles.append(subtitle)
        outer.addLayout(grid)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.addStretch(1)
        self.guide_button = QPushButton(self.tr("Open TV Guide…"))
        self.guide_button.setAccessibleName(self.tr("Open TV Guide"))
        self.guide_button.setToolTip(self.tr("Open the full TV Guide (G)"))
        self.guide_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.guide_button.clicked.connect(self._open_guide)
        footer.addWidget(self.guide_button)
        outer.addLayout(footer)

    def _open_guide(self):
        self.hide()
        self.guide_requested.emit()

    @staticmethod
    def _meta_line(event):
        if not event:
            return ""
        parts = []
        subtitle = event.get("subtitle", "")
        if subtitle:
            parts.append(subtitle)
        genres = event_genres(event)
        if genres:
            parts.append(genres[0])
        return " · ".join(parts)

    def show_programmes(self, events, now, anchor):
        def describe(event):
            return (datetime.fromtimestamp(event["start"]).strftime("%H:%M") + "–" +
                    datetime.fromtimestamp(event["stop"]).strftime("%H:%M") + "  " + event["title"])
        current, following = current_next(events, now)
        for index, event in enumerate((current, following)):
            self.rows[index].setText(describe(event) if event else self.tr("No information"))
            meta = self._meta_line(event)
            self.subtitles[index].setText(meta)
            self.subtitles[index].setVisible(bool(meta))
        synopsis = event_synopsis(current) if current else ""
        if len(synopsis) > 260:
            synopsis = synopsis[:257].rstrip() + "…"
        self.synopsis.setText(synopsis)
        self.synopsis.setVisible(bool(synopsis))
        self.adjustSize()
        point = anchor.mapToGlobal(QPoint(0, 0))
        x = point.x()
        y = point.y() - self.height() - 6
        screen = QGuiApplication.screenAt(point) or anchor.screen()
        if screen is not None:
            area = screen.availableGeometry()
            x = max(area.left() + 6, min(x, area.right() - self.width() - 6))
            y = max(area.top() + 6, min(y, area.bottom() - self.height() - 6))
        self.move(x, y)
        self.show()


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
        self.description.setMaximumWidth(440)
        self.description.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.description.setVisible(False)
        description_row = QHBoxLayout()
        description_row.setContentsMargins(0, 0, 0, 0)
        description_row.setSpacing(0)
        description_row.addStretch()
        description_row.addWidget(self.description, 1)
        description_row.addStretch()
        layout.addLayout(description_row)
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

    def set_description(self, text):
        text = text or ""
        self.description.setText(text)
        self.description.setVisible(bool(text))

    def show_state(self, icon, title, description=None):
        self.icon_name = icon
        self.set_icon(icon)
        self.title.setText(title)
        if description is not None:
            self.set_description(description)


class ShortcutsDialog(QDialog):
    """Keyboard shortcuts overview dialog."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Keyboard Shortcuts"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(6)
        for section, rows in SHORTCUTS:
            heading = QLabel(QCoreApplication.translate("ShortcutsDialog", section))
            heading.setObjectName("title")
            layout.addSpacing(6)
            layout.addWidget(heading)
            grid = QGridLayout()
            grid.setHorizontalSpacing(24)
            for row, (keys, description) in enumerate(rows):
                label = QLabel(QCoreApplication.translate("ShortcutsDialog", description))
                key = QLabel(keys)
                key.setProperty("dim", True)
                grid.addWidget(label, row, 0)
                grid.addWidget(key, row, 1, Qt.AlignmentFlag.AlignRight)
            layout.addLayout(grid)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addSpacing(12)
        layout.addWidget(buttons)


class AboutDialog(QDialog):
    """GNOME-style About window: identity, links, credits, licences and on-demand update check."""
    update_checked = Signal(object, str)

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

    def __init__(self, parent=None, *, update_checker=None):
        super().__init__(parent)
        from .desktop_entry import icon_path
        self._update_checker = update_checker
        self._update_worker = None
        self.update_checked.connect(self._on_update_checked, Qt.ConnectionType.QueuedConnection)
        self.setWindowTitle(self.tr("About SAT-IP Desktop"))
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
        summary = QLabel(self.tr("Watch and pause free-to-air satellite TV from your SAT-IP tuner."))
        summary.setWordWrap(True)
        summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(summary)
        layout.addSpacing(6)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        credits = QTextBrowser()
        credits.setOpenExternalLinks(True)
        credits_html = (
            "<p>"
            + self.tr("Built with {qt}, {mpv} and {tvheadend}.").format(
                qt="<a href='https://www.qt.io/qt-for-python'>Qt for Python</a>",
                mpv="<a href='https://mpv.io'>mpv</a>",
                tvheadend="<a href='https://tvheadend.org'>Tvheadend</a>",
            )
            + "</p><p>"
            + self.tr("Icons from the {adwaita} by the GNOME Project.").format(
                adwaita="<a href='https://gitlab.gnome.org/GNOME/adwaita-icon-theme'>Adwaita icon theme</a>"
            )
            + "</p>"
        )
        credits.setHtml(credits_html)
        self.tabs.addTab(credits, self.tr("Credits"))
        licences = QTextBrowser()
        legal_note = self.tr(
            "The AppImage includes licence texts in usr/share/licenses. "
            "Release assets include LICENSES.tar.gz and both source archives. "
            "Original MIT code does not relicense bundled dependencies."
        )
        licences.setHtml("".join(f"<p><b>{html.escape(component)}</b><br>{html.escape(terms)}</p>"
                                   for component, terms in self.LICENCES) +
                         f"<p>{html.escape(legal_note)}</p>")
        self.tabs.addTab(licences, self.tr("Legal"))
        layout.addWidget(self.tabs, 1)

        self.update_status = QLabel()
        self.update_status.setProperty("dim", True)
        self.update_status.setWordWrap(True)
        self.update_status.setOpenExternalLinks(True)
        self.update_status.setVisible(False)
        layout.addWidget(self.update_status)

        footer = QHBoxLayout()
        self.update_button = QPushButton(self.tr("Check for Updates"))
        self.update_button.setAutoDefault(False)
        self.update_button.clicked.connect(self.check_updates)
        footer.addWidget(self.update_button)
        footer.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        self.resize(460, 540)

    def check_updates(self):
        if self._update_worker is not None and self._update_worker.is_alive():
            return
        self.update_button.setEnabled(False)
        self.update_status.setTextFormat(Qt.TextFormat.PlainText)
        self.update_status.setText(self.tr("Checking for updates…"))
        self.update_status.setVisible(True)
        current = self.version.text()
        checker = self._update_checker

        def run():
            try:
                if checker is not None:
                    info = checker(current)
                else:
                    from .updates import check_for_updates
                    info = check_for_updates(current)
                self.update_checked.emit(info, "")
            except Exception as exc:
                msg = str(exc) if isinstance(exc, ValueError) else self.tr("Could not check for updates.")
                self.update_checked.emit(None, msg)

        self._update_worker = threading.Thread(target=run, name="update-check", daemon=True)
        self._update_worker.start()

    def _on_update_checked(self, info, error):
        self.update_button.setEnabled(True)
        if error:
            self.update_status.setTextFormat(Qt.TextFormat.PlainText)
            self.update_status.setText(self.tr("Update check failed: {error}").format(error=error))
            self.update_status.setVisible(True)
            return
        if info is None:
            return
        if info.available:
            parts = [html.escape(self.tr("Version {version} is available.").format(version=info.latest_version))]
            if info.release_url:
                link_label = html.escape(self.tr("Open release page"))
                parts.append(f"<a href='{html.escape(info.release_url, quote=True)}'>{link_label}</a>")
            if info.zsync_url:
                parts.append(html.escape(self.tr("Delta (.zsync) update available.")))
            self.update_status.setTextFormat(Qt.TextFormat.RichText)
            self.update_status.setText(" ".join(parts))
        else:
            self.update_status.setTextFormat(Qt.TextFormat.PlainText)
            self.update_status.setText(
                self.tr("You are using the latest version ({version}).").format(version=info.current_version)
            )
        self.update_status.setVisible(True)


def format_bitrate(value):
    if not isinstance(value, (int, float)) or value <= 0:
        return ""
    if value >= 1_000_000:
        return f"{value / 1_000_000:.2f} Mbps"
    return f"{round(value / 1000)} kbps"


class StreamInfoOverlay(QFrame):
    """Compact translucent OSD showing playback telemetry and tuner signal metrics."""
    ROWS = (
        ("channel", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Channel")),
        ("video", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Video")),
        ("decoder", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Decoder")),
        ("audio", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Audio")),
        ("frames", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Dropped")),
        ("cache", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Buffer")),
        ("signal", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Signal")),
        ("snr", QT_TRANSLATE_NOOP("StreamInfoOverlay", "SNR")),
        ("input_bitrate", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Input")),
        ("errors", QT_TRANSLATE_NOOP("StreamInfoOverlay", "Errors")),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("osd")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QGridLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setHorizontalSpacing(14)
        layout.setVerticalSpacing(4)
        self.labels = {}
        self.values = {}
        for row, (key, title) in enumerate(self.ROWS):
            head = QLabel(QCoreApplication.translate("StreamInfoOverlay", title))
            head.setObjectName("subtitle")
            head.setTextFormat(Qt.TextFormat.PlainText)
            val = QLabel()
            val.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(head, row, 0, Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(val, row, 1, Qt.AlignmentFlag.AlignLeft)
            self.labels[key] = head
            self.values[key] = val
        self.hide()

    def update_info(self, channel_name, player_info, tuner_info):
        data = {"channel": channel_name or ""}
        video_parts = []
        if player_info.get("video_codec"):
            video_parts.append(str(player_info["video_codec"]).upper())
        if player_info.get("width") and player_info.get("height"):
            video_parts.append(f"{player_info['width']}×{player_info['height']}")
        if player_info.get("fps"):
            video_parts.append(f"{player_info['fps']:.1f} fps")
        vbr = format_bitrate(player_info.get("video_bitrate"))
        if vbr:
            video_parts.append(vbr)
        data["video"] = " · ".join(video_parts)

        hwdec = player_info.get("hwdec")
        if hwdec and str(hwdec) not in ("no", "none", ""):
            data["decoder"] = self.tr("Hardware ({decoder})").format(decoder=hwdec)
        elif video_parts:
            data["decoder"] = self.tr("Software")

        audio_parts = []
        if player_info.get("audio_codec"):
            audio_parts.append(str(player_info["audio_codec"]).upper())
        ch = player_info.get("audio_channels")
        if isinstance(ch, int) and ch > 0:
            audio_parts.append(
                "5.1" if ch == 6
                else self.tr("Stereo") if ch == 2
                else self.tr("Mono") if ch == 1
                else self.tr("{count}ch").format(count=ch)
            )
        abr = format_bitrate(player_info.get("audio_bitrate"))
        if abr:
            audio_parts.append(abr)
        data["audio"] = " · ".join(audio_parts)

        dropped = player_info.get("dropped_frames")
        dec_dropped = player_info.get("decoder_dropped")
        if isinstance(dropped, int) or isinstance(dec_dropped, int):
            total_drop = (dropped if isinstance(dropped, int) else 0) + (
                dec_dropped if isinstance(dec_dropped, int) else 0)
            data["frames"] = self.tr("{count} frames").format(count=total_drop)

        cache = player_info.get("cache_duration")
        if isinstance(cache, (int, float)) and cache >= 0:
            data["cache"] = f"{cache:.1f} s"

        for key in ("signal", "snr", "input_bitrate", "errors"):
            if tuner_info.get(key):
                data[key] = tuner_info[key]

        for key, _title in self.ROWS:
            text = data.get(key, "")
            visible = bool(text)
            self.labels[key].setVisible(visible)
            self.values[key].setVisible(visible)
            self.values[key].setText(text)
        self.adjustSize()
