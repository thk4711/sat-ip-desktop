"""Native tuner setup, channel search and saved-channel selection."""
import json
import threading
import html

from PySide6.QtCore import Qt, Signal, QTimer, QLocale
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QLabel, QLineEdit,
                              QListWidget, QListWidgetItem, QSpinBox, QCheckBox,
                              QVBoxLayout, QHBoxLayout, QWidget, QStackedWidget, QScrollArea,
                              QProgressBar, QAbstractItemView, QPushButton, QMessageBox, QLayout)

from .widgets import DragHandle, FavouriteList, ProgrammeLabel, icon_button

from .receiver import Receiver
from .config import Preferences
from .languages import channel_languages, language_counts


def subtitle(text):
    label = QLabel(text)
    label.setObjectName("subtitle")
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class PreferenceRow(QWidget):
    """Keep wrapped subtitles tall enough when a preferences page narrows."""
    def resizeEvent(self, event):
        super().resizeEvent(event)
        height = self.layout().totalHeightForWidth(self.width())
        if height >= 0 and height != self.minimumHeight():
            self.setMinimumHeight(height)


class PreferenceGroup(QWidget):
    """A titled group of native, wrapping title/subtitle/control rows."""
    def __init__(self, title, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        heading = QLabel(title)
        heading.setObjectName("title")
        layout.addWidget(heading)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(1)
        layout.addLayout(self.rows)

    def add_row(self, title, description, control=None):
        row = PreferenceRow()
        row.setObjectName("preferenceRow")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 10, 12, 10)
        text = QVBoxLayout()
        text.setSpacing(3)
        heading = QLabel(title)
        heading.setObjectName("title")
        heading.setWordWrap(True)
        text.addWidget(heading)
        if description:
            text.addWidget(subtitle(description))
        layout.addLayout(text, 1)
        if control is not None:
            layout.addWidget(control)
            if not control.accessibleName():
                control.setAccessibleName(title)
            heading.setBuddy(control)
        self.rows.addWidget(row)
        return row


class PreferencesDialog(QDialog):
    """Shared Preferences shell, also used by the tuner-free demo."""
    def __init__(self, parent=None, *, first_run=False):
        super().__init__(parent)
        self.first_run = first_run
        self.setWindowTitle("Set Up TV" if first_run else "Preferences")
        self.resize(820, 660)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        self.step_label = subtitle("")
        self.step_label.setVisible(first_run)
        layout.addWidget(self.step_label)
        self.heading = QLabel()
        self.heading.setObjectName("heading")
        layout.addWidget(self.heading)
        self.description = subtitle("")
        layout.addWidget(self.description)
        body = QHBoxLayout()
        self.navigation = QListWidget()
        self.navigation.setObjectName("preferencesNavigation")
        self.navigation.setAccessibleName("Preferences pages")
        self.navigation.setFixedWidth(160)
        self.navigation.setVisible(not first_run)
        body.addWidget(self.navigation)
        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        layout.addLayout(body, 1)
        self.page_info = {}
        self.status = subtitle("")
        layout.addWidget(self.status)
        footer = QHBoxLayout()
        self.back_button = QPushButton("Back")
        self.back_button.setVisible(first_run)
        self.back_button.clicked.connect(self.go_back)
        footer.addWidget(self.back_button)
        self.close_button = QPushButton("Cancel" if first_run else "Close")
        self.close_button.clicked.connect(self.reject)
        footer.addWidget(self.close_button)
        self.cancel_button = QPushButton("Stop Search")
        self.cancel_button.hide()
        footer.addWidget(self.cancel_button)
        footer.addStretch()
        self.primary_button = QPushButton("Continue" if first_run else "Save")
        self.primary_button.setObjectName("primary")
        self.primary_button.setDefault(True)
        for button in (self.back_button, self.close_button, self.cancel_button):
            button.setAutoDefault(False)
        self.primary_button.clicked.connect(self.activate_primary)
        footer.addWidget(self.primary_button)
        layout.addLayout(footer)
        self.navigation.currentRowChanged.connect(self.navigate)

    def add_page(self, key, title, description, page, *, scroll=False):
        if scroll:
            wrapper = QScrollArea()
            wrapper.setWidgetResizable(True)
            wrapper.setFrameShape(QScrollArea.Shape.NoFrame)
            wrapper.setWidget(page)
            self.pages.addWidget(wrapper)
        else:
            self.pages.addWidget(page)
        self.page_info[key] = (self.pages.count() - 1, title, description)
        self.navigation.addItem(title)

    def current_page(self):
        return next(key for key, info in self.page_info.items() if info[0] == self.pages.currentIndex())

    def show_page(self, key):
        index, title, description = self.page_info[key]
        if not self.can_visit(index):
            return
        self.pages.setCurrentIndex(index)
        self.navigation.blockSignals(True)
        self.navigation.setCurrentRow(index)
        self.navigation.blockSignals(False)
        self.heading.setText(title)
        self.description.setText(description)
        self.step_label.setText(f"Step {index + 1} of {self.pages.count()}")
        self.refresh_page_action()

    def can_visit(self, index):
        return True

    def navigate(self, index):
        if 0 <= index < len(self.page_info):
            self.show_page(list(self.page_info)[index])

    def go_back(self):
        index = self.pages.currentIndex()
        if index > 0:
            self.show_page(list(self.page_info)[index - 1])

    def refresh_page_action(self):
        self.back_button.setEnabled(self.pages.currentIndex() > 0)

    def activate_primary(self):
        pass


