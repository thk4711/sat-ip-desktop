#!/usr/bin/env python3
"""Tuner-free setup/Preferences layout captures with a disposable backend profile.

Run using source or extracted AppImage Python. All connection/scan results are
synthetic; no receiver discovery, scan, subscription or desktop-setting change.
"""
import argparse
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from satip_desktop.appearance import (LIGHT, DARK, apply_appearance, apply_desktop_font,
                                      palette_for, stylesheet)
from satip_desktop.config import Preferences
from satip_desktop.preferences_pages import PreferenceRow
from satip_desktop.receiver_gui import ReceiverDialog, LocalSettingsDialog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    apply_appearance(app)
    apply_desktop_font(app)
    entries = [{"service_uuid": str(i), "name": name, "languages": languages}
               for i, (name, languages) in enumerate([
                   ("Das Erste HD", ["deu"]), ("ZDF HD", ["deu"]),
                   ("ARTE HD", ["deu", "fra"]), ("English test channel", ["eng"]),
                   ("A very long channel name to check truncation", ["deu"])])]

    def capture(dialog, name, dark):
        accent = app.desktop_accent.color()
        app.setStyleSheet("")
        app.setPalette(palette_for(app.palette(), dark, accent))
        app.setStyleSheet(stylesheet(DARK if dark else LIGHT, accent))
        QTest.qWait(150)
        for row in dialog.findChildren(PreferenceRow):
            if row.isVisible():
                assert row.parentWidget().rect().contains(row.geometry()), "Clipped preferences row"
        assert dialog.rect().contains(dialog.primary_button.geometry())
        assert dialog.grab().save(str(args.output / (name + ".png")))
        print(name, dialog.size().toTuple(), "DPR", dialog.devicePixelRatioF(), flush=True)

    with tempfile.TemporaryDirectory(prefix="satip-preferences-check-") as directory:
        backend = SimpleNamespace(directory=Path(directory), running=True, source="")
        for dark in (False, True):
            scheme = "dark" if dark else "light"
            # The fixture backend deliberately has no network API.
            wizard = ReceiverDialog(backend, directory, first_run=True,
                                    preferences=Preferences(), save_languages=lambda *_: True)
            try:
                wizard.show()
                capture(wizard, "setup-tuner-" + scheme, dark)
                assert not wizard.primary_button.isEnabled()
                wizard.worker = SimpleNamespace(join=lambda: None)
                wizard.completed("connect", {"tuners": [("fixture", "Synthetic SAT-IP tuner")],
                                              "servers": [], "url": ""}, "")
                wizard.primary_button.click()
                assert wizard.current_page() == "search"
                capture(wizard, "setup-search-" + scheme, dark)
                wizard.update_progress({"phase": "search", "completed": 40, "total": 102,
                                        "channels": entries, "message": "Searching…"})
                capture(wizard, "setup-progress-" + scheme, dark)
                wizard.worker = SimpleNamespace(join=lambda: None)
                wizard.completed("scan", entries, "")
                wizard.primary_button.click()
                assert wizard.current_page() == "languages"
                capture(wizard, "setup-languages-" + scheme, dark)
                wizard.primary_button.click()
                assert wizard.current_page() == "channels"
                wizard.add_favourite(entries[1])
                wizard.add_favourite(entries[0])
                capture(wizard, "setup-favourites-" + scheme, dark)
            finally:
                QDialog.reject(wizard)
            (backend.directory / "scan-results.json").write_text(json.dumps({"channels": entries}))
            (backend.directory / "channels.json").write_text(json.dumps({"services": ["1", "0"]}))
            dialog = ReceiverDialog(backend, directory, source_ready=True, preferences=Preferences(),
                                    save_timeshift=lambda *_: True, save_languages=lambda *_: True)
            try:
                dialog.show()
                for key in dialog.page_info:
                    dialog.show_page(key)
                    capture(dialog, "preferences-" + key + "-" + scheme, dark)
                dialog.show_page("channels")
                dialog.resize(640, 520)
                capture(dialog, "preferences-narrow-" + scheme, dark)
            finally:
                QDialog.reject(dialog)
            demo = LocalSettingsDialog(Preferences(), lambda *_: True)
            try:
                demo.show()
                capture(demo, "demo-preferences-" + scheme, dark)
            finally:
                QDialog.reject(demo)
            # Each wizard starts without a saved source or catalogue.
            for name in ("source.json", "scan-results.json", "channels.json"):
                (backend.directory / name).unlink(missing_ok=True)
    print("PASS: synthetic setup and Preferences captures on", app.platformName(), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
