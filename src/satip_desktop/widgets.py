"""Small native controls with accessible labels and bundled GNOME symbolic icons."""
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import (Qt, QSize, QMimeData, QModelIndex, QTimer, Signal, QRectF,
                           QBuffer, QByteArray, QIODevice,
                           QParallelAnimationGroup, QPropertyAnimation, QEasingCurve)
from PySide6.QtGui import (QIcon, QIconEngine, QDrag, QCursor, QFont, QFontMetrics, QColor,
                           QImage, QImageReader, QPainter, QPalette, QPixmap)
from PySide6.QtWidgets import (QApplication, QLabel, QSizePolicy, QToolButton, QAbstractButton,
                               QListWidget, QListWidgetItem, QAbstractItemView,
                               QStyledItemDelegate, QStyle, QWidget)


PROGRAMME_ROLE = Qt.ItemDataRole.UserRole + 1
NUMBER_ROLE = Qt.ItemDataRole.UserRole + 2
SERVICE_REF_ROLE = Qt.ItemDataRole.UserRole + 3


def draw_logo_pixmap(painter, rect, pixmap):
    """Paint a station logo centered and aspect-preserved inside rect."""
    if pixmap is None or pixmap.isNull():
        return
    pw, ph = pixmap.width(), pixmap.height()
    if pw <= 0 or ph <= 0 or rect.width() <= 0 or rect.height() <= 0:
        return
    scale = min(rect.width() / pw, rect.height() / ph)
    tw, th = pw * scale, ph * scale
    target = QRectF(
        rect.x() + (rect.width() - tw) / 2.0,
        rect.y() + (rect.height() - th) / 2.0,
        tw,
        th,
    )
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawPixmap(target, pixmap, QRectF(0, 0, pw, ph))
    painter.restore()


class ChannelDelegate(QStyledItemDelegate):
    """Two-line sidebar row: number, optional station logo, channel name and current programme."""
    LOGO_WIDTH = 36
    LOGO_HEIGHT = 22

    def sizeHint(self, option, index):
        metrics = QFontMetrics(option.font)
        return QSize(200, metrics.height() * 2 + 18)

    def paint(self, painter, option, index):
        self.initStyleOption(option, index)
        widget = option.widget
        style = widget.style() if widget else QApplication.style()
        text, option.text = option.text, ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, widget)
        painter.save()
        full_rect = option.rect.adjusted(12, 8, -12, -8)
        rect = option.rect.adjusted(12, 8, -12, -8)
        palette = option.palette
        dim = QColor(palette.color(QPalette.ColorRole.PlaceholderText))
        metrics = QFontMetrics(option.font)
        programme = index.data(PROGRAMME_ROLE) or ""
        if not programme:
            rect.setTop(rect.top() + (rect.height() - metrics.height()) // 2)
        number = index.data(NUMBER_ROLE)
        width = metrics.horizontalAdvance("000") if number is not None else 0
        if number is not None:
            painter.setPen(dim)
            painter.setFont(option.font)
            painter.drawText(QRectF(rect.x(), rect.y(), width, metrics.height()),
                             int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), str(number))
            rect.setLeft(rect.left() + width + 10)
        logo_store = getattr(widget, "logo_store", None)
        if logo_store is not None and logo_store.available():
            dark_ui = palette.color(QPalette.ColorRole.Window).lightness() < 128
            service_ref = index.data(SERVICE_REF_ROLE) or ""
            pixmap = logo_store.pixmap(service_ref, text, dark_ui=dark_ui)
            logo_y = full_rect.y() + (full_rect.height() - self.LOGO_HEIGHT) / 2.0
            draw_logo_pixmap(painter, QRectF(rect.x(), logo_y, self.LOGO_WIDTH, self.LOGO_HEIGHT), pixmap)
            rect.setLeft(rect.left() + self.LOGO_WIDTH + 8)
        elif number is not None:
            rect.setLeft(rect.left() + 2)
        title = QFont(option.font)
        title.setWeight(QFont.Weight.Bold)
        painter.setFont(title)
        painter.setPen(palette.color(QPalette.ColorRole.Text))
        painter.drawText(QRectF(rect.x(), rect.y(), rect.width(), metrics.height()),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         QFontMetrics(title).elidedText(text, Qt.TextElideMode.ElideRight, rect.width()))
        if programme:
            painter.setFont(option.font)
            painter.setPen(dim)
            painter.drawText(QRectF(rect.x(), rect.y() + metrics.height() + 2, rect.width(), metrics.height()),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                             metrics.elidedText(programme, Qt.TextElideMode.ElideRight, rect.width()))
        painter.restore()


