"""Reusable Preferences groups and independent local preference pages."""
import threading

from PySide6.QtCore import QCoreApplication, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .languages import language_counts, language_name as language_name
from .logos import DownloadCancelled, LogoStore, download_picons, format_size, remove_picons
from .widgets import icon_button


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
        layout.setSpacing(8)
        heading = QLabel(title)
        heading.setObjectName("title")
        layout.addWidget(heading)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(8)
        layout.addLayout(self.rows)

    def add_row(self, title, description, control=None):
        row = PreferenceRow()
        row.setObjectName("preferenceRow")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(3)
        heading = QLabel(title)
        heading.setObjectName("title")
        heading.setWordWrap(True)
        row.heading = heading
        text.addWidget(heading)
        row.subtitle = None
        if description:
            row.subtitle = subtitle(description)
            text.addWidget(row.subtitle)
        layout.addLayout(text, 1)
        if control is not None:
            layout.addWidget(control)
            if not control.accessibleName():
                control.setAccessibleName(title)
            heading.setBuddy(control)
        self.rows.addWidget(row)
        return row


def channel_count(count):
    if count == 1:
        return QCoreApplication.translate("preferences_pages", "{count} channel").format(count=count)
    return QCoreApplication.translate("preferences_pages", "{count} channels").format(count=count)


