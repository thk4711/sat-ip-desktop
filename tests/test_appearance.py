import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPalette
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout, QPushButton

from satip_desktop.appearance import DEFAULT_ACCENT, accent_color, apply_appearance, palette_for, parse_font
from satip_desktop.widgets import icon_button, set_button_icon, symbolic_icon


APP = QApplication.instance() or QApplication([])


class AppearanceTests(unittest.TestCase):
    def test_bundled_symbolic_icons_render_without_host_theme_and_follow_palette(self):
        original_palette = APP.palette()
        original_stylesheet = APP.styleSheet()
        apply_appearance(APP)
        images = {}
        symbols = ("open-menu", "view-fullscreen", "view-restore", "media-playback-start", "audio-volume-muted")
        try:
            with patch("satip_desktop.widgets.QIcon.fromTheme", side_effect=AssertionError("Host theme used")):
                buttons = {}
                for symbol in symbols:
                    button = icon_button(symbol, symbol)
                    set_button_icon(button, symbol, symbol)
                    buttons[symbol] = button
                for scheme in (Qt.ColorScheme.Light, Qt.ColorScheme.Dark):
                    APP.styleHints().colorSchemeChanged.emit(scheme)
                    APP.processEvents()
                    for symbol, button in buttons.items():
                        for mode in (QIcon.Mode.Normal, QIcon.Mode.Disabled):
                            image = button.icon().pixmap(16, 16, mode).toImage()
                            self.assertFalse(image.isNull())
                            pixels = [image.pixelColor(x, y) for x in range(16) for y in range(16)
                                      if image.pixelColor(x, y).alpha() > 200]
                            self.assertGreater(len(pixels), 10)
                            group = QPalette.ColorGroup.Disabled if mode == QIcon.Mode.Disabled else QPalette.ColorGroup.Active
                            expected = APP.palette().color(group, QPalette.ColorRole.ButtonText)
                            self.assertTrue(any(pixel.rgb() == expected.rgb() for pixel in pixels))
                            images[scheme, symbol, mode] = image
                        # The icons also render sharply at a high-DPI device scale.
                        scaled = button.icon().pixmap(button.iconSize(), 2)
                        self.assertEqual(scaled.width(), button.iconSize().width() * 2)
                        self.assertEqual(scaled.devicePixelRatio(), 2)
                for symbol in symbols:
                    self.assertNotEqual(images[Qt.ColorScheme.Light, symbol, QIcon.Mode.Normal],
                                        images[Qt.ColorScheme.Dark, symbol, QIcon.Mode.Normal])
                self.assertNotEqual(images[Qt.ColorScheme.Light, "view-fullscreen", QIcon.Mode.Normal],
                                    images[Qt.ColorScheme.Light, "view-restore", QIcon.Mode.Normal])
                white = symbolic_icon("media-playback-start", "#ffffff").pixmap(16, 16).toImage()
                self.assertEqual({white.pixelColor(x, y).name() for x in range(16) for y in range(16)
                                  if white.pixelColor(x, y).alpha() > 200}, {"#ffffff"})
        finally:
            APP.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Unknown)
            APP.setPalette(original_palette)
            APP.setStyleSheet(original_stylesheet)

    def test_gnome_accent_names_map_to_adwaita_colours_with_blue_fallback(self):
        self.assertEqual(accent_color("blue"), "#3584e4")
        self.assertEqual(accent_color("Purple"), "#9141ac")
        self.assertEqual(accent_color("unknown"), DEFAULT_ACCENT)
        dark = palette_for(QPalette(), True, accent_color("green"))
        self.assertEqual(dark.color(QPalette.ColorRole.Highlight).name(), "#3a944a")
        self.assertLess(dark.color(QPalette.ColorRole.Window).lightness(), 64)

    def test_gnome_font_names_are_parsed_into_family_and_size(self):
        self.assertEqual(parse_font("Cantarell 11"), ("Cantarell", 11.0))
        self.assertEqual(parse_font("Adwaita Sans Bold 10.5"), ("Adwaita Sans", 10.5))
        self.assertIsNone(parse_font("Cantarell"))
        self.assertIsNone(parse_font(None))
        self.assertIsNone(parse_font("Huge 400"))

    def test_open_dialog_follows_live_color_scheme_changes_without_changing_font(self):
        original_font = APP.font()
        original_palette = APP.palette()
        original_stylesheet = APP.styleSheet()
        dialog = QDialog()
        label = QLabel("TV setup")
        label.setObjectName("heading")
        button = QPushButton("Find tuners")
        layout = QVBoxLayout(dialog)
        layout.addWidget(label)
        layout.addWidget(button)
        apply_appearance(APP)
        dialog.show()
        try:
            for scheme in (Qt.ColorScheme.Dark, Qt.ColorScheme.Light, Qt.ColorScheme.Dark):
                APP.styleHints().colorSchemeChanged.emit(scheme)
                APP.processEvents()
                palette = dialog.palette()
                background = palette.color(QPalette.ColorRole.Window).lightness()
                text = palette.color(QPalette.ColorRole.WindowText).lightness()
                self.assertEqual(background < text, scheme == Qt.ColorScheme.Dark)
                self.assertGreater(abs(background - text), 150)
                self.assertEqual(label.palette().color(QPalette.ColorRole.WindowText),
                                 palette.color(QPalette.ColorRole.WindowText))
                self.assertEqual(button.palette().color(QPalette.ColorRole.ButtonText),
                                 palette.color(QPalette.ColorRole.ButtonText))
                self.assertEqual(APP.font(), original_font)
        finally:
            dialog.close()
            APP.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Unknown)
            APP.setPalette(original_palette)
            APP.setStyleSheet(original_stylesheet)