class ChannelList(QListWidget):
    """Sidebar channel list with the small combo-box-like API the window relies on."""
    currentIndexChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.logo_store = None
        self.setObjectName("sidebar")
        self.setItemDelegate(ChannelDelegate(self))
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setMouseTracking(True)
        self.currentRowChanged.connect(self.currentIndexChanged)

    def set_logo_store(self, store):
        self.logo_store = store
        self.viewport().update()

    def set_service_refs(self, ref_map):
        for i in range(self.count()):
            item = self.item(i)
            uuid = item.data(Qt.ItemDataRole.UserRole)
            item.setData(SERVICE_REF_ROLE, ref_map.get(uuid, "") if ref_map else "")
        self.viewport().update()

    def addItem(self, text, data=None):
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, data)
        item.setData(NUMBER_ROLE, self.count() + 1)
        super().addItem(item)

    def currentIndex(self):
        return self.currentRow()

    def setCurrentIndex(self, index):
        self.setCurrentRow(index)
        if self.currentItem() is not None:
            self.scrollToItem(self.currentItem())

    def currentData(self):
        item = self.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def currentText(self):
        item = self.currentItem()
        return item.text() if item is not None else ""

    def findData(self, data):
        return next((i for i in range(self.count())
                     if self.item(i).data(Qt.ItemDataRole.UserRole) == data), -1)

    def itemText(self, index):
        return self.item(index).text() if 0 <= index < self.count() else ""

    def itemData(self, index, role=Qt.ItemDataRole.UserRole):
        return self.item(index).data(role) if 0 <= index < self.count() else None

    def setItemData(self, index, value, role=Qt.ItemDataRole.UserRole):
        if 0 <= index < self.count():
            self.item(index).setData(role, value)

    def filter(self, text):
        needle = text.casefold().strip()
        for i in range(self.count()):
            item = self.item(i)
            haystack = f"{item.text()} {item.data(PROGRAMME_ROLE) or ''} {i + 1}".casefold()
            item.setHidden(bool(needle) and needle not in haystack)

    def first_visible(self):
        return next((i for i in range(self.count()) if not self.item(i).isHidden()), -1)


class Timeline(QWidget):
    """Time-shift history as a seek bar; the right edge is live TV."""
    seek_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.available = 0
        self.behind = 0
        self.setMinimumHeight(20)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(self.tr("Time-shift position"))

    def set_position(self, available, behind):
        self.available, self.behind = max(0, available), max(0, min(behind, available))
        self.update()

    def fraction(self):
        return 1 if self.available <= 0 else 1 - self.behind / self.available

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        enabled = self.isEnabled()
        track = QColor(palette.color(QPalette.ColorRole.WindowText))
        track.setAlphaF(0.2)
        fill = palette.color(QPalette.ColorRole.Highlight) if enabled else palette.color(
            QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
        y, radius = self.height() / 2, 7
        left, right = radius, self.width() - radius
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(QRectF(left, y - 2, right - left, 4), 2, 2)
        x = left + (right - left) * self.fraction()
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(left, y - 2, x - left, 4), 2, 2)
        if enabled:
            painter.setBrush(QColor("#ffffff"))
            painter.setPen(QColor(0, 0, 0, 60))
            painter.drawEllipse(QRectF(x - radius, y - radius, radius * 2, radius * 2))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled() and self.available > 0:
            span = max(1, self.width() - 14)
            fraction = max(0.0, min(1.0, (event.position().x() - 7) / span))
            target_behind = self.available * (1 - fraction)
            delta = round(self.behind - target_behind)
            if delta:
                self.seek_requested.emit(delta)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class RowDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        # Row widgets paint their own labels. Suppress duplicate native text
        # while those widgets slide between positions during a drag.
        pass


