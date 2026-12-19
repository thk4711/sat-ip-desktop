"""Modeless multi-channel TV Guide with timeline grid, search and synopses."""
from datetime import datetime, timedelta
import html
import time

from PySide6.QtCore import QCoreApplication, QEvent, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .epg import (
    DVB_GENRE_MAJORS,
    EPG_WINDOW_HOURS,
    current_next,
    event_genres,
    event_synopsis,
    genre_major_code,
    search_events,
)
from .widgets import draw_logo_pixmap, icon_button, symbolic_icon


def format_day_label(dt, today):
    if dt.date() == today:
        return QCoreApplication.translate("guide_dialog", "Today")
    if dt.date() == today + timedelta(days=1):
        return QCoreApplication.translate("guide_dialog", "Tomorrow")
    return dt.strftime("%a %d %b")


def format_event_schedule(event, now):
    start = datetime.fromtimestamp(event["start"])
    stop = datetime.fromtimestamp(event["stop"])
    today = datetime.fromtimestamp(now).date()
    day = format_day_label(start, today)
    end = stop.strftime("%H:%M" if stop.date() == start.date() else "%d %b %H:%M")
    duration = max(1, round((event["stop"] - event["start"]) / 60))
    if event["start"] <= now < event["stop"]:
        remaining = max(1, round((event["stop"] - now) / 60))
        return QCoreApplication.translate(
            "guide_dialog", "On now · {start}–{end} · {remaining} min left"
        ).format(start=f"{start:%H:%M}", end=end, remaining=remaining)
    return QCoreApplication.translate(
        "guide_dialog", "{day} · {start}–{end} · {duration} min"
    ).format(day=day, start=f"{start:%H:%M}", end=end, duration=duration)


def format_short_time(event, now):
    start = datetime.fromtimestamp(event["start"])
    stop = datetime.fromtimestamp(event["stop"])
    today = datetime.fromtimestamp(now).date()
    end = stop.strftime("%H:%M")
    if event["start"] <= now < event["stop"]:
        return QCoreApplication.translate("guide_dialog", "Now · {start}–{end}").format(
            start=f"{start:%H:%M}", end=end
        )
    if start.date() == today:
        return f"{start:%H:%M}–{end}"
    return f"{format_day_label(start, today)} · {start:%H:%M}–{end}"