def language_name(code):
    if code == "und":
        return "Unknown / unspecified"
    language = QLocale.codeToLanguage(code)
    return QLocale.languageToString(language) if language not in (QLocale.Language.C, QLocale.Language.AnyLanguage) else code


def channel_count(count):
    return f"{count} channel" + ("" if count == 1 else "s")


class LanguagesPage(QWidget):
    """Post-scan filtering and ordered playback preferences; no tuner access."""
    changed = Signal()

    def __init__(self, preferences, save, parent=None):
        super().__init__(parent)
        self.save_settings = save
        self.saved = (preferences.all_languages, list(preferences.audio_languages))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        group = PreferenceGroup("Channel languages")
        self.all_languages = QCheckBox()
        self.all_languages.setAccessibleName("All languages")
        self.all_languages.setChecked(self.saved[0])
        group.add_row("All languages", "Show every supported channel; keep existing favourites.", self.all_languages)
        layout.addWidget(group)
        layout.addWidget(subtitle("First choice at the top. Changes apply on the next channel change."))
        self.list = QListWidget()
        self.list.setAccessibleName("Discovered audio languages in preference order")
        layout.addWidget(self.list, 1)
        arrows = QHBoxLayout()
        self.up = icon_button("Move preferred language up", "go-up")
        self.down = icon_button("Move preferred language down", "go-down")
        self.up.clicked.connect(lambda: self.move(-1))
        self.down.clicked.connect(lambda: self.move(1))
        arrows.addWidget(self.up)
        arrows.addWidget(self.down)
        arrows.addStretch()
        layout.addLayout(arrows)
        self.summary = QLabel("Scan for channels to discover their audio languages.")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.list.itemChanged.connect(self.refresh_controls)
        self.list.currentRowChanged.connect(self.refresh_controls)
        self.all_languages.toggled.connect(self.refresh_controls)
        self.refresh_controls()

    def selection(self):
        return (self.all_languages.isChecked(),
                [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())
                 if self.list.item(i).checkState() == Qt.CheckState.Checked])

    def set_channels(self, entries):
        counts = language_counts(entries)
        selected = self.selection()[1] if self.list.count() else self.saved[1]
        order = [code for code in selected if code in counts]
        order += sorted(set(counts) - set(order), key=lambda code: language_name(code).casefold())
        self.list.blockSignals(True)
        self.list.clear()
        for code in order:
            item = QListWidgetItem(f"{language_name(code)} — {channel_count(counts[code])}")
            item.setData(Qt.ItemDataRole.UserRole, code)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if code in selected else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.summary.setText(f"{len(entries)} channels · {len(counts)} audio languages. "
                             "Multilingual channels count toward each language, but appear only once."
                             if entries else "Scan for channels to discover their audio languages.")
        self.refresh_controls()

    def refresh_controls(self, *_args):
        all_languages, selected = self.selection()
        self.list.setEnabled(not all_languages)
        row = self.list.currentRow()
        self.up.setEnabled(not all_languages and row > 0)
        self.down.setEnabled(not all_languages and 0 <= row < self.list.count() - 1)
        self.changed.emit()

    def can_save(self):
        all_languages, selected = self.selection()
        return self.list.count() > 0 and (all_languages or bool(selected))

    def move(self, step):
        row = self.list.currentRow()
        if 0 <= row + step < self.list.count():
            self.list.insertItem(row + step, self.list.takeItem(row))
            self.list.setCurrentRow(row + step)
            self.refresh_controls()

    def dirty(self):
        # A newly scanned catalogue may omit previously saved languages.
        present = {self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())}
        baseline = (self.saved[0], [code for code in self.saved[1] if code in present])
        return self.selection() != baseline

    def confirm_discard(self):
        return not self.dirty() or QMessageBox.question(
            self, "Unsaved language selection", "Discard your unsaved language changes?",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Discard

    def save(self):
        values = self.selection()
        if not values[0] and not values[1]:
            self.status.setText("Select at least one language or All languages.")
            return
        if self.save_settings(*values):
            self.saved = values
            self.status.setText("Saved. Audio preferences apply on the next channel change or restart.")
            self.refresh_controls()
            return True
        else:
            self.status.setText("Cannot save language selection. Check your settings folder and try again.")
            return False


class TimeshiftPage(QWidget):
    """Local preferences saved independently of tuner and favourite changes."""

    def __init__(self, preferences, save, parent=None):
        super().__init__(parent)
        from .timeshift_storage import cache_directory
        self.save_settings = save or (lambda *_args: False)
        self.saved = (preferences.timeshift_enabled, preferences.timeshift_gib)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        group = PreferenceGroup("Viewing history")
        self.enabled = QCheckBox()
        self.enabled.setAccessibleName("Enable local time shifting")
        self.enabled.setChecked(self.saved[0])
        self.budget = QSpinBox()
        self.budget.setRange(1, 64)
        self.budget.setSuffix(" GiB")
        self.budget.setValue(self.saved[1])
        self.budget.setAccessibleName("Maximum history storage")
        self.budget.setEnabled(self.enabled.isChecked())
        self.enabled.toggled.connect(self.budget.setEnabled)
        group.add_row("Local time shifting", "Pause TV using local disk storage; no USB drive needed.", self.enabled)
        group.add_row("Maximum history storage", "Keep at least 1 GiB free for other applications.", self.budget)
        group.add_row("Storage folder", str(cache_directory()))
        layout.addWidget(group)
        layout.addWidget(subtitle("Returning to live, changing channel or closing clears history. "
                                 "Changes apply on the next channel change without interrupting TV."))
        layout.addStretch()
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def dirty(self):
        return (self.enabled.isChecked(), self.budget.value()) != self.saved

    def confirm_discard(self):
        if not self.dirty():
            return True
        return QMessageBox.question(self, "Unsaved time-shift settings",
                                    "Discard your unsaved time-shift changes?",
                                    QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                    QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Discard

    def save(self):
        values = (self.enabled.isChecked(), self.budget.value())
        if self.save_settings(*values):
            self.saved = values
            self.status.setText("Saved. Changes apply on the next channel change or app restart.")
        else:
            self.status.setText("Cannot save time-shift settings. Check that your settings folder is writable and try again.")


class LocalSettingsDialog(PreferencesDialog):
    """Settings available during tuner-free demo playback."""

    def __init__(self, preferences, save_timeshift, parent=None):
        super().__init__(parent)
        self.timeshift_page = TimeshiftPage(preferences, save_timeshift)
        self.add_page("timeshift", "Time shifting", "Pause and rewind TV with local storage.",
                      self.timeshift_page, scroll=True)
        self.show_page("timeshift")

    def activate_primary(self):
        self.timeshift_page.save()

    def reject(self):
        if self.timeshift_page.confirm_discard():
            super().reject()


class ReceiverDialog(PreferencesDialog):
    result_ready = Signal(str, object, str)
    progress = Signal(object)

    def __init__(self, backend, tables, parent=None, *, source_ready=False, before_change=None,
                 preferences=None, save_timeshift=None, save_languages=None, first_run=False):
        super().__init__(parent, first_run=first_run)
        self.backend = backend
        self.receiver = Receiver(backend, tables)
        self.saved = self.receiver.selection()
        self.source_ready = source_ready
        self.before_change = before_change
        self.language_preferences = preferences or Preferences()
        self.save_language_settings = save_languages
        self.pending_operation = False
        self.worker = None
        self.stage = None
        self.cancelled = threading.Event()
        self.selected = None
        self.candidates = []
        self.saved_order = []
        self.opened = bool(source_ready)
        self.scan_complete = False
        self.scan_summary = ""
        self.languages_committed = False

        tuner_page = QWidget()
        tuner_layout = QVBoxLayout(tuner_page)
        tuner_layout.setContentsMargins(0, 0, 0, 0)
        tuner_layout.setSpacing(16)
        connection = PreferenceGroup("Network receiver")
        buttons = QHBoxLayout()
        self.connect_button = QPushButton("Search")
        self.connect_button.setAccessibleName("Search for tuners")
        self.connect_button.clicked.connect(lambda: self.connect_backend(discover_all=True))
        self.retry_button = icon_button("Retry connection", "view-refresh")
        self.retry_button.clicked.connect(lambda: self.connect_backend(restoring=True))
        buttons.addWidget(self.connect_button)
        self.connect_button.setVisible(first_run)
        buttons.addWidget(self.retry_button)
        buttons.addStretch()
        search_controls = QWidget()
        search_controls.setLayout(buttons)
        connection.add_row("Find a tuner", "Search your network for SAT-IP receivers.", search_controls)
        self.servers = QComboBox()
        self.servers.setAccessibleName("Available receivers")
        self.server_button = icon_button("Connect to receiver", "network-wired")
        self.server_button.clicked.connect(self.connect_selected_server)
        self.server_row = QWidget()
        server_layout = QHBoxLayout(self.server_row)
        server_layout.setContentsMargins(0, 0, 0, 0)
        server_layout.addWidget(self.servers, 1)
        server_layout.addWidget(self.server_button)
        self.receiver_row = connection.add_row("Receiver", "Choose a receiver when several are available.", self.server_row)
        self.receiver_row.hide()
        self.server_row.hide()
        self.tuners = QComboBox()
        self.tuners.setAccessibleName("Satellite tuner")
        if self.saved.get("frontend"):
            self.tuners.addItem(self.saved.get("name", "Saved tuner") +
                                ("" if self.opened else " — waiting for connection"),
                                self.saved["frontend"] if self.opened else None)
        connection.add_row("Satellite tuner", "Use a tuner that is available for this app.", self.tuners)
        self.position = QSpinBox()
        self.position.setRange(1, 4)
        self.position.setValue(self.saved.get("position", 1))
        self.position.setToolTip("Use input 1 unless your satellite installation uses another input for Astra 19.2°E.")
        connection.add_row("Satellite input", "Usually input 1 for Astra 19.2°E.", self.position)
        tuner_layout.addWidget(connection)
        manual = PreferenceGroup("Manual connection")
        self.advanced = QCheckBox()
        self.advanced.setAccessibleName("Manual connection")
        self.advanced.setChecked(False)
        manual.add_row("Connect by address", "Use this if network search cannot find your receiver.", self.advanced)
        self.manual_fields = QWidget()
        manual_layout = QFormLayout(self.manual_fields)
        manual_layout.setContentsMargins(0, 0, 0, 0)
        self.url = QLineEdit(self.saved.get("url", ""))
        self.url.setPlaceholderText("http://receiver-address:38400/description.xml")
        manual_layout.addRow("Device description address", self.url)
        self.manual_button = QPushButton("Connect")
        self.manual_button.setAccessibleName("Connect to address")
        self.manual_button.clicked.connect(lambda: self.connect_backend())
        manual_layout.addRow(self.manual_button)
        manual.rows.addWidget(self.manual_fields)
        self.manual_fields.hide()
        self.advanced.toggled.connect(self.manual_fields.setVisible)
        tuner_layout.addWidget(manual)
        tuner_layout.addStretch()
        self.add_page("tuner", "Tuner", "Connect to a SAT-IP receiver on your network.", tuner_page, scroll=True)

        search_page = QWidget()
        search_layout = QVBoxLayout(search_page)
        search_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.setSpacing(16)
        self.scan_button = QPushButton("Search")
        self.scan_button.setAccessibleName("Search for channels")
        self.scan_button.clicked.connect(self.scan)
        search_group = PreferenceGroup("Channel search")
        search_group.add_row("Astra 19.2°E", "Find supported free-to-air HD and SD TV channels.", self.scan_button)
        search_layout.addWidget(search_group)
        self.scan_progress = QProgressBar()
        self.scan_progress.setRange(0, 1)
        self.scan_progress.setValue(0)
        search_layout.addWidget(self.scan_progress)
        self.scan_count = QLabel("Ready to search")
        self.scan_count.setObjectName("title")
        search_layout.addWidget(self.scan_count)
        self.found_list = QListWidget()
        self.found_list.setAccessibleName("Channels found during search")
        search_layout.addWidget(self.found_list, 1)
        if first_run:
            self.add_page("search", "Search channels", "Find TV channels on Astra 19.2°E.", search_page)

        self.languages_page = LanguagesPage(self.language_preferences, self.apply_languages)

        channel_page = QWidget()
        channel_layout = QVBoxLayout(channel_page)
        channel_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        channel_layout.setContentsMargins(0, 0, 0, 0)
        channel_layout.setSpacing(12)
        if not first_run:
            self.found_list.hide()
            search_layout.removeWidget(self.found_list)
            channel_layout.addWidget(search_page)
        channel_layout.addWidget(subtitle("Drag favourites to reorder, or select one and press Alt+↑/↓."))
        lists = QHBoxLayout()
        available_column = QVBoxLayout()
        available_column.addWidget(QLabel("Available channels"))
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter channels…")
        self.filter.setClearButtonEnabled(True)
        self.filter.setAccessibleName("Filter available channels")
        self.filter.textChanged.connect(self.render_available)
        available_column.addWidget(self.filter)
        self.list = QListWidget()
        self.list.setObjectName("channelRows")
        self.list.setSpacing(4)
        self.list.setAccessibleName("Available channels not in favourites")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        available_column.addWidget(self.list, 1)
        self.empty_channels = QLabel()
        self.empty_channels.setWordWrap(True)
        available_column.addWidget(self.empty_channels)
        self.favourites = FavouriteList()
        self.favourites.setObjectName("channelRows")
        self.favourites.setSpacing(4)
        self.favourites.setAccessibleName("Your favourites in viewing order")
        self.favourites.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.favourites.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.favourites.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        favourite_column = QVBoxLayout()
        favourite_column.addWidget(QLabel("Your favourites"))
        self.selection_count = QLabel("0 favourites")
        favourite_column.addWidget(self.selection_count)
        favourite_column.addWidget(self.favourites, 1)
        self.favourites.model().rowsMoved.connect(self.reordered)
        self.favourites.currentRowChanged.connect(self.update_favourite_selection)
        self.unsaved = QLabel("You have unsaved changes.")
        favourite_column.addWidget(self.unsaved)
        self.favourites.drag_started.connect(self.refresh_controls)
        self.favourites.drag_finished.connect(self.refresh_controls)
        lists.addLayout(available_column, 1)
        lists.addLayout(favourite_column, 1)
        channel_layout.addLayout(lists, 1)
        if first_run:
            self.add_page("languages", "Languages", "Choose your preferred audio languages.", self.languages_page)
            self.add_page("channels", "Pick favourites", "Add channels in the order you want to watch them.", channel_page)
        else:
            self.add_page("channels", "Channels", "Search for channels and edit your favourites.", channel_page)
            self.add_page("languages", "Languages", "Choose your preferred audio languages.", self.languages_page)
        self.timeshift_page = None
        if not first_run:
            self.timeshift_page = TimeshiftPage(self.language_preferences, save_timeshift)
            self.add_page("timeshift", "Time shifting", "Pause and rewind TV with local storage.",
                          self.timeshift_page, scroll=True)

        self.status.setText("Search for a satellite tuner to get started.")
        if self.opened:
            self.status.setText("TV continues while you edit favourites. Tuner changes and searches ask before interrupting TV.")
        self.cancel_button.clicked.connect(self.cancel)
        cached = backend.directory / "scan-results.json"
        if cached.exists():
            self.show_channels(json.loads(cached.read_text()).get("channels", []), self.receiver.saved_services())
            # Older catalogues also contain cancelled/partial searches, so
            # their presence alone cannot unlock first-run setup.
            self.scan_complete = not first_run and bool(self.candidates)
        self.show_page("tuner" if first_run or not self.favourites.count() else "channels")
        for keys, direction in (("Alt+Up", -1), ("Alt+Down", 1)):
            shortcut = QShortcut(QKeySequence(keys), self.favourites)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda step=direction: self.move_selected_favourite(step))
        self.languages_page.changed.connect(self.language_draft_changed)
        self.tuners.currentIndexChanged.connect(self.save_selection)
        self.position.valueChanged.connect(self.save_selection)
        self.progress.connect(self.update_progress, Qt.ConnectionType.QueuedConnection)
        self.result_ready.connect(self.completed, Qt.ConnectionType.QueuedConnection)
        self.refresh_controls()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.opened and not self.first_run:
            self.opened = True
            QTimer.singleShot(0, lambda: self.connect_backend(restoring=True) if self.isVisible() else None)

    def can_visit(self, index):
        if self.worker is not None or self.pending_operation:
            return index == self.pages.currentIndex()
        if not self.first_run:
            return True
        connected = bool(self.tuners.currentData()) and self.backend.running
        return (index == 0 or connected and (index == 1 or self.scan_complete and
                (index == 2 or self.languages_committed)))

    def refresh_page_action(self):
        super().refresh_page_action()
        busy = self.worker is not None or self.pending_operation
        key = self.current_page()
        connected = bool(self.tuners.currentData()) and self.backend.running
        self.navigation.setEnabled(not busy)
        self.back_button.setEnabled(not busy and self.pages.currentIndex() > 0)
        self.close_button.setEnabled(not busy)
        if self.first_run:
            enabled = {"tuner": connected, "search": self.scan_complete,
                       "languages": self.languages_page.can_save(),
                       "channels": self.can_save_favourites()}[key]
            self.primary_button.setText("Continue")
        else:
            enabled = {"tuner": True, "channels": self.can_save_favourites(),
                       "languages": self.languages_page.can_save(), "timeshift": True}[key]
            self.primary_button.setText("Search" if key == "tuner" else
                                        "Save and Close" if key == "channels" else "Save")
        self.primary_button.setEnabled(not busy and bool(enabled))

    def activate_primary(self):
        if not self.primary_button.isEnabled():
            return
        key = self.current_page()
        if key == "tuner":
            if self.first_run:
                self.show_page("search")
            else:
                self.connect_backend(discover_all=True)
        elif key == "search":
            self.show_page("languages")
        elif key == "languages":
            self.languages_page.save()
        elif key == "channels":
            self.use_channels()
        elif key == "timeshift":
            self.timeshift_page.save()

    def refresh_controls(self, *_args):
        busy = self.worker is not None or self.pending_operation
        connected = bool(self.tuners.currentData()) and self.backend.running
        count = len(self.favourite_order())
        self.selection_count.setText(f"{count} favourites")
        order = self.favourite_order()
        self.unsaved.setVisible(order != self.saved_order)
        for control in (self.connect_button, self.retry_button, self.manual_button, self.url,
                        self.servers, self.tuners, self.position, self.list, self.favourites, self.filter,
                        self.languages_page):
            control.setEnabled(not busy)
        self.server_button.setEnabled(not busy and bool(self.servers.count()))
        self.scan_button.setEnabled(not busy and connected)
        self.cancel_button.setEnabled(busy and self.stage != "map" and not self.cancelled.is_set())
        self.cancel_button.setVisible(busy and self.stage != "map")
        self.refresh_page_action()

    def can_save_favourites(self):
        return (self.worker is None and not self.pending_operation and self.favourites.dragged is None
                and bool(self.tuners.currentData()) and self.backend.running and bool(self.favourite_order()))

    def language_draft_changed(self, *_args):
        if self.first_run and self.languages_page.dirty():
            self.languages_committed = False
        self.refresh_controls()

    def save_selection(self, *_args):
        frontend = self.tuners.currentData()
        if frontend and self.worker is None and not self.pending_operation:
            position = self.position.value()
            if self.first_run and (frontend, position) != (self.saved.get("frontend"), self.saved.get("position", 1)):
                self.scan_complete = False
                self.languages_committed = False
            if self.source_ready and (frontend, position) != (self.saved.get("frontend"), self.saved.get("position", 1)):
                name = self.tuners.currentText()
                def apply():
                    self.receiver.prepare(frontend, position, self.cancelled)
                    self.receiver.remember(frontend, name, position)
                    return self.receiver.selection()
                self.begin("configure", apply)
                return
            try:
                self.receiver.remember(frontend, self.tuners.currentText(), self.position.value())
                self.saved = self.receiver.selection()
                self.url.setText(self.saved.get("url", ""))
            except (OSError, ValueError):
                self.status.setText("Could not save your tuner selection. Check that your settings folder is writable.")
        self.refresh_controls()

    def begin(self, stage, action, *, disruptive=True):
        if self.worker is not None or self.pending_operation:
            return
        self.cancelled.clear()
        if self.before_change is not None and disruptive:
            self.pending_operation = True
            self.stage = stage
            self.refresh_controls()
            def approved(yes):
                self.pending_operation = False
                if yes and not self.cancelled.is_set():
                    self.start_operation(stage, action)
                else:
                    self.status.setText("Change cancelled.")
                    if stage == "configure":
                        self.tuners.blockSignals(True)
                        self.position.blockSignals(True)
                        index = self.tuners.findData(self.saved.get("frontend"))
                        if index >= 0:
                            self.tuners.setCurrentIndex(index)
                        self.position.setValue(self.saved.get("position", 1))
                        self.tuners.blockSignals(False)
                        self.position.blockSignals(False)
                    self.refresh_controls()
            reason = {"connect": "Connecting to a tuner", "scan": "Searching for channels",
                      "configure": "Changing the tuner or satellite input",
                      "map": "Preparing a new TV source"}[stage]
            self.before_change(reason, approved)
        else:
            self.start_operation(stage, action)

    def start_operation(self, stage, action):
        self.stage = stage
        if stage == "scan":
            self.scan_complete = False
            self.scan_summary = ""
            self.languages_committed = False
            self.found_list.clear()
            self.scan_progress.setRange(0, 0)
            self.scan_count.setText("0 channels found")
            self.show_page("search" if self.first_run else "channels")
        self.cancel_button.setText("Stop Search" if stage == "scan" else "Cancel")
        self.status.setText({"connect": "Looking for your satellite tuner…", "scan": "Preparing channel search…",
                             "map": "Saving your channels…", "configure": "Applying tuner settings…"}[stage])
        def run():
            try:
                self.result_ready.emit(stage, action(), "")
            except Exception as error:
                message = str(error) if isinstance(error, ValueError) else "Could not complete TV setup. Please try again."
                self.result_ready.emit(stage, None, message)
        self.worker = threading.Thread(target=run, name="receiver-" + stage)
        self.refresh_controls()
        self.worker.start()

    def connect_backend(self, restoring=False, discover_all=False):
        url = "" if discover_all else self.url.text().strip()
        self.begin("connect", lambda: self.receiver.connect(url, self.cancelled, self.progress.emit,
                                                           rediscover=restoring or discover_all))

    def connect_selected_server(self):
        url = self.servers.currentData()
        if url:
            self.url.setText(url)
            self.connect_backend()

    def scan(self):
        frontend, position = self.tuners.currentData(), self.position.value()
        if not frontend or self.worker is not None:
            return
        self.begin("scan", lambda: self.receiver.scan(frontend, position, self.cancelled, self.progress.emit))

    def update_progress(self, value):
        if isinstance(value, str):
            if not self.cancelled.is_set():
                self.status.setText(value)
            return
        phase = value["phase"]
        if phase in ("complete", "cancelled"):
            self.scan_summary = value["message"]
        if phase == "prepare":
            self.scan_progress.setRange(0, 0)
        else:
            self.scan_progress.setRange(0, max(1, value["total"]))
            self.scan_progress.setValue(value["completed"])
            channels = value["channels"]
            self.scan_count.setText(f"{channel_count(len(channels))} found")
            if self.found_list.count() != len(channels):
                self.found_list.clear()
                self.found_list.addItems([entry["name"] for entry in channels])
            self.scan_progress.setFormat(f"{value['completed']} of {value['total']} frequencies")
        if not self.cancelled.is_set() or phase in ("cancelled", "complete"):
            self.status.setText(value["message"])

    def favourite_order(self):
        return [self.favourites.item(i).data(Qt.ItemDataRole.UserRole)["service_uuid"]
                for i in range(self.favourites.count())
                if isinstance(self.favourites.item(i).data(Qt.ItemDataRole.UserRole), dict)]

    def show_channels(self, entries, checked=()):
        self.candidates = list({entry["service_uuid"]: entry for entry in entries}.values())
        by_service = {entry["service_uuid"]: entry for entry in self.candidates}
        self.favourites.clear()
        for service in dict.fromkeys(checked):
            if service in by_service:
                self.append_favourite(by_service[service])
        self.saved_order = self.favourite_order()
        self.languages_page.set_channels(self.candidates)
        self.render_available()
        self.render_favourites()
        self.refresh_controls()

    def apply_languages(self, all_languages, languages):
        from dataclasses import replace
        if self.save_language_settings is not None and not self.save_language_settings(all_languages, languages):
            return False
        self.language_preferences = replace(self.language_preferences, all_languages=all_languages,
                                            audio_languages=list(languages))
        self.render_available()
        self.languages_committed = True
        if self.first_run:
            self.show_page("channels")
        return True

    def row_label(self, text):
        label = ProgrammeLabel()
        label.setAccessibleName("Channel")
        label.set_programme(text, text)
        label.setMinimumWidth(40)
        label.setToolTip("<qt>" + html.escape(text) + "</qt>")
        return label

    def render_available(self, *_args):
        favourites = set(self.favourite_order())
        query = self.filter.text().casefold().strip()
        self.list.clear()
        for entry in self.candidates:
            service, name = entry["service_uuid"], entry["name"]
            preferences = self.language_preferences
            if (service in favourites or query not in name.casefold()
                    or (not preferences.all_languages
                        and not channel_languages(entry).intersection(preferences.audio_languages))):
                continue
            item = QListWidgetItem(name)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            row = QWidget()
            row.setObjectName("preferenceRow")
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(8, 4, 8, 4)
            label = self.row_label(name)
            label.setToolTip("<qt>" + html.escape(name + " · " +
                             ", ".join(language_name(code) for code in sorted(channel_languages(entry)))) + "</qt>")
            layout.addWidget(label, 1)
            button = icon_button(f"Add {name} to favourites", "list-add")
            button.setText("Add")
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.setMinimumWidth(46)
            button.setObjectName("addChannel")
            button.clicked.connect(lambda _checked=False, value=entry: self.add_favourite(value))
            layout.addWidget(button)
            item.setSizeHint(row.sizeHint())
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
        self.empty_channels.setText("No channels match your name or language filter, or all matches are already favourites. "
                                    "Check Languages." if self.candidates else
                                    "No channels found yet. Search for channels first.")
        self.empty_channels.setVisible(self.list.count() == 0)

    def append_favourite(self, entry):
        item = QListWidgetItem(entry["name"])
        item.setData(Qt.ItemDataRole.UserRole, entry)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled & ~Qt.ItemFlag.ItemIsUserCheckable)
        self.favourites.addItem(item)

    def render_favourites(self):
        if self.favourites.dragged is not None:
            return
        for i in range(self.favourites.count()):
            item = self.favourites.item(i)
            entry = item.data(Qt.ItemDataRole.UserRole)
            service, name = entry["service_uuid"], entry["name"]
            item.setText(f"{i + 1}. {name}")
            previous = self.favourites.itemWidget(item)
            if previous is not None:
                previous.hide()
                self.favourites.removeItemWidget(item)
                previous.deleteLater()
            row = QWidget()
            row.setObjectName("preferenceRow")
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            row.setProperty("selected", item.isSelected())
            layout = QHBoxLayout(row)
            layout.setContentsMargins(8, 4, 8, 4)
            layout.addWidget(DragHandle(self.favourites, item, name))
            number = subtitle(str(i + 1))
            number.setMinimumWidth(24)
            layout.addWidget(number)
            label = self.row_label(name)
            label.setObjectName("title")
            layout.addWidget(label, 1)
            remove = icon_button(f"Remove {name} from favourites", "list-remove")
            remove.setObjectName("removeChannel")
            remove.clicked.connect(lambda _checked=False, value=service: self.remove_favourite(value))
            layout.addWidget(remove)
            item.setSizeHint(row.sizeHint())
            self.favourites.setItemWidget(item, row)

    def update_favourite_selection(self, *_args):
        for i in range(self.favourites.count()):
            item = self.favourites.item(i)
            row = self.favourites.itemWidget(item)
            if row is not None and row.objectName() == "preferenceRow":
                row.setProperty("selected", item.isSelected())
                row.style().unpolish(row)
                row.style().polish(row)
                row.update()

    def add_favourite(self, entry):
        if (self.worker is not None or self.pending_operation or self.favourites.dragged is not None
                or entry["service_uuid"] in self.favourite_order()):
            return
        self.append_favourite(entry)
        self.render_available()
        self.render_favourites()
        self.refresh_controls()

    def remove_favourite(self, service):
        if self.worker is not None or self.pending_operation or self.favourites.dragged is not None:
            return
        for i in range(self.favourites.count()):
            if self.favourites.item(i).data(Qt.ItemDataRole.UserRole)["service_uuid"] == service:
                self.favourites.takeItem(i)
                break
        self.render_available()
        self.render_favourites()
        self.refresh_controls()

    def move_favourite(self, service, direction):
        if self.worker is not None or self.pending_operation or self.favourites.dragged is not None:
            return
        order = self.favourite_order()
        if service not in order:
            return
        row = order.index(service)
        target = row + direction
        if 0 <= target < self.favourites.count():
            self.favourites.insertItem(target, self.favourites.takeItem(row))
            self.favourites.setCurrentRow(target)
            self.render_favourites()
            self.refresh_controls()

    def move_selected_favourite(self, direction):
        item = self.favourites.currentItem()
        if item is not None and isinstance(item.data(Qt.ItemDataRole.UserRole), dict):
            self.move_favourite(item.data(Qt.ItemDataRole.UserRole)["service_uuid"], direction)

    def reordered(self, *_args):
        # Rebuild native row widgets only after Qt has completed the model move.
        QTimer.singleShot(0, self.finish_reorder)

    def finish_reorder(self):
        self.render_favourites()
        self.refresh_controls()

    def use_channels(self):
        if not self.can_save_favourites():
            return
        if self.first_run and not self.can_visit(self.page_info["channels"][0]):
            return
        if not self.languages_page.confirm_discard():
            return
        if self.timeshift_page is not None and not self.timeshift_page.confirm_discard():
            return
        if self.favourites.dragged is not None:
            return
        selected = [self.favourites.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.favourites.count())]
        if selected:
            frontend, position = self.tuners.currentData(), self.position.value()
            prepared = self.source_ready and (frontend, position) == (self.saved.get("frontend"), self.saved.get("position", 1))
            def save():
                if not prepared:
                    self.receiver.prepare(frontend, position, self.cancelled)
                    return self.receiver.map_channels(selected)
                return self.receiver.map_channels(selected, playback_safe=True)
            self.begin("map", save, disruptive=not prepared)

    def completed(self, stage, result, error):
        self.worker.join()
        self.worker = None
        if error:
            self.status.setText(error)
            if stage == "configure":
                self.source_ready = False
            if stage == "scan":
                self.scan_progress.setRange(0, 1)
                self.scan_progress.setValue(0)
        elif stage == "connect":
            self.tuners.blockSignals(True)
            self.tuners.clear()
            self.servers.clear()
            for server in result["servers"]:
                self.servers.addItem(server["name"] + " — " + server["address"], server["url"])
            self.server_row.setVisible(bool(result["servers"]))
            self.receiver_row.setVisible(bool(result["servers"]))
            if result["url"]:
                self.url.setText(result["url"])
            preferred = self.saved.get("frontend")
            missing = preferred and preferred not in dict(result["tuners"])
            if missing:
                self.tuners.addItem(self.saved.get("name", "Saved tuner") + " — unavailable", None)
            for uuid, name in result["tuners"]:
                self.tuners.addItem(name, uuid)
            index = self.tuners.findData(preferred) if preferred else -1
            self.tuners.setCurrentIndex(index if index >= 0 else 0)
            self.tuners.blockSignals(False)
            self.status.setText(
                "Connection cancelled." if self.cancelled.is_set() else
                "Your saved tuner is unavailable. Check its power and network connection, then retry or choose another tuner." if missing else
                "Tuner connected. Search for channels or edit your saved selection." if result["tuners"] else
                "Choose a receiver above to connect." if result["servers"] else
                "No tuner found. Check its power and network connection, then choose Search.")
            if not self.cancelled.is_set():
                self.save_selection()
        elif stage == "scan":
            order, baseline = self.favourite_order(), list(self.saved_order)
            retained = [entry for entry in self.candidates if entry["service_uuid"] in order]
            self.show_channels(retained + result, order)
            self.saved_order = baseline
            self.scan_complete = bool(result) and not self.cancelled.is_set()
            self.scan_progress.setRange(0, 1)
            self.scan_progress.setValue(1 if self.scan_complete else 0)
            self.scan_count.setText(f"{channel_count(len(result))} found" +
                                    (" · Search stopped" if self.cancelled.is_set() else ""))
            self.status.setText(self.scan_summary or ("Search stopped." if self.cancelled.is_set() else
                                "Search complete." if result else "No channels found. Try another search."))
        elif stage == "map":
            self.selected = result
            self.saved_order = self.favourite_order()
            super().accept()
        elif stage == "configure":
            self.saved = result
            self.source_ready = True
            self.status.setText("Tuner settings applied. TV resumes live when you close Preferences.")
        self.refresh_controls()

    def cancel(self):
        self.cancelled.set()
        self.status.setText("Stopping… please wait.")
        self.refresh_controls()

    def reject(self):
        if self.worker is not None or self.pending_operation:
            if self.stage != "map":
                self.cancel()
            return
        if self.favourite_order() != self.saved_order:
            answer = QMessageBox.question(self, "Unsaved favourites", "Discard your unsaved favourite changes?",
                                          QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                          QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Discard:
                return
        if self.timeshift_page is not None and not self.timeshift_page.confirm_discard():
            return
        if not self.languages_page.confirm_discard():
            return
        super().reject()