class FavouriteList(QListWidget):
    """Native drag image with a visible, animated insertion gap."""
    MIME = "application/x-satip-desktop-favourite"
    drag_started = Signal()
    drag_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setItemDelegate(RowDelegate(self))
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.dragged = None
        self.gap = None
        self.animations = None
        self.scroll_direction = 0
        self.scroll_timer = QTimer(self)
        self.scroll_timer.setInterval(30)
        self.scroll_timer.timeout.connect(self.scroll_drag)

    def stop_animations(self):
        if self.animations is not None:
            self.animations.stop()
            self.animations.deleteLater()
            self.animations = None

    def positions(self):
        return {self.itemWidget(self.item(i)): self.itemWidget(self.item(i)).pos()
                for i in range(self.count()) if self.item(i) not in (self.dragged, self.gap)
                and self.itemWidget(self.item(i)) is not None}

    def animate_layout(self, previous):
        self.doItemsLayout()
        group = QParallelAnimationGroup(self)
        for widget, start in previous.items():
            end = widget.pos()
            if start == end:
                continue
            animation = QPropertyAnimation(widget, b"pos", group)
            animation.setDuration(140)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            animation.setStartValue(start)
            animation.setEndValue(end)
            widget.move(start)
            group.addAnimation(animation)
        self.animations = group
        group.start()

    def gap_widget(self):
        label = QLabel(self.tr("Drop here"))
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setAccessibleName(self.tr("Drop favourite here"))
        label.setStyleSheet("QLabel { border: 2px dashed palette(highlight); border-radius: 5px; "
                            "color: palette(highlight); background: palette(alternate-base); }")
        return label

    def begin_preview(self, item):
        self.stop_animations()
        self.dragged = item
        previous = self.positions()
        row = self.row(item)
        self.gap = QListWidgetItem()
        self.gap.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.gap.setSizeHint(item.sizeHint())
        item.setHidden(True)
        self.insertItem(row, self.gap)
        self.setItemWidget(self.gap, self.gap_widget())
        self.animate_layout(previous)
        self.drag_started.emit()

    def preview_at(self, point):
        if self.gap is None:
            return
        before = None
        for i in range(self.count()):
            item = self.item(i)
            if item in (self.dragged, self.gap):
                continue
            if point.y() < self.visualItemRect(item).center().y():
                before = item
                break
        following = next((self.item(i) for i in range(self.row(self.gap) + 1, self.count())
                          if self.item(i) is not self.dragged), None)
        if before is following and not self.gap.isHidden():
            return
        self.stop_animations()
        previous = self.positions()
        old_widget = self.itemWidget(self.gap)
        if old_widget is not None:
            old_widget.hide()
        gap = self.takeItem(self.row(self.gap))
        gap.setHidden(False)
        self.insertItem(self.row(before) if before is not None else self.count(), gap)
        self.setItemWidget(gap, self.gap_widget())
        self.animate_layout(previous)

    def finish_preview(self):
        item = self.dragged
        self.scroll_timer.stop()
        self.scroll_direction = 0
        self.stop_animations()
        if self.gap is not None:
            self.takeItem(self.row(self.gap))
            self.gap = None
        if item is not None:
            item.setHidden(False)
        self.dragged = None
        self.doItemsLayout()
        if item is not None:
            self.drag_finished.emit()
        return item

    def startDrag(self, supported_actions):
        item = self.currentItem()
        widget = self.itemWidget(item) if item is not None else None
        if not self.isEnabled() or widget is None or self.dragged is not None:
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(self.MIME, b"favourite")
        drag.setMimeData(mime)
        drag.setPixmap(widget.grab())
        hotspot = widget.mapFromGlobal(QCursor.pos())
        hotspot.setX(max(0, min(widget.width() - 1, hotspot.x())))
        hotspot.setY(max(0, min(widget.height() - 1, hotspot.y())))
        drag.setHotSpot(hotspot)
        self.begin_preview(item)
        try:
            drag.exec(Qt.DropAction.MoveAction, Qt.DropAction.MoveAction)
        finally:
            self.finish_preview()
            drag.deleteLater()

    def accepts_drag(self, event):
        return event.source() is self and self.dragged is not None and event.mimeData().hasFormat(self.MIME)

    def dragEnterEvent(self, event):
        if self.accepts_drag(event):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if not self.accepts_drag(event):
            event.ignore()
            return
        point = event.position().toPoint()
        self.preview_at(point)
        self.scroll_direction = -1 if point.y() < 24 else 1 if point.y() > self.viewport().height() - 24 else 0
        if self.scroll_direction:
            if not self.scroll_timer.isActive():
                self.scroll_timer.start()
        else:
            self.scroll_timer.stop()
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()

    def scroll_drag(self):
        if self.dragged is None:
            self.scroll_timer.stop()
            return
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + self.scroll_direction * 12)
        self.preview_at(self.viewport().mapFromGlobal(QCursor.pos()))

    def dragLeaveEvent(self, event):
        self.scroll_timer.stop()
        if self.gap is not None:
            self.stop_animations()
            previous = self.positions()
            self.gap.setHidden(True)
            self.animate_layout(previous)
        event.accept()

    def dropEvent(self, event):
        if not self.accepts_drag(event):
            event.ignore()
            return
        self.preview_at(event.position().toPoint())
        target = sum(self.item(i) is not self.dragged for i in range(self.row(self.gap)))
        item = self.finish_preview()
        row = self.row(item)
        if target != row:
            self.model().moveRows(QModelIndex(), row, 1, QModelIndex(), target if target < row else target + 1)
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()


ICONS = Path(__file__).resolve().parent / "assets/icons"
@lru_cache(maxsize=64)
def symbolic_source(name):
    path = ICONS / f"{name}-symbolic.svg"
    return path.read_bytes() if path.is_file() else None


