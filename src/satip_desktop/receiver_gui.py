"""Native tuner setup, channel search and saved-channel selection."""
import json
import threading
import html

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QShortcut, QKeySequence
from pathlib import Path

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLayout,
                              QLineEdit, QListWidget, QListWidgetItem, QSpinBox,
                              QVBoxLayout, QHBoxLayout, QWidget, QStackedWidget, QScrollArea,
                              QProgressBar, QAbstractItemView, QPushButton, QMessageBox)

from .widgets import DragHandle, FavouriteList, ProgrammeLabel, icon_button
from .preferences_pages import (
    LanguagesPage,
    LogosPage,
    PlaybackPage,
    PreferenceGroup,
    TimeshiftPage,
    channel_count,
    language_name,
    subtitle,
)
from .backup import export_backup, load_backup, match_favourites
from .core.satellites import DEFAULT_SATELLITE, priority_frequencies, satellite_label
from .receiver import Receiver
from .config import Preferences
from .languages import channel_languages


class PreferencesDialog(QDialog):
    """Shared Preferences shell, also used by the tuner-free demo."""
    def __init__(self, parent=None, *, first_run=False):
        super().__init__(parent)
        self.first_run = first_run
        self.setWindowTitle(self.tr("Set Up TV") if first_run else self.tr("Preferences"))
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
        body.setSpacing(16)
        self.navigation = QListWidget()
        self.navigation.setObjectName("preferencesNavigation")
        self.navigation.setAccessibleName(self.tr("Preferences pages"))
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
        self.back_button = QPushButton(self.tr("Back"))
        self.back_button.setVisible(first_run)
        self.back_button.clicked.connect(self.go_back)
        footer.addWidget(self.back_button)
        self.close_button = QPushButton(self.tr("Cancel") if first_run else self.tr("Close"))
        self.close_button.clicked.connect(self.reject)
        footer.addWidget(self.close_button)
        self.cancel_button = QPushButton(self.tr("Stop Search"))
        self.cancel_button.hide()
        footer.addWidget(self.cancel_button)
        footer.addStretch()
        self.primary_button = QPushButton(self.tr("Continue") if first_run else self.tr("Save"))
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
        self.step_label.setText(
            self.tr("Step {step} of {total}").format(step=index + 1, total=self.pages.count())
        )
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

    def is_busy(self):
        return False

    def force_close(self):
        super().reject()


class LocalSettingsDialog(PreferencesDialog):
    """Settings available during tuner-free demo playback."""

    def __init__(self, preferences, save_timeshift, parent=None, *, save_playback=None,
                 logo_store=None, on_logos_changed=None):
        super().__init__(parent)
        self.playback_page = PlaybackPage(preferences, save_playback)
        self.timeshift_page = TimeshiftPage(preferences, save_timeshift)
        self.logos_page = LogosPage(logo_store, self)
        if on_logos_changed is not None:
            self.logos_page.logos_changed.connect(on_logos_changed)
        self.logos_page.busy_changed.connect(lambda _busy: self.refresh_page_action())
        self.logos_page.logos_changed.connect(self.refresh_page_action)
        self.add_page(
            "playback",
            self.tr("Playback"),
            self.tr("Configure hardware video decoding and audio preferences."),
            self.playback_page,
            scroll=True,
        )
        self.add_page(
            "timeshift",
            self.tr("Time shifting"),
            self.tr("Pause and rewind TV with local storage."),
            self.timeshift_page,
            scroll=True,
        )
        self.add_page(
            "logos",
            self.tr("Logos"),
            self.tr("Download optional TV station logos for the sidebar and TV Guide."),
            self.logos_page,
            scroll=True,
        )
        self.show_page("timeshift")

    def can_visit(self, index):
        if self.logos_page.busy():
            return index == self.pages.currentIndex()
        return True

    def refresh_page_action(self):
        super().refresh_page_action()
        busy = self.logos_page.busy()
        self.navigation.setEnabled(not busy)
        self.close_button.setEnabled(not busy)
        key = self.current_page()
        if key == "logos":
            self.primary_button.setText(self.logos_page.primary_action_text())
        else:
            self.primary_button.setText(self.tr("Save"))
        self.primary_button.setEnabled(not busy)

    def activate_primary(self):
        if not self.primary_button.isEnabled():
            return
        key = self.current_page()
        if key == "playback":
            self.playback_page.save()
        elif key == "logos":
            self.logos_page.start_download()
        else:
            self.timeshift_page.save()

    def reject(self):
        if self.logos_page.busy():
            self.logos_page.cancel_download()
            return
        if self.playback_page.confirm_discard() and self.timeshift_page.confirm_discard():
            super().reject()

    def force_close(self):
        if self.logos_page.busy():
            self.logos_page.cancel_download()
        super().force_close()