class EpgTimeline(QAbstractScrollArea):
    """Multi-channel horizontal EPG grid with sticky channel column and time ruler."""
    CHANNEL_WIDTH = 210
    HEADER_HEIGHT = 34
    ROW_HEIGHT = 56
    PIXELS_PER_MINUTE = 4.0
    LOGO_WIDTH = 36
    LOGO_HEIGHT = 22

    selection_changed = Signal(str, object)
    tune_requested = Signal(str)

    def __init__(self, parent=None, *, clock=time.time, logo_store=None, service_refs=None):
        super().__init__(parent)
        self._clock = clock
        self.logo_store = logo_store
        self.service_refs = dict(service_refs) if service_refs else {}
        self.catalogue = []
        self.cache = {}
        self.active_channel = ""
        self.now = clock()
        self.origin = self._floor_half_hour(self.now - 1800)
        self.span_seconds = (EPG_WINDOW_HOURS + 1) * 3600
        self.selected_channel = ""
        self.selected_start = None
        self._hovered = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.viewport().setMouseTracking(True)
        self.setAccessibleName(self.tr("TV Guide timeline"))
        self.horizontalScrollBar().setSingleStep(60)
        self.verticalScrollBar().setSingleStep(self.ROW_HEIGHT)

    @staticmethod
    def _floor_half_hour(timestamp):
        return (int(timestamp) // 1800) * 1800

    @property
    def px_per_second(self):
        return self.PIXELS_PER_MINUTE / 60.0

    def _content_width(self):
        return round(self.span_seconds * self.px_per_second)

    def _content_height(self):
        return len(self.catalogue) * self.ROW_HEIGHT

    def _grid_width(self):
        return max(1, self.viewport().width() - self.CHANNEL_WIDTH)

    def _grid_height(self):
        return max(1, self.viewport().height() - self.HEADER_HEIGHT)

    def _update_scrollbars(self):
        h_max = max(0, self._content_width() - self._grid_width())
        v_max = max(0, self._content_height() - self._grid_height())
        hbar = self.horizontalScrollBar()
        vbar = self.verticalScrollBar()
        hbar.setRange(0, h_max)
        hbar.setPageStep(self._grid_width())
        vbar.setRange(0, v_max)
        vbar.setPageStep(self._grid_height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_scrollbars()

    def set_data(self, catalogue, cache, active_channel, now, *, keep_origin=True):
        self.catalogue = list(catalogue)
        self.cache = cache
        self.active_channel = active_channel
        self.now = now
        new_origin = self._floor_half_hour(now - 1800)
        if not keep_origin or abs(new_origin - self.origin) >= 1800:
            delta_px = round((new_origin - self.origin) * self.px_per_second)
            self.origin = new_origin
            if keep_origin:
                self.horizontalScrollBar().setValue(max(0, self.horizontalScrollBar().value() - delta_px))
        self._update_scrollbars()
        self._reconcile_selection()
        self.viewport().update()

    def set_logo_store(self, logo_store, service_refs=None):
        self.logo_store = logo_store
        if service_refs is not None:
            self.service_refs = dict(service_refs)
        self.viewport().update()

    def _channel_events(self, uuid):
        horizon = self.origin + self.span_seconds
        return [e for e in self.cache.get(uuid, []) if e["stop"] > self.origin and e["start"] < horizon]

    def _reconcile_selection(self):
        uuids = [uuid for uuid, _name in self.catalogue]
        if not uuids:
            self.selected_channel = ""
            self.selected_start = None
            return
        if self.selected_channel not in uuids:
            self.selected_channel = self.active_channel if self.active_channel in uuids else uuids[0]
            self.selected_start = None
        events = self._channel_events(self.selected_channel)
        if self.selected_start is not None:
            match = next((e for e in events if e["start"] == self.selected_start), None)
            if match is not None:
                return
        current, following = current_next(events, self.now)
        chosen = current or following or (events[0] if events else None)
        self.selected_start = chosen["start"] if chosen else None

    def selected_item(self):
        if not self.selected_channel:
            return "", None
        events = self._channel_events(self.selected_channel)
        if self.selected_start is not None:
            for event in events:
                if event["start"] == self.selected_start:
                    return self.selected_channel, event
        current, following = current_next(events, self.now)
        chosen = current or following or (events[0] if events else None)
        return self.selected_channel, chosen

    def select_channel(self, channel_uuid, *, scroll=True):
        uuids = [uuid for uuid, _name in self.catalogue]
        if channel_uuid not in uuids:
            channel_uuid = self.active_channel if self.active_channel in uuids else (uuids[0] if uuids else "")
        self.selected_channel = channel_uuid
        events = self._channel_events(channel_uuid) if channel_uuid else []
        current, following = current_next(events, self.now)
        chosen = current or following or (events[0] if events else None)
        self.selected_start = chosen["start"] if chosen else None
        if scroll and channel_uuid in uuids:
            self._scroll_row_visible(uuids.index(channel_uuid))
        self.viewport().update()
        self.selection_changed.emit(self.selected_channel, chosen)

    def _scroll_row_visible(self, row):
        top = row * self.ROW_HEIGHT
        bottom = top + self.ROW_HEIGHT
        vbar = self.verticalScrollBar()
        if top < vbar.value():
            vbar.setValue(top)
        elif bottom > vbar.value() + self._grid_height():
            vbar.setValue(max(0, bottom - self._grid_height()))

    def _scroll_event_visible(self, event):
        if event is None:
            return
        x1 = round((event["start"] - self.origin) * self.px_per_second)
        x2 = round((event["stop"] - self.origin) * self.px_per_second)
        hbar = self.horizontalScrollBar()
        view_w = self._grid_width()
        if x1 < hbar.value():
            hbar.setValue(max(0, x1 - 24))
        elif x2 > hbar.value() + view_w and x1 > hbar.value() + view_w - 80:
            hbar.setValue(max(0, x1 - 24))

    def scroll_to_time(self, timestamp):
        x = round((timestamp - self.origin) * self.px_per_second) - 48
        hbar = self.horizontalScrollBar()
        hbar.setValue(max(hbar.minimum(), min(hbar.maximum(), x)))
        self.viewport().update()

    def step_hours(self, delta_hours):
        delta_px = round(delta_hours * 3600 * self.px_per_second)
        hbar = self.horizontalScrollBar()
        hbar.setValue(max(hbar.minimum(), min(hbar.maximum(), hbar.value() + delta_px)))
        self.viewport().update()

    def _time_to_x(self, timestamp):
        return self.CHANNEL_WIDTH + (timestamp - self.origin) * self.px_per_second - self.horizontalScrollBar().value()

    def _hit_test(self, pos):
        x, y = pos.x(), pos.y()
        if y < self.HEADER_HEIGHT or not self.catalogue:
            return None, None, None
        row = (y - self.HEADER_HEIGHT + self.verticalScrollBar().value()) // self.ROW_HEIGHT
        if not 0 <= row < len(self.catalogue):
            return None, None, None
        uuid = self.catalogue[row][0]
        if x < self.CHANNEL_WIDTH:
            return "channel", uuid, None
        timestamp = self.origin + (x - self.CHANNEL_WIDTH + self.horizontalScrollBar().value()) / self.px_per_second
        for event in self._channel_events(uuid):
            if event["start"] <= timestamp < event["stop"]:
                return "event", uuid, event
        return "empty", uuid, None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            kind, uuid, programme = self._hit_test(event.position().toPoint())
            if uuid is not None:
                if kind == "event" and programme is not None:
                    self.selected_channel = uuid
                    self.selected_start = programme["start"]
                    self.viewport().update()
                    self.selection_changed.emit(uuid, programme)
                else:
                    self.select_channel(uuid, scroll=False)
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            _kind, uuid, programme = self._hit_test(event.position().toPoint())
            if uuid is not None:
                if programme is not None:
                    self.selected_channel = uuid
                    self.selected_start = programme["start"]
                    self.viewport().update()
                    self.selection_changed.emit(uuid, programme)
                else:
                    self.select_channel(uuid, scroll=False)
                self.tune_requested.emit(uuid)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        kind, uuid, programme = self._hit_test(pos)
        key = (uuid, programme["start"]) if kind == "event" and programme is not None else None
        if key != self._hovered:
            self._hovered = key
            self.viewport().update()
        if kind in ("event", "channel"):
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().unsetCursor()
        if kind == "event" and programme is not None:
            lines = [format_short_time(programme, self.now), programme["title"]]
            if programme.get("subtitle"):
                lines.append(programme["subtitle"])
            tip = "<qt>" + "<br>".join(html.escape(line) for line in lines) + "</qt>"
            QToolTip.showText(self.viewport().mapToGlobal(pos), tip, self.viewport())
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hovered is not None:
            self._hovered = None
            self.viewport().update()
        self.viewport().unsetCursor()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            delta = event.angleDelta().y() or event.angleDelta().x()
            hbar = self.horizontalScrollBar()
            hbar.setValue(hbar.value() - delta)
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event):
        if not self.catalogue:
            super().keyPressEvent(event)
            return
        key = event.key()
        uuids = [uuid for uuid, _name in self.catalogue]
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.selected_channel:
                self.tune_requested.emit(self.selected_channel)
                event.accept()
                return
        elif key == Qt.Key.Key_Home:
            self.scroll_to_time(self.now)
            event.accept()
            return
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            row = uuids.index(self.selected_channel) if self.selected_channel in uuids else 0
            new_row = max(0, min(len(uuids) - 1, row + (1 if key == Qt.Key.Key_Down else -1)))
            target_uuid = uuids[new_row]
            _, current_event = self.selected_item()
            anchor_time = ((current_event["start"] + current_event["stop"]) / 2
                           if current_event is not None else self.now)
            events = self._channel_events(target_uuid)
            chosen = next((e for e in events if e["start"] <= anchor_time < e["stop"]), None)
            if chosen is None and events:
                chosen = min(events, key=lambda e: abs(e["start"] - anchor_time))
            self.selected_channel = target_uuid
            self.selected_start = chosen["start"] if chosen else None
            self._scroll_row_visible(new_row)
            self._scroll_event_visible(chosen)
            self.viewport().update()
            self.selection_changed.emit(target_uuid, chosen)
            event.accept()
            return
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            if self.selected_channel not in uuids:
                self.select_channel(uuids[0])
                event.accept()
                return
            events = self._channel_events(self.selected_channel)
            if events:
                index = next((i for i, e in enumerate(events) if e["start"] == self.selected_start), 0)
                new_index = max(0, min(len(events) - 1, index + (1 if key == Qt.Key.Key_Right else -1)))
                chosen = events[new_index]
                self.selected_start = chosen["start"]
                self._scroll_event_visible(chosen)
                self.viewport().update()
                self.selection_changed.emit(self.selected_channel, chosen)
            event.accept()
            return
        super().keyPressEvent(event)

    @staticmethod
    def _blend(base, overlay, alpha):
        return QColor(
            round(base.red() * (1 - alpha) + overlay.red() * alpha),
            round(base.green() * (1 - alpha) + overlay.green() * alpha),
            round(base.blue() * (1 - alpha) + overlay.blue() * alpha),
        )

    def paintEvent(self, event):
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        vw, vh = self.viewport().width(), self.viewport().height()
        window_bg = palette.color(QPalette.ColorRole.Window)
        base_bg = palette.color(QPalette.ColorRole.Base)
        alt_bg = palette.color(QPalette.ColorRole.AlternateBase)
        card_bg = palette.color(QPalette.ColorRole.Button)
        fg = palette.color(QPalette.ColorRole.Text)
        dim = palette.color(QPalette.ColorRole.PlaceholderText)
        accent = palette.color(QPalette.ColorRole.Highlight)
        border = QColor(fg)
        border.setAlphaF(0.14)
        grid_line = QColor(fg)
        grid_line.setAlphaF(0.08)

        painter.fillRect(0, 0, vw, vh, base_bg)
        if not self.catalogue:
            painter.setPen(dim)
            painter.drawText(QRect(0, 0, vw, vh), Qt.AlignmentFlag.AlignCenter,
                             self.tr("No favourite channels yet. Set up channels in Preferences."))
            return

        hscroll = self.horizontalScrollBar().value()
        vscroll = self.verticalScrollBar().value()
        vis_start = self.origin + hscroll / self.px_per_second
        vis_end = vis_start + self._grid_width() / self.px_per_second
        first_row = max(0, vscroll // self.ROW_HEIGHT)
        last_row = min(len(self.catalogue) - 1, (vscroll + self._grid_height()) // self.ROW_HEIGHT + 1)

        base_font = self.font()
        bold_font = QFont(base_font)
        bold_font.setWeight(QFont.Weight.Bold)
        sub_font = QFont(base_font)
        if sub_font.pointSizeF() > 1:
            sub_font.setPointSizeF(max(8.0, sub_font.pointSizeF() - 1.0))
        bold_metrics = QFontMetrics(bold_font)
        sub_metrics = QFontMetrics(sub_font)

        # 1. Programme grid area
        grid_rect = QRect(self.CHANNEL_WIDTH, self.HEADER_HEIGHT, vw - self.CHANNEL_WIDTH, vh - self.HEADER_HEIGHT)
        painter.save()
        painter.setClipRect(grid_rect)

        # Vertical 30-minute grid lines
        tick = self._floor_half_hour(vis_start)
        painter.setPen(QPen(grid_line, 1))
        while tick <= vis_end + 1800:
            x = round(self._time_to_x(tick))
            if x >= self.CHANNEL_WIDTH:
                painter.drawLine(x, self.HEADER_HEIGHT, x, vh)
            tick += 1800

        # Channel rows and programme blocks
        for row in range(first_row, last_row + 1):
            uuid, _name = self.catalogue[row]
            row_y = self.HEADER_HEIGHT + row * self.ROW_HEIGHT - vscroll
            if uuid == self.active_channel:
                wash = QColor(accent)
                wash.setAlphaF(0.05)
                painter.fillRect(self.CHANNEL_WIDTH, row_y, vw - self.CHANNEL_WIDTH, self.ROW_HEIGHT, wash)
            painter.setPen(QPen(grid_line, 1))
            painter.drawLine(self.CHANNEL_WIDTH, row_y + self.ROW_HEIGHT - 1, vw, row_y + self.ROW_HEIGHT - 1)

            events = self._channel_events(uuid)
            if not events:
                painter.setFont(base_font)
                painter.setPen(dim)
                painter.drawText(
                    QRectF(self.CHANNEL_WIDTH + 16, row_y, max(40, vw - self.CHANNEL_WIDTH - 24), self.ROW_HEIGHT),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    self.tr("No programme information yet"),
                )
                continue

            for programme in events:
                if programme["stop"] <= vis_start or programme["start"] >= vis_end:
                    continue
                x1 = self._time_to_x(programme["start"])
                x2 = self._time_to_x(programme["stop"])
                rect = QRectF(x1 + 2, row_y + 4, max(8.0, x2 - x1 - 4), self.ROW_HEIGHT - 8)
                is_live = programme["start"] <= self.now < programme["stop"]
                is_selected = uuid == self.selected_channel and programme["start"] == self.selected_start
                is_hovered = self._hovered == (uuid, programme["start"])

                if is_selected:
                    fill = self._blend(card_bg, accent, 0.22)
                    stroke = QPen(accent, 2)
                elif is_live:
                    fill = self._blend(card_bg, accent, 0.10 if not is_hovered else 0.16)
                    live_border = QColor(accent)
                    live_border.setAlphaF(0.55)
                    stroke = QPen(live_border, 1)
                else:
                    fill = self._blend(card_bg, fg, 0.05) if is_hovered else card_bg
                    stroke = QPen(border, 1)

                painter.setPen(stroke)
                painter.setBrush(fill)
                painter.drawRoundedRect(rect, 6, 6)

                if is_live and rect.width() > 14:
                    duration = max(1.0, programme["stop"] - programme["start"])
                    frac = max(0.0, min(1.0, (self.now - programme["start"]) / duration))
                    bar_w = max(4.0, (rect.width() - 8) * frac)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(accent)
                    painter.drawRoundedRect(QRectF(rect.left() + 4, rect.bottom() - 5, bar_w, 3), 1.5, 1.5)

                text_left = max(rect.left() + 8, self.CHANNEL_WIDTH + 8)
                text_right = min(rect.right() - 8, vw - 4)
                text_width = text_right - text_left
                if text_width >= 20:
                    painter.setFont(bold_font)
                    painter.setPen(fg)
                    title_y = rect.top() + 5
                    painter.drawText(
                        QRectF(text_left, title_y, text_width, bold_metrics.height()),
                        int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                        bold_metrics.elidedText(programme["title"], Qt.TextElideMode.ElideRight, int(text_width)),
                    )
                    start_s = datetime.fromtimestamp(programme["start"]).strftime("%H:%M")
                    stop_s = datetime.fromtimestamp(programme["stop"]).strftime("%H:%M")
                    meta = f"{start_s}–{stop_s}"
                    if programme.get("subtitle"):
                        meta += " · " + programme["subtitle"]
                    painter.setFont(sub_font)
                    painter.setPen(dim)
                    painter.drawText(
                        QRectF(text_left, title_y + bold_metrics.height() + 1, text_width, sub_metrics.height()),
                        int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                        sub_metrics.elidedText(meta, Qt.TextElideMode.ElideRight, int(text_width)),
                    )

        # Vertical "Now" line
        now_x = self._time_to_x(self.now)
        if self.CHANNEL_WIDTH <= now_x <= vw:
            painter.setPen(QPen(accent, 2))
            painter.drawLine(round(now_x), self.HEADER_HEIGHT, round(now_x), vh)
        painter.restore()

        # 2. Left sticky channel column
        channel_rect = QRect(0, self.HEADER_HEIGHT, self.CHANNEL_WIDTH, vh - self.HEADER_HEIGHT)
        painter.save()
        painter.setClipRect(channel_rect)
        painter.fillRect(channel_rect, alt_bg)
        num_width = QFontMetrics(base_font).horizontalAdvance("999")
        show_logos = self.logo_store is not None and self.logo_store.available()
        dark_ui = alt_bg.lightness() < 128
        for row in range(first_row, last_row + 1):
            uuid, name = self.catalogue[row]
            row_y = self.HEADER_HEIGHT + row * self.ROW_HEIGHT - vscroll
            if uuid == self.selected_channel:
                tint = QColor(accent if uuid == self.active_channel else fg)
                tint.setAlphaF(0.10 if uuid == self.active_channel else 0.06)
                painter.fillRect(0, row_y, self.CHANNEL_WIDTH, self.ROW_HEIGHT, tint)
            if uuid == self.active_channel:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(accent)
                painter.drawRoundedRect(QRectF(4, row_y + 10, 4, self.ROW_HEIGHT - 20), 2, 2)
            painter.setFont(base_font)
            painter.setPen(dim)
            painter.drawText(
                QRectF(12, row_y, num_width, self.ROW_HEIGHT),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                str(row + 1),
            )
            if show_logos:
                logo_x = 12 + num_width + 8
                logo_y = row_y + (self.ROW_HEIGHT - self.LOGO_HEIGHT) / 2.0
                pixmap = self.logo_store.pixmap(self.service_refs.get(uuid, ""), name, dark_ui=dark_ui)
                draw_logo_pixmap(painter, QRectF(logo_x, logo_y, self.LOGO_WIDTH, self.LOGO_HEIGHT), pixmap)
                name_x = logo_x + self.LOGO_WIDTH + 8
            else:
                name_x = 12 + num_width + 10
            name_w = self.CHANNEL_WIDTH - name_x - 10
            painter.setFont(bold_font)
            painter.setPen(fg)
            painter.drawText(
                QRectF(name_x, row_y, name_w, self.ROW_HEIGHT),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                bold_metrics.elidedText(name, Qt.TextElideMode.ElideRight, int(name_w)),
            )
            painter.setPen(QPen(grid_line, 1))
            painter.drawLine(0, row_y + self.ROW_HEIGHT - 1, self.CHANNEL_WIDTH, row_y + self.ROW_HEIGHT - 1)
        painter.setPen(QPen(border, 1))
        painter.drawLine(self.CHANNEL_WIDTH - 1, self.HEADER_HEIGHT, self.CHANNEL_WIDTH - 1, vh)
        painter.restore()

        # 3. Top sticky time ruler
        ruler_rect = QRect(self.CHANNEL_WIDTH, 0, vw - self.CHANNEL_WIDTH, self.HEADER_HEIGHT)
        painter.save()
        painter.setClipRect(ruler_rect)
        painter.fillRect(ruler_rect, window_bg)
        today = datetime.fromtimestamp(self.now).date()
        tick = self._floor_half_hour(vis_start)
        first_visible_tick = True
        while tick <= vis_end + 1800:
            x = round(self._time_to_x(tick))
            dt = datetime.fromtimestamp(tick)
            show_day = first_visible_tick or (dt.hour == 0 and dt.minute == 0)
            label = f"{format_day_label(dt, today)} {dt:%H:%M}" if show_day else dt.strftime("%H:%M")
            if x >= self.CHANNEL_WIDTH - 4:
                painter.setPen(QPen(border, 1))
                painter.drawLine(x, self.HEADER_HEIGHT - 6, x, self.HEADER_HEIGHT)
                painter.setFont(bold_font if show_day else base_font)
                painter.setPen(fg if show_day else dim)
                painter.drawText(
                    QRectF(max(x + 6, self.CHANNEL_WIDTH + 6), 0, 160, self.HEADER_HEIGHT),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    label,
                )
                first_visible_tick = False
            tick += 1800
        if self.CHANNEL_WIDTH <= now_x <= vw:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(now_x - 3, self.HEADER_HEIGHT - 8, 6, 8), 3, 3)
        painter.setPen(QPen(border, 1))
        painter.drawLine(self.CHANNEL_WIDTH, self.HEADER_HEIGHT - 1, vw, self.HEADER_HEIGHT - 1)
        painter.restore()

        # 4. Top-left corner header
        painter.fillRect(0, 0, self.CHANNEL_WIDTH, self.HEADER_HEIGHT, window_bg)
        painter.setFont(bold_font)
        painter.setPen(dim)
        painter.drawText(
            QRectF(14, 0, self.CHANNEL_WIDTH - 20, self.HEADER_HEIGHT),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self.tr("Channels"),
        )
        painter.setPen(QPen(border, 1))
        painter.drawLine(0, self.HEADER_HEIGHT - 1, self.CHANNEL_WIDTH, self.HEADER_HEIGHT - 1)
        painter.drawLine(self.CHANNEL_WIDTH - 1, 0, self.CHANNEL_WIDTH - 1, self.HEADER_HEIGHT)


class SearchResultDelegate(QStyledItemDelegate):
    """Two-line Adwaita row for TV Guide search / genre matches."""
    def __init__(self, parent=None, *, clock=time.time):
        super().__init__(parent)
        self._clock = clock

    def sizeHint(self, option, index):
        metrics = QFontMetrics(option.font)
        return QSize(option.rect.width(), metrics.height() * 2 + 20)

    def paint(self, painter, option, index):
        match = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(match, dict):
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = option.palette
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hovered:
            bg = QColor(palette.color(QPalette.ColorRole.WindowText))
            bg.setAlphaF(0.14 if selected else 0.06)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(QRectF(option.rect.adjusted(2, 2, -2, -2)), 6, 6)

        rect = option.rect.adjusted(12, 8, -12, -8)
        base_font = option.font
        bold_font = QFont(base_font)
        bold_font.setWeight(QFont.Weight.Bold)
        metrics = QFontMetrics(base_font)
        bold_metrics = QFontMetrics(bold_font)
        fg = palette.color(QPalette.ColorRole.Text)
        dim = palette.color(QPalette.ColorRole.PlaceholderText)
        accent = palette.color(QPalette.ColorRole.Highlight)

        programme = match["event"]
        time_text = format_short_time(programme, self._clock())
        time_w = metrics.horizontalAdvance(time_text) + 12

        # Top line: title on left, time on right
        painter.setFont(bold_font)
        painter.setPen(fg)
        title_w = max(40, rect.width() - time_w)
        painter.drawText(
            QRectF(rect.left(), rect.top(), title_w, bold_metrics.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            bold_metrics.elidedText(programme["title"], Qt.TextElideMode.ElideRight, title_w),
        )
        painter.setFont(bold_font if match["live"] else base_font)
        painter.setPen(accent if match["live"] else dim)
        painter.drawText(
            QRectF(rect.right() - time_w, rect.top(), time_w, bold_metrics.height()),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            time_text,
        )

        # Second line: channel number & name · subtitle · genre
        meta_parts = [f"{match['channel_number']} · {match['channel_name']}"]
        if programme.get("subtitle"):
            meta_parts.append(programme["subtitle"])
        genres = event_genres(programme)
        if genres:
            meta_parts.append(genres[0])
        meta = " · ".join(meta_parts)
        painter.setFont(base_font)
        painter.setPen(dim)
        painter.drawText(
            QRectF(rect.left(), rect.top() + bold_metrics.height() + 3, rect.width(), metrics.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            metrics.elidedText(meta, Qt.TextElideMode.ElideRight, rect.width()),
        )
        painter.restore()


class ProgrammeDetailsPane(QFrame):
    """Full programme metadata, genre badges, synopsis and one-click Watch action."""
    tune_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("guideDetails")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setMinimumHeight(170)
        self.channel_uuid = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.channel_label = QLabel()
        self.channel_label.setObjectName("title")
        self.channel_label.setTextFormat(Qt.TextFormat.PlainText)
        self.live_badge = QLabel(self.tr("LIVE"))
        self.live_badge.setProperty("badge", "live")
        self.live_badge.setVisible(False)
        self.time_label = QLabel()
        self.time_label.setProperty("dim", True)
        self.time_label.setTextFormat(Qt.TextFormat.PlainText)
        self.genre_layout = QHBoxLayout()
        self.genre_layout.setContentsMargins(0, 0, 0, 0)
        self.genre_layout.setSpacing(6)
        self.genre_badges = []
        self.watch_button = QPushButton(self.tr("Watch"))
        self.watch_button.setProperty("suggested", True)
        self.watch_button.setAccessibleName(self.tr("Watch channel"))
        self.watch_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.watch_button.clicked.connect(self._watch)

        header.addWidget(self.channel_label)
        header.addWidget(self.live_badge)
        header.addWidget(self.time_label)
        header.addLayout(self.genre_layout)
        header.addStretch(1)
        header.addWidget(self.watch_button)
        layout.addLayout(header)

        self.title_label = QLabel()
        self.title_label.setObjectName("title")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setWordWrap(True)
        title_font = QFont(self.title_label.font())
        if title_font.pointSizeF() > 0:
            title_font.setPointSizeF(title_font.pointSizeF() + 2.0)
        self.title_label.setFont(title_font)
        layout.addWidget(self.title_label)

        self.subtitle_label = QLabel()
        self.subtitle_label.setProperty("dim", True)
        self.subtitle_label.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setVisible(False)
        layout.addWidget(self.subtitle_label)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.synopsis = QPlainTextEdit()
        self.synopsis.setObjectName("synopsis")
        self.synopsis.setReadOnly(True)
        self.synopsis.setFrameShape(QFrame.Shape.NoFrame)
        self.synopsis.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.synopsis.setAccessibleName(self.tr("Programme description"))
        layout.addWidget(self.synopsis, 1)

        self.show_programme("", "", 0, None, time.time(), active_channel="")

    def _watch(self):
        if self.channel_uuid:
            self.tune_requested.emit(self.channel_uuid)

    def _set_genres(self, genres):
        while self.genre_badges:
            badge = self.genre_badges.pop()
            self.genre_layout.removeWidget(badge)
            badge.deleteLater()
        for label in genres[:3]:
            badge = QLabel(label)
            badge.setTextFormat(Qt.TextFormat.PlainText)
            badge.setProperty("badge", True)
            self.genre_layout.addWidget(badge)
            self.genre_badges.append(badge)

    def show_programme(self, channel_uuid, channel_name, channel_number, event, now, *, active_channel=""):
        self.channel_uuid = channel_uuid
        if not channel_uuid:
            self.channel_label.setText("")
            self.live_badge.setVisible(False)
            self.time_label.setText("")
            self._set_genres([])
            self.title_label.setText(self.tr("No programme selected"))
            self.subtitle_label.setVisible(False)
            self.progress.setVisible(False)
            self.synopsis.setPlainText(self.tr("Select a programme in the TV Guide to read its full description."))
            self.watch_button.setVisible(False)
            return

        self.channel_label.setText(f"{channel_number} · {channel_name}" if channel_number else channel_name)
        watching = bool(active_channel and channel_uuid == active_channel)
        self.watch_button.setVisible(True)
        self.watch_button.setText(self.tr("Watching") if watching else self.tr("Watch"))
        self.watch_button.setEnabled(not watching)
        self.watch_button.setToolTip(
            self.tr("Currently watching {channel}").format(channel=channel_name)
            if watching
            else self.tr("Tune to {channel}").format(channel=channel_name)
        )

        if event is None:
            self.live_badge.setVisible(False)
            self.time_label.setText(self.tr("No schedule yet"))
            self._set_genres([])
            self.title_label.setText(self.tr("Programme information unavailable"))
            self.subtitle_label.setVisible(False)
            self.progress.setVisible(False)
            self.synopsis.setPlainText(self.tr("Broadcast EPG appears shortly after tuning a channel on this multiplex."))
            return

        live = event["start"] <= now < event["stop"]
        self.live_badge.setVisible(live)
        self.time_label.setText(format_event_schedule(event, now))
        self._set_genres(event_genres(event))
        self.title_label.setText(event["title"])
        subtitle = event.get("subtitle", "")
        self.subtitle_label.setText(subtitle)
        self.subtitle_label.setVisible(bool(subtitle))
        if live:
            duration = max(1.0, event["stop"] - event["start"])
            value = round(max(0.0, min(1.0, (now - event["start"]) / duration)) * 1000)
            self.progress.setValue(value)
            self.progress.setVisible(True)
        else:
            self.progress.setVisible(False)
        text = event_synopsis(event)
        self.synopsis.setPlainText(text or self.tr("No programme description available."))


class GuideDialog(QDialog):
    """Modeless multi-channel TV Guide window with timeline, search and synopses."""
    tune_requested = Signal(str)

    def __init__(self, guide, catalogue, active_channel="", parent=None, *, clock=time.time,
                 logo_store=None, service_refs=None):
        super().__init__(parent)
        self.guide = guide
        self._clock = clock
        self.logo_store = logo_store
        self.service_refs = dict(service_refs) if service_refs else {}
        self.catalogue = list(catalogue)
        self.active_channel = active_channel
        self._current_selection = ("", None)
        self._updating_genres = False

        self.setWindowTitle(self.tr("TV Guide – SAT-IP Desktop"))
        self.setMinimumSize(640, 460)
        self.resize(980, 680)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top toolbar
        toolbar_widget = QWidget()
        toolbar = QHBoxLayout(toolbar_widget)
        toolbar.setContentsMargins(12, 10, 12, 10)
        toolbar.setSpacing(8)

        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr("Search programmes, descriptions or channels…"))
        self.search.setAccessibleName(self.tr("Search TV Guide"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(symbolic_icon("system-search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._filter_changed)
        self.search.installEventFilter(self)
        toolbar.addWidget(self.search, 1)

        self.genre_filter = QComboBox()
        self.genre_filter.setAccessibleName(self.tr("Filter by genre"))
        self.genre_filter.setMinimumWidth(160)
        self.genre_filter.addItem(self.tr("All genres"), None)
        self.genre_filter.currentIndexChanged.connect(self._filter_changed)
        toolbar.addWidget(self.genre_filter)

        self.time_controls = QWidget()
        time_row = QHBoxLayout(self.time_controls)
        time_row.setContentsMargins(0, 0, 0, 0)
        time_row.setSpacing(4)
        self.earlier_button = icon_button(self.tr("Earlier (2 hours)"), "go-previous")
        self.earlier_button.clicked.connect(lambda: self.timeline.step_hours(-2))
        self.now_button = QPushButton(self.tr("Now"))
        self.now_button.setToolTip(self.tr("Jump to current time"))
        self.now_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.now_button.clicked.connect(self.jump_to_now)
        self.tonight_button = QPushButton(self.tr("Tonight"))
        self.tonight_button.setToolTip(self.tr("Jump to 20:00 prime time"))
        self.tonight_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tonight_button.clicked.connect(self.jump_to_tonight)
        self.tomorrow_button = QPushButton(self.tr("Tomorrow"))
        self.tomorrow_button.setToolTip(self.tr("Jump to tomorrow morning (08:00)"))
        self.tomorrow_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tomorrow_button.clicked.connect(self.jump_to_tomorrow)
        self.later_button = icon_button(self.tr("Later (2 hours)"), "go-next")
        self.later_button.clicked.connect(lambda: self.timeline.step_hours(2))
        for control in (self.earlier_button, self.now_button, self.tonight_button,
                        self.tomorrow_button, self.later_button):
            time_row.addWidget(control)
        toolbar.addWidget(self.time_controls)

        self.refresh_button = icon_button(self.tr("Refresh programme guide"), "view-refresh")
        self.refresh_button.clicked.connect(self._request_refresh)
        toolbar.addWidget(self.refresh_button)
        root.addWidget(toolbar_widget)

        # Main vertical splitter: timeline/search view above, details pane below
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)

        self.stack = QStackedWidget()
        self.timeline = EpgTimeline(self, clock=clock, logo_store=self.logo_store, service_refs=self.service_refs)
        self.timeline.selection_changed.connect(self._on_timeline_selected)
        self.timeline.tune_requested.connect(self._emit_tune)
        self.stack.addWidget(self.timeline)

        search_page = QWidget()
        search_layout = QVBoxLayout(search_page)
        search_layout.setContentsMargins(12, 6, 12, 6)
        search_layout.setSpacing(6)
        self.results_status = QLabel()
        self.results_status.setProperty("dim", True)
        self.results_status.setTextFormat(Qt.TextFormat.PlainText)
        search_layout.addWidget(self.results_status)
        self.results_list = QListWidget()
        self.results_list.setAccessibleName(self.tr("Matching programmes"))
        self.results_list.setItemDelegate(SearchResultDelegate(self.results_list, clock=clock))
        self.results_list.setUniformItemSizes(True)
        self.results_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.results_list.setMouseTracking(True)
        self.results_list.currentItemChanged.connect(self._on_search_selected)
        self.results_list.itemDoubleClicked.connect(self._on_search_activated)
        self.results_list.itemActivated.connect(self._on_search_activated)
        search_layout.addWidget(self.results_list, 1)
        self.stack.addWidget(search_page)

        self.splitter.addWidget(self.stack)

        self.details = ProgrammeDetailsPane(self)
        self.details.tune_requested.connect(self._emit_tune)
        self.splitter.addWidget(self.details)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([440, 200])
        root.addWidget(self.splitter, 1)

        find_action = QAction(self, shortcut=QKeySequence("Ctrl+F"), triggered=self.focus_search)
        self.addAction(find_action)

        self.clock_timer = QTimer(self)
        self.clock_timer.setInterval(30_000)
        self.clock_timer.timeout.connect(self.refresh_view)
        self.guide.catalogue_changed.connect(self._on_catalogue_changed)
        self.refresh_view(keep_origin=False)

    def _request_refresh(self):
        if hasattr(self.guide, "request_refresh"):
            self.guide.request_refresh()
        self.refresh_view()

    def _emit_tune(self, channel_uuid):
        if channel_uuid:
            self.tune_requested.emit(channel_uuid)

    def _channel_meta(self, channel_uuid):
        for number, (uuid, name) in enumerate(self.catalogue, start=1):
            if uuid == channel_uuid:
                return number, name
        return 0, ""

    def _is_filtering(self):
        return bool(self.search.text().strip()) or self.genre_filter.currentData() is not None

    def _populate_genre_filter(self):
        now = self._clock()
        present = set()
        for uuid, _name in self.catalogue:
            for event in self.guide.for_channel(uuid):
                if event["stop"] > now:
                    for code in event.get("genre", []):
                        major = genre_major_code(code)
                        if major in DVB_GENRE_MAJORS:
                            present.add(major)
        selected = self.genre_filter.currentData()
        desired = [(None, self.tr("All genres"))] + [
            (m, QCoreApplication.translate("epg", DVB_GENRE_MAJORS[m])) for m in sorted(present)
        ]
        if selected is not None and selected not in present and selected in DVB_GENRE_MAJORS:
            desired.append((selected, QCoreApplication.translate("epg", DVB_GENRE_MAJORS[selected])))
        current = [(self.genre_filter.itemData(i), self.genre_filter.itemText(i))
                   for i in range(self.genre_filter.count())]
        if current == desired:
            return
        self._updating_genres = True
        self.genre_filter.blockSignals(True)
        self.genre_filter.clear()
        for value, label in desired:
            self.genre_filter.addItem(label, value)
        index = self.genre_filter.findData(selected)
        self.genre_filter.setCurrentIndex(max(0, index))
        self.genre_filter.blockSignals(False)
        self._updating_genres = False

    def _on_catalogue_changed(self):
        if self.isVisible():
            self.refresh_view()

    def set_catalogue(self, catalogue, active_channel=None, *, service_refs=None):
        self.catalogue = list(catalogue)
        if active_channel is not None:
            self.active_channel = active_channel
        if service_refs is not None:
            self.service_refs = dict(service_refs)
            self.timeline.set_logo_store(self.logo_store, self.service_refs)
        self.refresh_view()

    def set_logo_store(self, logo_store, service_refs=None):
        self.logo_store = logo_store
        if service_refs is not None:
            self.service_refs = dict(service_refs)
        self.timeline.set_logo_store(self.logo_store, self.service_refs)

    def set_active_channel(self, channel_uuid):
        if self.active_channel == channel_uuid:
            return
        self.active_channel = channel_uuid
        self.timeline.active_channel = channel_uuid
        self.timeline.viewport().update()
        uuid, event = self._current_selection
        self._show_details(uuid, event)

    def open_for_channel(self, channel_uuid=""):
        if channel_uuid:
            self.active_channel = channel_uuid
        self.refresh_view(keep_origin=False)
        self.timeline.select_channel(channel_uuid or self.active_channel)
        self.jump_to_now()
        if hasattr(self.guide, "request_refresh"):
            self.guide.request_refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def refresh_view(self, *, keep_origin=True):
        now = self._clock()
        self._populate_genre_filter()
        self.timeline.set_data(self.catalogue, self.guide.cache, self.active_channel, now, keep_origin=keep_origin)
        filtering = self._is_filtering()
        self.time_controls.setVisible(not filtering)
        self.stack.setCurrentIndex(1 if filtering else 0)
        if filtering:
            self._populate_search_results(now)
        else:
            uuid, event = self.timeline.selected_item()
            self._show_details(uuid, event)

    def _filter_changed(self):
        if not self._updating_genres:
            self.refresh_view()

    def _populate_search_results(self, now):
        previous_key = (self._current_selection[0],
                        self._current_selection[1]["start"] if self._current_selection[1] else None)
        matches = search_events(
            self.catalogue,
            self.guide.cache,
            self.search.text(),
            now,
            genre_major=self.genre_filter.currentData(),
        )
        self.results_list.blockSignals(True)
        self.results_list.clear()
        restore_row = -1
        for i, match in enumerate(matches):
            item = QListWidgetItem(match["event"]["title"])
            item.setData(Qt.ItemDataRole.UserRole, match)
            self.results_list.addItem(item)
            if (match["channel_uuid"], match["event"]["start"]) == previous_key:
                restore_row = i
        self.results_list.blockSignals(False)
        if not matches:
            self.results_status.setText(self.tr("No matching programmes found"))
            self._show_details("", None)
            return
        label = (
            self.tr("1 matching programme")
            if len(matches) == 1
            else self.tr("{count} matching programmes").format(count=len(matches))
        )
        self.results_status.setText(label)
        target = restore_row if restore_row >= 0 else 0
        self.results_list.setCurrentRow(target)
        match = self.results_list.item(target).data(Qt.ItemDataRole.UserRole)
        self._show_details(match["channel_uuid"], match["event"])

    def _on_timeline_selected(self, channel_uuid, event):
        if not self._is_filtering():
            self._show_details(channel_uuid, event)

    def _on_search_selected(self, current, _previous):
        if current is None:
            self._show_details("", None)
            return
        match = current.data(Qt.ItemDataRole.UserRole)
        if isinstance(match, dict):
            self._show_details(match["channel_uuid"], match["event"])

    def _on_search_activated(self, item):
        if item is None:
            return
        match = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(match, dict):
            self._emit_tune(match["channel_uuid"])

    def _show_details(self, channel_uuid, event):
        self._current_selection = (channel_uuid, event)
        number, name = self._channel_meta(channel_uuid)
        self.details.show_programme(
            channel_uuid, name, number, event, self._clock(), active_channel=self.active_channel
        )

    def focus_search(self):
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def jump_to_now(self):
        self.timeline.scroll_to_time(self._clock())

    def jump_to_tonight(self):
        now_dt = datetime.fromtimestamp(self._clock())
        target = now_dt.replace(hour=20, minute=0, second=0, microsecond=0)
        if now_dt.hour >= 23:
            target += timedelta(days=1)
        self.timeline.scroll_to_time(target.timestamp())

    def jump_to_tomorrow(self):
        now_dt = datetime.fromtimestamp(self._clock())
        target = (now_dt + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
        self.timeline.scroll_to_time(target.timestamp())

    def showEvent(self, event):
        super().showEvent(event)
        self.clock_timer.start()

    def hideEvent(self, event):
        self.clock_timer.stop()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape and self.search.text():
                self.search.clear()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if (event.key() == Qt.Key.Key_G
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and self.focusWidget() is not self.search
                and not event.isAutoRepeat()):
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)