class SymbolicIconEngine(QIconEngine):
    """Bundled GNOME symbolic icons, recoloured to the live palette like GTK does."""
    def __init__(self, name, color=None):
        super().__init__()
        self.name, self.color = name, color

    def clone(self):
        return SymbolicIconEngine(self.name, self.color)

    def foreground(self, mode):
        if mode == QIcon.Mode.Disabled:
            color = QColor(self.color) if self.color else QApplication.palette().color(
                QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText)
            if self.color:
                color.setAlphaF(0.5)
            return color
        return QColor(self.color) if self.color else QApplication.palette().color(
            QPalette.ColorGroup.Active, QPalette.ColorRole.ButtonText)

    def image(self, size, mode):
        source = symbolic_source(self.name)
        if source is None or size.isEmpty():
            return QImage()
        color = self.foreground(mode)
        data = source.replace(b'fill="#2e3436"', f'fill="{color.name()}"'.encode())
        buffer = QBuffer()
        buffer.setData(QByteArray(data))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(buffer, b"svg")
        side = min(size.width(), size.height())
        reader.setScaledSize(QSize(side, side))
        image = reader.read()
        if not image.isNull() and color.alphaF() < 1:
            image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
            painter = QPainter(image)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            painter.fillRect(image.rect(), QColor(0, 0, 0, round(color.alphaF() * 255)))
            painter.end()
        return image

    def pixmap(self, size, mode, state):
        pixmap = QPixmap(size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, pixmap.rect(), mode, state)
        painter.end()
        return pixmap

    def scaledPixmap(self, size, mode, state, scale):
        pixmap = self.pixmap(QSize(round(size.width() * scale), round(size.height() * scale)), mode, state)
        pixmap.setDevicePixelRatio(scale)
        return pixmap

    def paint(self, painter, rect, mode, state):
        side = min(rect.width(), rect.height())
        if side <= 0:
            return
        ratio = painter.device().devicePixelRatioF() if painter.device() else 1
        image = self.image(QSize(round(side * ratio), round(side * ratio)), mode)
        if image.isNull():
            return
        image.setDevicePixelRatio(ratio)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRectF(rect.x() + (rect.width() - side) / 2,
                                 rect.y() + (rect.height() - side) / 2, side, side), image)
        painter.restore()


def symbolic_icon(name, color=None):
    return QIcon(SymbolicIconEngine(name, color))


def set_button_icon(button, name, theme, fallback=None):
    button.setProperty("symbolic", theme)
    button.setIcon(symbolic_icon(theme, button.property("iconColor")) if symbolic_source(theme)
                   else QIcon.fromTheme(theme, button.style().standardIcon(fallback))
                   if fallback is not None else QIcon())
    button.setToolTip(name)
    button.setAccessibleName(name)


def icon_button(name, theme, fallback=None, parent=None):
    button = QToolButton(parent)
    button.setIconSize(QSize(16, 16))
    button.setMinimumSize(34, 34)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    set_button_icon(button, name, theme, fallback)
    return button


def recolor_icons(widget, color):
    """Re-tint every symbolic button below widget, e.g. when moved onto the dark overlay."""
    for button in widget.findChildren(QAbstractButton):
        theme = button.property("symbolic")
        button.setProperty("iconColor", color)
        if theme and symbolic_source(theme):
            button.setIcon(symbolic_icon(theme, color))


class ProgrammeLabel(QLabel):
    """Keep broadcast titles on one line without widening the window."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.full_text = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAccessibleName(self.tr("Current programme"))

    def set_programme(self, text, tooltip):
        self.full_text = text
        self.setAccessibleDescription(text)
        # Qt auto-detects rich text in tooltips; force broadcaster text to plain text.
        import html
        self.setToolTip("<qt>" + html.escape(tooltip).replace("\n", "<br>") + "</qt>")
        self.elide()

    def elide(self):
        self.setText(self.fontMetrics().elidedText(self.full_text, Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.elide()


class DragHandle(QToolButton):
    """Start the list's native move gesture from a visible per-row handle."""
    def __init__(self, listing, item, name):
        super().__init__()
        self.listing, self.item = listing, item
        set_button_icon(self, self.tr("Drag {name} to reorder").format(name=name), "list-drag-handle")
        self.setIconSize(QSize(16, 16))
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.origin = None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.position().toPoint()
            self.listing.setCurrentItem(self.item)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self.origin is not None and event.buttons() & Qt.MouseButton.LeftButton
                and (event.position().toPoint() - self.origin).manhattanLength() >= QApplication.startDragDistance()):
            self.origin = None
            self.setDown(False)
            self.listing.startDrag(Qt.DropAction.MoveAction)
        else:
            super().mouseMoveEvent(event)