class ReceiverDialog(PreferencesDialog):
    result_ready = Signal(str, object, str)
    progress = Signal(object)

    def __init__(self, backend, tables, parent=None, *, source_ready=False, before_change=None,
                 preferences=None, save_timeshift=None, save_languages=None, save_playback=None,
                 save_ui_language=None, logo_store=None, on_logos_changed=None, first_run=False):
        super().__init__(parent, first_run=first_run)
        self.backend = backend
        self.receiver = Receiver(backend, tables)
        self.saved = self.receiver.selection()
        self.source_ready = source_ready
        self.before_change = before_change
        self.language_preferences = preferences or Preferences()
        self.save_language_settings = save_languages
        self.save_ui_language_settings = save_ui_language
        self.save_playback_settings = save_playback
        self.save_timeshift_settings = save_timeshift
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
        connection = PreferenceGroup(self.tr("Network receiver"))
        buttons = QHBoxLayout()
        self.connect_button = QPushButton(self.tr("Search"))
        self.connect_button.setAccessibleName(self.tr("Search for tuners"))
        self.connect_button.clicked.connect(lambda: self.connect_backend(discover_all=True))
        self.retry_button = icon_button(self.tr("Retry connection"), "view-refresh")
        self.retry_button.clicked.connect(lambda: self.connect_backend(restoring=True))
        buttons.addWidget(self.connect_button)
        self.connect_button.setVisible(first_run)
        buttons.addWidget(self.retry_button)
        buttons.addStretch()
        search_controls = QWidget()
        search_controls.setLayout(buttons)
        connection.add_row(self.tr("Find a tuner"), self.tr("Search your network for SAT-IP receivers."), search_controls)
        self.servers = QComboBox()
        self.servers.setAccessibleName(self.tr("Available receivers"))
        self.server_button = icon_button(self.tr("Connect to receiver"), "network-wired")
        self.server_button.clicked.connect(self.connect_selected_server)
        self.server_row = QWidget()
        server_layout = QHBoxLayout(self.server_row)
        server_layout.setContentsMargins(0, 0, 0, 0)
        server_layout.addWidget(self.servers, 1)
        server_layout.addWidget(self.server_button)
        self.receiver_row = connection.add_row(
            self.tr("Receiver"), self.tr("Choose a receiver when several are available."), self.server_row
        )
        self.receiver_row.hide()
        self.server_row.hide()
        self.advanced = QCheckBox()
        self.advanced.setAccessibleName(self.tr("Manual connection"))
        self.advanced.setChecked(False)
        connection.add_row(
            self.tr("Connect by address"),
            self.tr("Use this if network search cannot find your receiver."),
            self.advanced,
        )
        self.manual_fields = QWidget()
        manual_layout = QFormLayout(self.manual_fields)
        manual_layout.setContentsMargins(12, 8, 12, 8)
        manual_layout.setVerticalSpacing(8)
        self.url = QLineEdit(self.saved.get("url", ""))
        self.url.setPlaceholderText("http://receiver-address:38400/description.xml")
        manual_layout.addRow(self.tr("Device description address"), self.url)
        self.manual_button = QPushButton(self.tr("Connect"))
        self.manual_button.setAccessibleName(self.tr("Connect to address"))
        self.manual_button.clicked.connect(lambda: self.connect_backend())
        manual_layout.addRow(self.manual_button)
        connection.rows.addWidget(self.manual_fields)
        self.manual_fields.hide()
        self.advanced.toggled.connect(self.manual_fields.setVisible)
        self.connection_group = connection
        tuner_layout.addWidget(connection)

        tuner_group = PreferenceGroup(self.tr("Satellite tuner"))
        self.tuners = QComboBox()
        self.tuners.setAccessibleName(self.tr("Satellite tuner"))
        if self.saved.get("frontend"):
            saved_name = self.saved.get("name", self.tr("Saved tuner"))
            self.tuners.addItem(
                saved_name if self.opened else self.tr("{name} — waiting for connection").format(name=saved_name),
                self.saved["frontend"] if self.opened else None,
            )
        tuner_group.add_row(self.tr("Satellite tuner"), self.tr("Use a tuner that is available for this app."), self.tuners)
        self.position = QSpinBox()
        self.position.setRange(1, 4)
        self.position.setValue(self.saved.get("position", 1))
        self.position.setToolTip(self.tr("DiSEqC satellite input (1–4). Input 1 is used for single-satellite installations."))
        tuner_group.add_row(
            self.tr("Satellite input"),
            self.tr("DiSEqC input 1–4. Each input remembers its own satellite."),
            self.position,
        )
        self.satellite = QComboBox()
        self.satellite.setAccessibleName(self.tr("Satellite"))
        for entry in self.receiver.available_satellites():
            self.satellite.addItem(entry["label"], entry["id"])
        self._sync_satellite_combo(self.position.value())
        tuner_group.add_row(self.tr("Satellite"), self.tr("Orbital position assigned to the selected input."), self.satellite)
        self.tuner_group = tuner_group
        tuner_layout.addWidget(tuner_group)
        tuner_layout.addStretch()
        self.add_page("tuner", self.tr("Tuner"), self.tr("Connect to a SAT-IP receiver on your network."), tuner_page, scroll=True)

        search_page = QWidget()
        search_layout = QVBoxLayout(search_page)
        search_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.setSpacing(16)
        self.scan_button = QPushButton(self.tr("Search"))
        self.scan_button.setAccessibleName(self.tr("Search for channels"))
        self.scan_button.clicked.connect(self.scan)
        search_group = PreferenceGroup(self.tr("Channel search"))
        self.search_row = search_group.add_row(
            self._satellite_summary(), self.tr("Find supported free-to-air HD and SD TV channels."), self.scan_button
        )
        self.scan_mode = QComboBox()
        self.scan_mode.setAccessibleName(self.tr("Search mode"))
        self.scan_mode.addItem(self.tr("Full search"), "full")
        self.scan_mode.addItem(self.tr("Quick search (major frequencies)"), "quick")
        self.scan_mode_row = search_group.add_row(
            self.tr("Search mode"),
            self.tr("Quick search checks major transponders first for faster setup."),
            self.scan_mode,
        )
        self.parallel_scan = QCheckBox()
        self.parallel_scan.setAccessibleName(self.tr("Use additional tuners for faster search"))
        self.parallel_scan.setChecked(False)
        self.parallel_row = search_group.add_row(
            self.tr("Use additional tuners"),
            self.tr("Scan in parallel using other idle tuners on the same SAT-IP receiver."),
            self.parallel_scan,
        )
        self.parallel_row.hide()
        search_layout.addWidget(search_group)
        self.scan_progress = QProgressBar()
        self.scan_progress.setRange(0, 1)
        self.scan_progress.setValue(0)
        search_layout.addWidget(self.scan_progress)
        self.scan_count = QLabel(self.tr("Ready to search"))
        self.scan_count.setObjectName("title")
        search_layout.addWidget(self.scan_count)
        self.found_list = QListWidget()
        self.found_list.setAccessibleName(self.tr("Channels found during search"))
        search_layout.addWidget(self.found_list, 1)
        if first_run:
            self.add_page(
                "search",
                self.tr("Search channels"),
                self.tr("Find TV channels on {satellite}.").format(satellite=self._satellite_summary()),
                search_page,
            )

        self.languages_page = LanguagesPage(
            self.language_preferences,
            self.apply_languages,
            save_ui_language=self.apply_ui_language,
        )

        channel_page = QWidget()
        channel_layout = QVBoxLayout(channel_page)
        channel_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        channel_layout.setContentsMargins(0, 0, 0, 0)
        channel_layout.setSpacing(12)
        if not first_run:
            self.found_list.hide()
            search_layout.removeWidget(self.found_list)
            channel_layout.addWidget(search_page)
        channel_layout.addWidget(subtitle(self.tr("Drag favourites to reorder, or select one and press Alt+↑/↓.")))
        lists = QHBoxLayout()
        available_column = QVBoxLayout()
        available_column.addWidget(QLabel(self.tr("Available channels")))
        self.filter = QLineEdit()
        self.filter.setPlaceholderText(self.tr("Filter channels…"))
        self.filter.setClearButtonEnabled(True)
        self.filter.setAccessibleName(self.tr("Filter available channels"))
        self.filter.textChanged.connect(self.render_available)
        available_column.addWidget(self.filter)
        self.list = QListWidget()
        self.list.setObjectName("channelRows")
        self.list.setSpacing(4)
        self.list.setAccessibleName(self.tr("Available channels not in favourites"))
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        available_column.addWidget(self.list, 1)
        self.empty_channels = QLabel()
        self.empty_channels.setWordWrap(True)
        available_column.addWidget(self.empty_channels)
        self.favourites = FavouriteList()
        self.favourites.setObjectName("channelRows")
        self.favourites.setSpacing(4)
        self.favourites.setAccessibleName(self.tr("Your favourites in viewing order"))
        self.favourites.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.favourites.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.favourites.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        favourite_column = QVBoxLayout()
        fav_header = QHBoxLayout()
        fav_header.addWidget(QLabel(self.tr("Your favourites")))
        fav_header.addStretch(1)
        self.export_button = QPushButton(self.tr("Export…"))
        self.export_button.setAccessibleName(self.tr("Export favourites and settings"))
        self.export_button.setToolTip(self.tr("Save favourites and preferences to a JSON backup file"))
        self.export_button.setAutoDefault(False)
        self.export_button.clicked.connect(self.export_backup_dialog)
        self.import_button = QPushButton(self.tr("Import…"))
        self.import_button.setAccessibleName(self.tr("Import favourites and settings"))
        self.import_button.setToolTip(self.tr("Restore favourites and preferences from a JSON backup file"))
        self.import_button.setAutoDefault(False)
        self.import_button.clicked.connect(self.import_backup_dialog)
        self.export_button.setVisible(not first_run)
        self.import_button.setVisible(not first_run)
        fav_header.addWidget(self.export_button)
        fav_header.addWidget(self.import_button)
        favourite_column.addLayout(fav_header)
        self.selection_count = QLabel(self.tr("{count} favourites").format(count=0))
        favourite_column.addWidget(self.selection_count)
        favourite_column.addWidget(self.favourites, 1)
        self.favourites.model().rowsMoved.connect(self.reordered)
        self.favourites.currentRowChanged.connect(self.update_favourite_selection)
        self.unsaved = QLabel(self.tr("You have unsaved changes."))
        favourite_column.addWidget(self.unsaved)
        self.favourites.drag_started.connect(self.refresh_controls)
        self.favourites.drag_finished.connect(self.refresh_controls)
        lists.addLayout(available_column, 1)
        lists.addLayout(favourite_column, 1)
        channel_layout.addLayout(lists, 1)
        if first_run:
            self.add_page("languages", self.tr("Languages"), self.tr("Choose your preferred audio languages."), self.languages_page)
            self.add_page("channels", self.tr("Pick favourites"), self.tr("Add channels in the order you want to watch them."), channel_page)
        else:
            self.add_page("channels", self.tr("Channels"), self.tr("Search for channels and edit your favourites."), channel_page)
            self.add_page("languages", self.tr("Languages"), self.tr("Choose your preferred audio languages."), self.languages_page)
        self.playback_page = None
        self.timeshift_page = None
        self.logos_page = None
        if not first_run:
            self.playback_page = PlaybackPage(self.language_preferences, save_playback)
            self.add_page(
                "playback",
                self.tr("Playback"),
                self.tr("Configure hardware video decoding and audio preferences."),
                self.playback_page,
                scroll=True,
            )
            self.timeshift_page = TimeshiftPage(self.language_preferences, save_timeshift)
            self.add_page(
                "timeshift",
                self.tr("Time shifting"),
                self.tr("Pause and rewind TV with local storage."),
                self.timeshift_page,
                scroll=True,
            )
            self.logos_page = LogosPage(logo_store, self)
            if on_logos_changed is not None:
                self.logos_page.logos_changed.connect(on_logos_changed)
            self.logos_page.busy_changed.connect(lambda _busy: self.refresh_controls())
            self.logos_page.logos_changed.connect(self.refresh_page_action)
            self.add_page(
                "logos",
                self.tr("Logos"),
                self.tr("Download optional TV station logos for the sidebar and TV Guide."),
                self.logos_page,
                scroll=True,
            )

        self.status.setText(self.tr("Search for a satellite tuner to get started."))
        if self.opened:
            self.status.setText(self.tr("TV continues while you edit favourites. Tuner changes and searches ask before interrupting TV."))
        self.cancel_button.clicked.connect(self.cancel)
        cached = backend.directory / "scan-results.json"
        if cached.exists():
            self.show_channels(json.loads(cached.read_text()).get("channels", []), self.receiver.saved_services())
            # A cached catalogue may come from a cancelled or partial search,
            # so its presence alone does not unlock first-run setup.
            self.scan_complete = not first_run and bool(self.candidates)
        self.show_page("tuner" if first_run or not self.favourites.count() else "channels")
        for keys, direction in (("Alt+Up", -1), ("Alt+Down", 1)):
            shortcut = QShortcut(QKeySequence(keys), self.favourites)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda step=direction: self.move_selected_favourite(step))
        self.languages_page.changed.connect(self.language_draft_changed)
        self.tuners.currentIndexChanged.connect(self.save_selection)
        self.position.valueChanged.connect(self._position_changed)
        self.satellite.currentIndexChanged.connect(self.save_selection)
        self.progress.connect(self.update_progress, Qt.ConnectionType.QueuedConnection)
        self.result_ready.connect(self.completed, Qt.ConnectionType.QueuedConnection)
        self.refresh_controls()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.opened and not self.first_run:
            self.opened = True
            QTimer.singleShot(0, lambda: self.connect_backend(restoring=True) if self.isVisible() else None)

    def _logos_busy(self):
        return self.logos_page is not None and self.logos_page.busy()

    def is_busy(self):
        return self.worker is not None or self.pending_operation

    def force_close(self):
        if self._logos_busy():
            self.logos_page.cancel_download()
        self.cancelled.set()
        super().force_close()

    def can_visit(self, index):
        if self.worker is not None or self.pending_operation or self._logos_busy():
            return index == self.pages.currentIndex()
        if not self.first_run:
            return True
        connected = bool(self.tuners.currentData()) and self.backend.running
        return (index == 0 or connected and (index == 1 or self.scan_complete and
                (index == 2 or self.languages_committed)))

    def refresh_page_action(self):
        super().refresh_page_action()
        busy = self.worker is not None or self.pending_operation or self._logos_busy()
        key = self.current_page()
        connected = bool(self.tuners.currentData()) and self.backend.running
        self.navigation.setEnabled(not busy)
        self.back_button.setEnabled(not busy and self.pages.currentIndex() > 0)
        self.close_button.setEnabled(not busy)
        if self.first_run:
            enabled = {"tuner": connected, "search": self.scan_complete,
                       "languages": self.languages_page.can_save(),
                       "channels": self.can_save_favourites()}[key]
            self.primary_button.setText(self.tr("Continue"))
        else:
            enabled = {"tuner": True, "channels": self.can_save_favourites(),
                       "languages": self.languages_page.can_save(),
                       "playback": True, "timeshift": True, "logos": True}[key]
            self.primary_button.setText(
                self.tr("Search") if key == "tuner"
                else self.tr("Save and Close") if key == "channels"
                else self.logos_page.primary_action_text() if key == "logos" and self.logos_page is not None
                else self.tr("Save")
            )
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
        elif key == "playback":
            self.playback_page.save()
        elif key == "timeshift":
            self.timeshift_page.save()
        elif key == "logos" and self.logos_page is not None:
            self.logos_page.start_download()

    def refresh_controls(self, *_args):
        busy = self.worker is not None or self.pending_operation
        connected = bool(self.tuners.currentData()) and self.backend.running
        count = len(self.favourite_order())
        self.selection_count.setText(self.tr("{count} favourites").format(count=count))
        order = self.favourite_order()
        self.unsaved.setVisible(order != self.saved_order)
        has_quick = bool(priority_frequencies(self.current_satellite()))
        if not has_quick and self.scan_mode.currentData() != "full":
            self.scan_mode.setCurrentIndex(0)
        siblings = self.receiver.sibling_frontends(self.tuners.currentData() or "")
        self.parallel_row.setVisible(bool(siblings))
        for control in (self.connect_button, self.retry_button, self.manual_button, self.url,
                        self.servers, self.tuners, self.position, self.satellite, self.list, self.favourites,
                        self.filter, self.languages_page, self.export_button, self.import_button):
            control.setEnabled(not busy)
        self.scan_mode.setEnabled(not busy and has_quick)
        self.parallel_scan.setEnabled(not busy and connected and bool(siblings))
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

    def current_satellite(self):
        return self.satellite.currentData() or DEFAULT_SATELLITE

    def _satellite_summary(self):
        label = self.satellite.currentText() or satellite_label(DEFAULT_SATELLITE)
        pos = self.position.value()
        return self.tr("{satellite} · Input {position}").format(satellite=label, position=pos) if pos != 1 else label

    def _update_satellite_labels(self):
        summary = self._satellite_summary()
        if hasattr(self, "search_row"):
            self.search_row.heading.setText(summary)
        if "search" in self.page_info:
            index, title, _desc = self.page_info["search"]
            desc = self.tr("Find TV channels on {satellite}.").format(satellite=summary)
            self.page_info["search"] = (index, title, desc)
            if self.current_page() == "search":
                self.description.setText(desc)

    def _sync_satellite_combo(self, position):
        sat = self.receiver.satellite_for(position, self.saved)
        self.satellite.blockSignals(True)
        index = self.satellite.findData(sat)
        if index < 0:
            self.satellite.addItem(satellite_label(sat), sat)
            index = self.satellite.count() - 1
        self.satellite.setCurrentIndex(index)
        self.satellite.blockSignals(False)

    def _position_changed(self, position):
        self._sync_satellite_combo(position)
        self._update_satellite_labels()
        self.save_selection()

    def _saved_tuple(self):
        saved_pos = self.saved.get("position", 1)
        return (self.saved.get("frontend"), saved_pos, self.receiver.satellite_for(saved_pos, self.saved))

    def save_selection(self, *_args):
        self._update_satellite_labels()
        frontend = self.tuners.currentData()
        if frontend and self.worker is None and not self.pending_operation:
            position = self.position.value()
            sat = self.current_satellite()
            changed = (frontend, position, sat) != self._saved_tuple()
            if self.first_run and changed:
                self.scan_complete = False
                self.languages_committed = False
            if self.source_ready and changed:
                name = self.tuners.currentText()
                def apply():
                    self.receiver.prepare(frontend, position, self.cancelled, satellite=sat)
                    self.receiver.remember(frontend, name, position, satellite=sat)
                    return self.receiver.selection()
                self.begin("configure", apply)
                return
            try:
                self.receiver.remember(frontend, self.tuners.currentText(), position, satellite=sat)
                self.saved = self.receiver.selection()
                self.url.setText(self.saved.get("url", ""))
            except (OSError, ValueError):
                self.status.setText(self.tr("Could not save your tuner selection. Check that your settings folder is writable."))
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
                    self.status.setText(self.tr("Change cancelled."))
                    if stage == "configure":
                        self.tuners.blockSignals(True)
                        self.position.blockSignals(True)
                        index = self.tuners.findData(self.saved.get("frontend"))
                        if index >= 0:
                            self.tuners.setCurrentIndex(index)
                        self.position.setValue(self.saved.get("position", 1))
                        self._sync_satellite_combo(self.position.value())
                        self.tuners.blockSignals(False)
                        self.position.blockSignals(False)
                        self._update_satellite_labels()
                    self.refresh_controls()
            reason = {
                "connect": self.tr("Connecting to a tuner"),
                "scan": self.tr("Searching for channels"),
                "configure": self.tr("Changing the tuner or satellite input"),
                "map": self.tr("Preparing a new TV source"),
            }[stage]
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
            self.scan_count.setText(self.tr("{count} found").format(count=channel_count(0)))
            self.show_page("search" if self.first_run else "channels")
        self.cancel_button.setText(self.tr("Stop Search") if stage == "scan" else self.tr("Cancel"))
        self.status.setText({
            "connect": self.tr("Looking for your satellite tuner…"),
            "scan": self.tr("Preparing channel search…"),
            "map": self.tr("Saving your channels…"),
            "configure": self.tr("Applying tuner settings…"),
        }[stage])
        def run():
            try:
                self.result_ready.emit(stage, action(), "")
            except Exception as error:
                message = (
                    str(error)
                    if isinstance(error, ValueError)
                    else self.tr("Could not complete TV setup. Please try again.")
                )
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
        frontend, position, sat = self.tuners.currentData(), self.position.value(), self.current_satellite()
        if not frontend or self.worker is not None:
            return
        mode = self.scan_mode.currentData() or "full"
        parallel = self.parallel_scan.isChecked() and self.parallel_scan.isEnabled()
        self._last_scan_satellite = sat
        self.begin("scan", lambda: self.receiver.scan(
            frontend, position, self.cancelled, self.progress.emit,
            satellite=sat, mode=mode, parallel=parallel))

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
            self.scan_count.setText(self.tr("{count} found").format(count=channel_count(len(channels))))
            if self.found_list.count() != len(channels):
                self.found_list.clear()
                self.found_list.addItems([entry["name"] for entry in channels])
            self.scan_progress.setFormat(
                self.tr("{completed} of {total} frequencies").format(
                    completed=value["completed"], total=value["total"]
                )
            )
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

    def apply_ui_language(self, ui_language):
        from dataclasses import replace
        if self.save_ui_language_settings is not None and not self.save_ui_language_settings(ui_language):
            return False
        self.language_preferences = replace(self.language_preferences, ui_language=ui_language)
        return True

    def row_label(self, text):
        label = ProgrammeLabel()
        label.setAccessibleName(self.tr("Channel"))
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
            parts = [name]
            if len({item.get("satellite", DEFAULT_SATELLITE) for item in self.candidates}) > 1:
                parts.append(satellite_label(entry.get("satellite", DEFAULT_SATELLITE)))
            parts.append(", ".join(language_name(code) for code in sorted(channel_languages(entry))))
            label.setToolTip("<qt>" + html.escape(" · ".join(parts)) + "</qt>")
            layout.addWidget(label, 1)
            button = icon_button(self.tr("Add {name} to favourites").format(name=name), "list-add")
            button.setText(self.tr("Add"))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.setMinimumWidth(46)
            button.setObjectName("addChannel")
            button.clicked.connect(lambda _checked=False, value=entry: self.add_favourite(value))
            layout.addWidget(button)
            item.setSizeHint(row.sizeHint())
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
        self.empty_channels.setText(
            self.tr("No channels match your name or language filter, or all matches are already favourites. Check Languages.")
            if self.candidates
            else self.tr("No channels found yet. Search for channels first.")
        )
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
            remove = icon_button(self.tr("Remove {name} from favourites").format(name=name), "list-remove")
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

    def _current_preferences_snapshot(self):
        from dataclasses import replace
        prefs = self.language_preferences
        if self.playback_page is not None:
            hw, surr, acc = self.playback_page.saved
            prefs = replace(prefs, hardware_decoding=hw, prefer_surround=surr, include_accessibility_audio=acc)
        if self.timeshift_page is not None:
            ts_en, ts_gib = self.timeshift_page.saved
            prefs = replace(prefs, timeshift_enabled=ts_en, timeshift_gib=ts_gib)
        return prefs

    def export_backup_dialog(self):
        if self.worker is not None or self.pending_operation:
            return
        filename, _selected = QFileDialog.getSaveFileName(
            self,
            self.tr("Export Favourites and Settings"),
            "satip-desktop-backup.json",
            self.tr("JSON files (*.json)"),
        )
        if not filename:
            return
        self.export_backup_to(Path(filename))

    def export_backup_to(self, path):
        favourites = [self.favourites.item(i).data(Qt.ItemDataRole.UserRole)
                      for i in range(self.favourites.count())
                      if isinstance(self.favourites.item(i).data(Qt.ItemDataRole.UserRole), dict)]
        try:
            export_backup(Path(path), self._current_preferences_snapshot(), self.saved, favourites)
        except (OSError, ValueError) as exc:
            self.status.setText(self.tr("Export failed: {error}").format(error=exc))
            return False
        self.status.setText(self.tr("Exported {count} favourites and settings.").format(count=len(favourites)))
        return True

    def import_backup_dialog(self):
        if self.worker is not None or self.pending_operation:
            return
        filename, _selected = QFileDialog.getOpenFileName(
            self,
            self.tr("Import Favourites and Settings"),
            "",
            self.tr("JSON files (*.json)"),
        )
        if not filename:
            return
        self.import_backup_from(Path(filename))

    def import_backup_from(self, path):
        try:
            backup = load_backup(Path(path), base_preferences=self._current_preferences_snapshot())
        except ValueError as exc:
            self.status.setText(self.tr("Import failed: {error}").format(error=exc))
            return False
        prefs = backup["preferences"]
        if self.save_language_settings is not None:
            if self.save_language_settings(prefs.all_languages, list(prefs.audio_languages)):
                self.language_preferences = prefs
                self.languages_page.saved = (prefs.all_languages, list(prefs.audio_languages))
                self.languages_page.all_languages.setChecked(prefs.all_languages)
                self.languages_page.set_channels(self.candidates)
        if self.save_ui_language_settings is not None:
            if self.save_ui_language_settings(prefs.ui_language):
                self.languages_page.ui_language_saved = prefs.ui_language
                idx = self.languages_page.ui_language.findData(prefs.ui_language)
                self.languages_page.ui_language.setCurrentIndex(max(0, idx))
        if self.playback_page is not None and self.save_playback_settings is not None:
            if self.save_playback_settings(prefs.hardware_decoding, prefs.prefer_surround,
                                           prefs.include_accessibility_audio):
                self.playback_page.saved = (prefs.hardware_decoding, prefs.prefer_surround,
                                            prefs.include_accessibility_audio)
                self.playback_page.hardware_decoding.setChecked(prefs.hardware_decoding)
                self.playback_page.prefer_surround.setChecked(prefs.prefer_surround)
                self.playback_page.include_accessibility.setChecked(prefs.include_accessibility_audio)
        if self.timeshift_page is not None and self.save_timeshift_settings is not None:
            if self.save_timeshift_settings(prefs.timeshift_enabled, prefs.timeshift_gib):
                self.timeshift_page.saved = (prefs.timeshift_enabled, prefs.timeshift_gib)
                self.timeshift_page.enabled.setChecked(prefs.timeshift_enabled)
                self.timeshift_page.budget.setValue(prefs.timeshift_gib)
        src = backup["source"]
        if src.get("satellites") and self.saved.get("frontend"):
            try:
                self.receiver.remember(
                    self.saved["frontend"], self.saved.get("name", "Saved tuner"),
                    self.saved.get("position", 1), satellites=src["satellites"],
                )
                self.saved = self.receiver.selection()
                self._sync_satellite_combo(self.position.value())
                self._update_satellite_labels()
            except (OSError, ValueError):
                pass
        matched, missing = match_favourites(backup["favourites"], self.candidates)
        if matched:
            self.favourites.clear()
            for entry in matched:
                self.append_favourite(entry)
            self.render_available()
            self.render_favourites()
        self.refresh_controls()
        if matched and missing:
            self.status.setText(
                self.tr(
                    "Imported {matched} favourites ({missing} not found in current scan) and settings. "
                    "Choose Save and Close to apply favourites."
                ).format(matched=len(matched), missing=len(missing))
            )
        elif matched:
            self.status.setText(
                self.tr(
                    "Imported {matched} favourites and settings. Choose Save and Close to apply favourites."
                ).format(matched=len(matched))
            )
        elif backup["favourites"]:
            self.status.setText(
                self.tr(
                    "Imported settings, but none of the backed-up favourites match the current channel scan. "
                    "Search for channels first, then import again."
                )
            )
        else:
            self.status.setText(self.tr("Imported settings."))
        return True

    def use_channels(self):
        if not self.can_save_favourites():
            return
        if self.first_run and not self.can_visit(self.page_info["channels"][0]):
            return
        if not self.languages_page.confirm_discard():
            return
        if self.playback_page is not None and not self.playback_page.confirm_discard():
            return
        if self.timeshift_page is not None and not self.timeshift_page.confirm_discard():
            return
        if self.favourites.dragged is not None:
            return
        selected = [self.favourites.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.favourites.count())]
        if selected:
            frontend, position, sat = self.tuners.currentData(), self.position.value(), self.current_satellite()
            prepared = self.source_ready and (frontend, position, sat) == self._saved_tuple()
            def save():
                if not prepared:
                    self.receiver.prepare(frontend, position, self.cancelled, satellite=sat)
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
                saved_name = self.saved.get("name", self.tr("Saved tuner"))
                self.tuners.addItem(self.tr("{name} — unavailable").format(name=saved_name), None)
            for uuid, name in result["tuners"]:
                self.tuners.addItem(name, uuid)
            index = self.tuners.findData(preferred) if preferred else -1
            self.tuners.setCurrentIndex(index if index >= 0 else 0)
            self.tuners.blockSignals(False)
            self.status.setText(
                self.tr("Connection cancelled.") if self.cancelled.is_set() else
                self.tr("Your saved tuner is unavailable. Check its power and network connection, then retry or choose another tuner.") if missing else
                self.tr("Tuner connected. Search for channels or edit your saved selection.") if result["tuners"] else
                self.tr("Choose a receiver above to connect.") if result["servers"] else
                self.tr("No tuner found. Check its power and network connection, then choose Search.")
            )
            if not self.cancelled.is_set():
                self.save_selection()
        elif stage == "scan":
            order, baseline = self.favourite_order(), list(self.saved_order)
            scanned_sat = getattr(self, "_last_scan_satellite", self.current_satellite())
            retained = [entry for entry in self.candidates
                        if entry["service_uuid"] in order or entry.get("satellite", DEFAULT_SATELLITE) != scanned_sat]
            self.show_channels(retained + result, order)
            self.saved_order = baseline
            self.scan_complete = bool(result) and not self.cancelled.is_set()
            self.scan_progress.setRange(0, 1)
            self.scan_progress.setValue(1 if self.scan_complete else 0)
            found_text = self.tr("{count} found").format(count=channel_count(len(result)))
            self.scan_count.setText(
                self.tr("{summary} · Search stopped").format(summary=found_text)
                if self.cancelled.is_set()
                else found_text
            )
            self.status.setText(
                self.scan_summary
                or (
                    self.tr("Search stopped.") if self.cancelled.is_set()
                    else self.tr("Search complete.") if result
                    else self.tr("No channels found. Try another search.")
                )
            )
        elif stage == "map":
            self.selected = result
            self.saved_order = self.favourite_order()
            super().accept()
        elif stage == "configure":
            self.saved = result
            self.source_ready = True
            self.status.setText(self.tr("Tuner settings applied. TV resumes live when you close Preferences."))
        self.refresh_controls()

    def cancel(self):
        self.cancelled.set()
        self.status.setText(self.tr("Stopping… please wait."))
        self.refresh_controls()

    def reject(self):
        if self._logos_busy():
            self.logos_page.cancel_download()
            return
        if self.worker is not None or self.pending_operation:
            if self.stage != "map":
                self.cancel()
            return
        if self.favourite_order() != self.saved_order:
            answer = QMessageBox.question(
                self,
                self.tr("Unsaved favourites"),
                self.tr("Discard your unsaved favourite changes?"),
                                          QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                          QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Discard:
                return
        if self.playback_page is not None and not self.playback_page.confirm_discard():
            return
        if self.timeshift_page is not None and not self.timeshift_page.confirm_discard():
            return
        if not self.languages_page.confirm_discard():
            return
        super().reject()