class LanguagesPage(QWidget):
    """Post-scan filtering, interface language and ordered playback preferences; no tuner access."""
    changed = Signal()

    def __init__(self, preferences, save, parent=None, *, save_ui_language=None):
        super().__init__(parent)
        self.save_settings = save
        self.save_ui_language = save_ui_language
        self.saved = (preferences.all_languages, list(preferences.audio_languages))
        self.ui_language_saved = getattr(preferences, "ui_language", "system")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        ui_group = PreferenceGroup(self.tr("Interface language"))
        self.ui_language = QComboBox()
        self.ui_language.setAccessibleName(self.tr("Interface language"))
        self.ui_language.addItem(self.tr("System default"), "system")
        self.ui_language.addItem("English", "en")
        self.ui_language.addItem("Deutsch", "de")
        ui_index = self.ui_language.findData(self.ui_language_saved)
        self.ui_language.setCurrentIndex(max(0, ui_index))
        ui_group.add_row(
            self.tr("Display language"),
            self.tr("Choose the application language. Restart the app to apply changes."),
            self.ui_language,
        )
        layout.addWidget(ui_group)

        group = PreferenceGroup(self.tr("Channel languages"))
        self.all_languages = QCheckBox()
        self.all_languages.setAccessibleName(self.tr("All languages"))
        self.all_languages.setChecked(self.saved[0])
        group.add_row(
            self.tr("All languages"),
            self.tr("Show every supported channel; keep existing favourites."),
            self.all_languages,
        )
        layout.addWidget(group)
        layout.addWidget(subtitle(self.tr("First choice at the top. Changes apply on the next channel change.")))
        self.list = QListWidget()
        self.list.setAccessibleName(self.tr("Discovered audio languages in preference order"))
        layout.addWidget(self.list, 1)
        arrows = QHBoxLayout()
        self.up = icon_button(self.tr("Move preferred language up"), "go-up")
        self.down = icon_button(self.tr("Move preferred language down"), "go-down")
        self.up.clicked.connect(lambda: self.move(-1))
        self.down.clicked.connect(lambda: self.move(1))
        arrows.addWidget(self.up)
        arrows.addWidget(self.down)
        arrows.addStretch()
        layout.addLayout(arrows)
        self.summary = QLabel(self.tr("Scan for channels to discover their audio languages."))
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.list.itemChanged.connect(self.refresh_controls)
        self.list.currentRowChanged.connect(self.refresh_controls)
        self.all_languages.toggled.connect(self.refresh_controls)
        self.ui_language.currentIndexChanged.connect(self.refresh_controls)
        self.refresh_controls()

    def selection(self):
        return (self.all_languages.isChecked(),
                [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())
                 if self.list.item(i).checkState() == Qt.CheckState.Checked])

    def ui_language_value(self):
        return self.ui_language.currentData() or "system"

    def ui_language_dirty(self):
        return self.ui_language_value() != self.ui_language_saved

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
        self.summary.setText(
            self.tr(
                "{channels} channels · {languages} audio languages. "
                "Multilingual channels count toward each language, but appear only once."
            ).format(channels=len(entries), languages=len(counts))
            if entries
            else self.tr("Scan for channels to discover their audio languages.")
        )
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
        audio_ready = self.list.count() > 0 and (all_languages or bool(selected))
        return audio_ready or (self.save_ui_language is not None and self.ui_language_dirty())

    def move(self, step):
        row = self.list.currentRow()
        if 0 <= row + step < self.list.count():
            self.list.insertItem(row + step, self.list.takeItem(row))
            self.list.setCurrentRow(row + step)
            self.refresh_controls()

    def dirty(self):
        # Keep saved languages visible even if absent from the current scan catalogue.
        present = {self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())}
        baseline = (self.saved[0], [code for code in self.saved[1] if code in present])
        return self.ui_language_dirty() or self.selection() != baseline

    def confirm_discard(self):
        return not self.dirty() or QMessageBox.question(
            self,
            self.tr("Unsaved language selection"),
            self.tr("Discard your unsaved language changes?"),
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Discard

    def save(self):
        ui_changed = self.ui_language_dirty()
        values = self.selection()
        has_audio = self.list.count() > 0
        if has_audio and not values[0] and not values[1]:
            self.status.setText(self.tr("Select at least one language or All languages."))
            return False
        if ui_changed and self.save_ui_language is not None:
            new_ui = self.ui_language_value()
            if not self.save_ui_language(new_ui):
                self.status.setText(self.tr("Cannot save language selection. Check your settings folder and try again."))
                return False
            self.ui_language_saved = new_ui
        if has_audio:
            if not self.save_settings(*values):
                self.status.setText(self.tr("Cannot save language selection. Check your settings folder and try again."))
                return False
            self.saved = values
        elif not ui_changed:
            self.status.setText(self.tr("Select at least one language or All languages."))
            return False
        if ui_changed:
            self.status.setText(self.tr("Saved. Restart the app to apply interface language changes."))
        else:
            self.status.setText(self.tr("Saved. Audio preferences apply on the next channel change or restart."))
        self.refresh_controls()
        return True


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
        group = PreferenceGroup(self.tr("Viewing history"))
        self.enabled = QCheckBox()
        self.enabled.setAccessibleName(self.tr("Enable local time shifting"))
        self.enabled.setChecked(self.saved[0])
        self.budget = QSpinBox()
        self.budget.setRange(1, 64)
        self.budget.setSuffix(" GiB")
        self.budget.setValue(self.saved[1])
        self.budget.setAccessibleName(self.tr("Maximum history storage"))
        self.budget.setEnabled(self.enabled.isChecked())
        self.enabled.toggled.connect(self.budget.setEnabled)
        group.add_row(
            self.tr("Local time shifting"),
            self.tr("Pause TV using local disk storage."),
            self.enabled,
        )
        group.add_row(
            self.tr("Maximum history storage"),
            self.tr("Keep at least 1 GiB free for other applications."),
            self.budget,
        )
        group.add_row(self.tr("Storage folder"), str(cache_directory()))
        layout.addWidget(group)
        layout.addWidget(subtitle(self.tr(
            "Returning to live, changing channel or closing clears history. "
            "Changes apply on the next channel change without interrupting TV."
        )))
        layout.addStretch()
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def dirty(self):
        return (self.enabled.isChecked(), self.budget.value()) != self.saved

    def confirm_discard(self):
        if not self.dirty():
            return True
        return QMessageBox.question(
            self,
            self.tr("Unsaved time-shift settings"),
            self.tr("Discard your unsaved time-shift changes?"),
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Discard

    def save(self):
        values = (self.enabled.isChecked(), self.budget.value())
        if self.save_settings(*values):
            self.saved = values
            self.status.setText(self.tr("Saved. Changes apply on the next channel change or app restart."))
        else:
            self.status.setText(self.tr(
                "Cannot save time-shift settings. Check that your settings folder is writable and try again."
            ))


class PlaybackPage(QWidget):
    """Hardware video decoding and audio-track selection preferences."""

    def __init__(self, preferences, save, parent=None):
        super().__init__(parent)
        self.save_settings = save or (lambda *_args: False)
        self.saved = (
            preferences.hardware_decoding,
            preferences.prefer_surround,
            preferences.include_accessibility_audio,
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        video_group = PreferenceGroup(self.tr("Video decoding"))
        self.hardware_decoding = QCheckBox()
        self.hardware_decoding.setAccessibleName(self.tr("Hardware video decoding"))
        self.hardware_decoding.setChecked(self.saved[0])
        video_group.add_row(
            self.tr("Hardware video decoding"),
            self.tr("Use GPU decoding (VA-API / auto-safe) to reduce CPU usage. Falls back to software decoding on failure."),
            self.hardware_decoding,
        )
        layout.addWidget(video_group)
        audio_group = PreferenceGroup(self.tr("Audio selection"))
        self.prefer_surround = QCheckBox()
        self.prefer_surround.setAccessibleName(self.tr("Prefer surround sound (5.1)"))
        self.prefer_surround.setChecked(self.saved[1])
        audio_group.add_row(
            self.tr("Prefer surround sound (5.1)"),
            self.tr("Choose Dolby 5.1 tracks and multichannel output when broadcast and supported by your audio device."),
            self.prefer_surround,
        )
        self.include_accessibility = QCheckBox()
        self.include_accessibility.setAccessibleName(self.tr("Include accessibility audio tracks"))
        self.include_accessibility.setChecked(self.saved[2])
        audio_group.add_row(
            self.tr("Include accessibility audio tracks"),
            self.tr("Allow audio description and hearing-impaired tracks during automatic track selection."),
            self.include_accessibility,
        )
        layout.addWidget(audio_group)
        layout.addWidget(subtitle(self.tr(
            "Hardware decoding changes take effect after restarting the app. "
            "Audio selection preferences apply on the next channel change; you can always switch tracks live from the control bar."
        )))
        layout.addStretch()
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def values(self):
        return (
            self.hardware_decoding.isChecked(),
            self.prefer_surround.isChecked(),
            self.include_accessibility.isChecked(),
        )

    def dirty(self):
        return self.values() != self.saved

    def confirm_discard(self):
        if not self.dirty():
            return True
        return QMessageBox.question(
            self,
            self.tr("Unsaved playback settings"),
            self.tr("Discard your unsaved playback changes?"),
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Discard

    def save(self):
        current = self.values()
        hw_changed = current[0] != self.saved[0]
        if self.save_settings(*current):
            self.saved = current
            if hw_changed:
                self.status.setText(self.tr("Saved. Restart the app to apply hardware decoding changes."))
            else:
                self.status.setText(self.tr("Saved. Audio preferences apply on the next channel change."))
            return True
        self.status.setText(self.tr(
            "Cannot save playback settings. Check that your settings folder is writable and try again."
        ))
        return False


class LogosPage(QWidget):
    """On-demand download and removal of optional TV station logos (picons)."""

    logos_changed = Signal()
    busy_changed = Signal(bool)
    _download_progress = Signal(object)
    _download_done = Signal(object, str, bool)

    def __init__(self, logo_store=None, parent=None, *, downloader=None, remover=None):
        super().__init__(parent)
        self.store = logo_store if logo_store is not None else LogoStore()
        self._downloader = downloader or download_picons
        self._remover = remover or remove_picons
        self._worker = None
        self._cancelled = threading.Event()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        group = PreferenceGroup(self.tr("Station logos"))
        actions = QWidget()
        actions_layout = QHBoxLayout(actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(8)
        self.download_button = QPushButton()
        self.download_button.setAutoDefault(False)
        self.download_button.clicked.connect(self.start_download)
        self.remove_button = QPushButton(self.tr("Remove"))
        self.remove_button.setAccessibleName(self.tr("Remove downloaded station logos"))
        self.remove_button.setAutoDefault(False)
        self.remove_button.clicked.connect(self.remove_logos)
        actions_layout.addWidget(self.download_button)
        actions_layout.addWidget(self.remove_button)

        self.status_row = group.add_row(self.tr("Logo pack"), " ", actions)
        self.storage_row = group.add_row(self.tr("Storage folder"), str(self.store.directory))
        layout.addWidget(group)

        self.progress_widget = QWidget()
        progress_layout = QVBoxLayout(self.progress_widget)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(8)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        progress_layout.addWidget(self.progress_bar)
        progress_row = QHBoxLayout()
        self.progress_label = subtitle("")
        self.cancel_button = QPushButton(self.tr("Cancel"))
        self.cancel_button.setAccessibleName(self.tr("Cancel logo download"))
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.cancel_download)
        progress_row.addWidget(self.progress_label, 1)
        progress_row.addWidget(self.cancel_button)
        progress_layout.addLayout(progress_row)
        self.progress_widget.hide()
        layout.addWidget(self.progress_widget)

        layout.addWidget(subtitle(self.tr(
            "Logos are downloaded on demand from github.com/picons/picons for light and dark themes "
            "and remain the property of their respective broadcasters. "
            "Live TV and time-shift history are not interrupted."
        )))
        layout.addStretch()

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self._download_progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self._download_done.connect(self._on_done, Qt.ConnectionType.QueuedConnection)
        self.refresh_state()

    def busy(self):
        return self._worker is not None

    def primary_action_text(self):
        return self.tr("Update logos") if self.store.available() else self.tr("Download logos")

    def refresh_state(self):
        installed = self.store.status()
        downloading = self.busy()
        if installed is not None:
            summary = self.tr("Downloaded · {tag} · {count} logos · {size}").format(
                tag=installed.tag or self.tr("installed"),
                count=installed.logo_count,
                size=format_size(installed.total_bytes),
            )
        else:
            summary = self.tr("Not downloaded. Download station logos for the sidebar and TV Guide.")
        if self.status_row.subtitle is not None:
            self.status_row.subtitle.setText(summary)
        action_text = self.primary_action_text()
        self.download_button.setText(action_text)
        self.download_button.setAccessibleName(action_text)
        self.download_button.setEnabled(not downloading)
        self.remove_button.setEnabled(not downloading and installed is not None)
        self.progress_widget.setVisible(downloading)
        self.cancel_button.setEnabled(downloading and not self._cancelled.is_set())

    def start_download(self):
        if self.busy():
            return
        self._cancelled.clear()
        self.status.setText("")
        self.progress_bar.setRange(0, 0)
        self.progress_label.setText(self.tr("Checking latest station logo release…"))

        def run():
            try:
                result = self._downloader(
                    self.store.directory,
                    cancelled=self._cancelled,
                    progress=self._download_progress.emit,
                )
                self._download_done.emit(result, "", False)
            except DownloadCancelled:
                self._download_done.emit(None, "", True)
            except Exception as error:
                message = (
                    str(error)
                    if isinstance(error, ValueError)
                    else self.tr("Could not download station logos. Check your internet connection and try again.")
                )
                self._download_done.emit(None, message, False)

        self._worker = threading.Thread(target=run, name="logos-download", daemon=True)
        self.refresh_state()
        self.busy_changed.emit(True)
        self._worker.start()

    def cancel_download(self):
        if not self.busy():
            return
        self._cancelled.set()
        self.progress_label.setText(self.tr("Cancelling download…"))
        self.cancel_button.setEnabled(False)

    def _on_progress(self, info):
        if not isinstance(info, dict) or self._cancelled.is_set():
            return
        phase = info.get("phase")
        step = int(info.get("step", 0))
        total_steps = max(1, int(info.get("total_steps", 1)))
        bytes_done = int(info.get("bytes_done", 0))
        bytes_total = int(info.get("bytes_total", 0))
        if phase == "metadata":
            self.progress_bar.setRange(0, 0)
            self.progress_label.setText(self.tr("Checking latest station logo release…"))
        elif phase == "download":
            if bytes_total > 0:
                pct = max(0, min(100, round((bytes_done / bytes_total) * 100)))
                self.progress_bar.setRange(0, total_steps * 100)
                self.progress_bar.setValue((step - 1) * 100 + pct)
                self.progress_label.setText(
                    self.tr("Downloading pack {step} of {total} ({done} / {size})…").format(
                        step=step,
                        total=total_steps,
                        done=format_size(bytes_done),
                        size=format_size(bytes_total),
                    )
                )
            else:
                self.progress_bar.setRange(0, 0)
                self.progress_label.setText(
                    self.tr("Downloading pack {step} of {total}…").format(step=step, total=total_steps)
                )
        elif phase == "extract":
            self.progress_bar.setRange(0, 0)
            self.progress_label.setText(
                self.tr("Unpacking logo pack {step} of {total}…").format(step=step, total=total_steps)
            )

    def _on_done(self, result, error, cancelled):
        if self._worker is not None:
            self._worker.join()
            self._worker = None
        if cancelled:
            self.status.setText(self.tr("Logo download cancelled."))
        elif error:
            self.status.setText(error)
        elif result is not None:
            self.store.reload()
            self.status.setText(
                self.tr("Downloaded {count} station logos ({tag}).").format(
                    count=result.logo_count, tag=result.tag
                )
            )
            self.logos_changed.emit()
        self.refresh_state()
        self.busy_changed.emit(False)

    def remove_logos(self):
        if self.busy():
            return
        try:
            removed = self._remover(self.store.directory)
        except (OSError, ValueError) as error:
            self.status.setText(
                str(error) if isinstance(error, ValueError)
                else self.tr("Could not remove station logos. Check folder permissions and try again.")
            )
            return
        self.store.reload()
        if removed:
            self.status.setText(self.tr("Station logos removed."))
            self.logos_changed.emit()
        else:
            self.status.setText(self.tr("No downloaded station logos found."))
        self.refresh_state()
