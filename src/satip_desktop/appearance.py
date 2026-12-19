"""Adwaita-like widget styling that follows the desktop colour scheme and accent."""
from PySide6.QtCore import QObject, Qt, Slot, SLOT
from PySide6.QtGui import QColor, QPalette


# libadwaita accent colours, keyed by org.gnome.desktop.interface accent-color.
ACCENTS = {
    "blue": "#3584e4", "teal": "#2190a4", "green": "#3a944a", "yellow": "#c88800",
    "orange": "#ed5b00", "red": "#e62d42", "pink": "#d56199", "purple": "#9141ac",
    "slate": "#6f8396",
}
DEFAULT_ACCENT = ACCENTS["blue"]

LIGHT = {
    "window": "#fafafb", "view": "#ffffff", "headerbar": "#ffffff", "sidebar": "#ebebed",
    "card": "#ffffff", "popover": "#ffffff", "fg": "#2e2e33", "dim": "#6e6e75",
    "shade": "rgba(0, 0, 6, 0.07)", "border": "rgba(0, 0, 6, 0.15)",
    "hover": "rgba(0, 0, 6, 0.07)", "pressed": "rgba(0, 0, 6, 0.16)", "control": "rgba(0, 0, 6, 0.08)",
    "destructive": "#e01b24", "disabled": "#9a9aa0",
}
DARK = {
    "window": "#222226", "view": "#1d1d20", "headerbar": "#2e2e32", "sidebar": "#2e2e32",
    "card": "#36363a", "popover": "#36363a", "fg": "#ffffff", "dim": "#b0b0b6",
    "shade": "rgba(0, 0, 6, 0.36)", "border": "rgba(255, 255, 255, 0.15)",
    "hover": "rgba(255, 255, 255, 0.07)", "pressed": "rgba(255, 255, 255, 0.16)",
    "control": "rgba(255, 255, 255, 0.1)", "destructive": "#c01c28", "disabled": "#808086",
}
# The fullscreen overlay is always dark, like GNOME's video player controls.
OSD = {"bg": "rgba(0, 0, 0, 0.7)", "fg": "#ffffff", "hover": "rgba(255, 255, 255, 0.12)",
       "pressed": "rgba(255, 255, 255, 0.24)"}


def accent_color(name):
    return ACCENTS.get(str(name).strip().lower(), DEFAULT_ACCENT)


def stylesheet(colors, accent):
    c = colors
    return f"""
        QToolTip {{ background: rgba(0, 0, 0, 0.85); color: #ffffff; border: none;
                    border-radius: 6px; padding: 6px 10px; }}
        QToolButton {{ padding: 6px; border: none; border-radius: 6px; background: transparent;
                      color: {c['fg']}; }}
        QToolButton:hover {{ background: {c['hover']}; }}
        QToolButton:pressed, QToolButton:checked {{ background: {c['pressed']}; }}
        QToolButton:focus {{ outline: none; border: 2px solid {accent}; padding: 4px; }}
        QPushButton {{ min-height: 22px; padding: 6px 16px; border: none; border-radius: 6px;
                      background: {c['control']}; color: {c['fg']}; font-weight: 600; }}
        QPushButton:hover {{ background: {c['pressed']}; }}
        QPushButton:pressed {{ background: {c['border']}; }}
        QPushButton:focus {{ border: 2px solid {accent}; padding: 4px 14px; }}
        QPushButton:disabled {{ color: {c['disabled']}; background: {c['hover']}; }}
        QPushButton#primary:enabled, QPushButton[suggested="true"]:enabled {{
            background: {accent}; color: #ffffff; }}
        QPushButton#primary:enabled:hover, QPushButton[suggested="true"]:enabled:hover {{
            background: {QColor(accent).lighter(110).name()}; }}
        QPushButton[destructive="true"]:enabled {{ background: {c['destructive']}; color: #ffffff; }}
        QPushButton[pill="true"] {{ border-radius: 15px; padding: 4px 14px; }}
        QPushButton[live="true"]:enabled {{ background: {c['destructive']}; color: #ffffff; }}
        QLineEdit, QComboBox, QSpinBox {{ min-height: 22px; padding: 5px 9px; border: 2px solid transparent;
                                       border-radius: 6px; background: {c['control']}; color: {c['fg']}; }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {accent}; }}
        QComboBox::drop-down {{ border: none; width: 20px; }}
        QComboBox QAbstractItemView {{ background: {c['popover']}; border: 1px solid {c['border']};
                                      border-radius: 6px; padding: 4px; outline: none;
                                      selection-background-color: {c['pressed']}; selection-color: {c['fg']}; }}
        QListWidget {{ background: {c['card']}; border: 1px solid {c['shade']}; border-radius: 12px;
                      padding: 4px; outline: none; }}
        QListWidget::item {{ padding: 8px; border-radius: 6px; }}
        QListWidget::item:hover {{ background: {c['hover']}; }}
        QListWidget::item:selected {{ background: {c['pressed']}; color: {c['fg']}; }}
        QListWidget#channelRows::item {{ padding: 0; }}
        QListWidget#channelRows {{ background: transparent; border: none; padding: 0; }}
        QListWidget#sidebar {{ background: transparent; border: none; padding: 6px; }}
        QTabWidget::pane {{ border: none; background: {c['window']}; }}
        QTabBar::tab {{ padding: 7px 14px; margin: 6px 3px; border: none; border-radius: 6px;
                      background: transparent; color: {c['fg']}; font-weight: 600; }}
        QTabBar::tab:hover {{ background: {c['hover']}; }}
        QTabBar::tab:selected {{ background: {c['pressed']}; }}
        QLabel#heading {{ font-size: 15pt; font-weight: 800; }}
        QLabel#title {{ font-weight: 700; }}
        QLabel#subtitle, QLabel[dim="true"] {{ color: {c['dim']}; }}
        QProgressBar {{ min-height: 8px; max-height: 8px; border: none; border-radius: 4px;
                       background: {c['control']}; color: transparent; }}
        QProgressBar::chunk {{ background: {accent}; border-radius: 4px; }}
        QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {c['border']}; }}
        QSlider::sub-page:horizontal {{ height: 4px; border-radius: 2px; background: {accent}; }}
        QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px;
                                     background: #ffffff; border: 1px solid {c['border']}; }}
        QSlider::sub-page:horizontal:disabled {{ background: {c['disabled']}; }}
        QScrollBar:vertical {{ width: 8px; background: transparent; margin: 2px; }}
        QScrollBar::handle:vertical {{ min-height: 32px; border-radius: 3px; background: {c['border']}; }}
        QScrollBar::handle:vertical:hover {{ background: {c['dim']}; }}
        QScrollBar:horizontal {{ height: 8px; background: transparent; margin: 2px; }}
        QScrollBar::handle:horizontal {{ min-width: 32px; border-radius: 3px; background: {c['border']}; }}
        QScrollBar::handle:horizontal:hover {{ background: {c['dim']}; }}
        QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
            width: 0; height: 0; background: none; }}
        QSplitter::handle {{ background: {c['shade']}; }}
        QSplitter::handle:vertical {{ height: 1px; }}
        QSplitter::handle:horizontal {{ width: 1px; }}
        QFrame#guideDetails {{ background: {c['card']}; border-top: 1px solid {c['shade']}; }}
        QLabel[badge="true"] {{ background: {c['control']}; color: {c['fg']}; border-radius: 9px;
                               padding: 2px 8px; font-size: 9pt; font-weight: 600; }}
        QLabel[badge="live"] {{ background: {c['destructive']}; color: #ffffff; border-radius: 9px;
                               padding: 2px 8px; font-size: 9pt; font-weight: 700; }}
        QPlainTextEdit#synopsis {{ background: transparent; border: none; padding: 0; color: {c['fg']}; }}
        QMenu {{ background: {c['popover']}; border: 1px solid {c['border']}; border-radius: 12px; padding: 6px; }}
        QMenu::item {{ padding: 7px 24px 7px 12px; border-radius: 6px; color: {c['fg']}; }}
        QMenu::item:selected {{ background: {c['hover']}; }}
        QMenu::item:disabled {{ color: {c['disabled']}; }}
        QMenu::separator {{ height: 1px; margin: 6px 0; background: {c['border']}; }}
        QWidget#controlBar {{ background: {c['headerbar']}; border-top: 1px solid {c['shade']}; }}
        QWidget#sidePanel, QWidget#overlayPanel {{ background: {c['sidebar']}; border-right: 1px solid {c['shade']}; }}
        QFrame#popover {{ background: {c['popover']}; border: 1px solid {c['border']}; border-radius: 12px; }}
        QWidget#statusPage {{ background: {c['view']}; }}
        QWidget#preferenceRow {{ background: {c['card']}; border-radius: 8px; }}
        QWidget#preferenceRow[selected="true"] {{ background: {c['pressed']}; }}
        QListWidget#preferencesNavigation {{ background: transparent; border: none; padding: 0; }}
        QScrollArea {{ background: transparent; border: none; }}
        QWidget#osd {{ background: {OSD['bg']}; border-radius: 12px; }}
        QWidget#osd QLabel {{ color: {OSD['fg']}; }}
        QWidget#osd QLabel#subtitle {{ color: rgba(255, 255, 255, 0.7); }}
        QWidget#osd QToolButton {{ color: {OSD['fg']}; }}
        QWidget#osd QToolButton:hover {{ background: {OSD['hover']}; }}
        QWidget#osd QToolButton:pressed, QWidget#osd QToolButton:checked {{ background: {OSD['pressed']}; }}
        QWidget#osd QPushButton {{ background: {OSD['hover']}; color: {OSD['fg']}; }}
        QWidget#osd QPushButton[live="true"]:enabled {{ background: {c['destructive']}; }}
        QWidget#osd QSlider::groove:horizontal {{ background: rgba(255, 255, 255, 0.25); }}
    """


def palette_for(original, dark, accent):
    c = DARK if dark else LIGHT
    palette = QPalette(original)
    accent = QColor(accent)
    colors = {
        QPalette.ColorRole.Window: c["window"], QPalette.ColorRole.WindowText: c["fg"],
        QPalette.ColorRole.Base: c["view"], QPalette.ColorRole.AlternateBase: c["sidebar"],
        QPalette.ColorRole.Text: c["fg"], QPalette.ColorRole.Button: c["card"],
        QPalette.ColorRole.ButtonText: c["fg"], QPalette.ColorRole.ToolTipBase: "#1e1e1e",
        QPalette.ColorRole.ToolTipText: "#ffffff", QPalette.ColorRole.PlaceholderText: c["dim"],
        QPalette.ColorRole.Highlight: accent.name(), QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.Accent: accent.name(), QPalette.ColorRole.Link: accent.name(),
        QPalette.ColorRole.Light: "#46464c" if dark else "#ffffff",
        QPalette.ColorRole.Midlight: "#3a3a3f" if dark else "#ebebed",
        QPalette.ColorRole.Mid: "#4a4a50" if dark else "#c0c0c6",
        QPalette.ColorRole.Dark: "#141416" if dark else "#9a9aa0",
        QPalette.ColorRole.Shadow: "#000000" if dark else "#6e6e75",
    }
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(c["disabled"]))
    return palette


class DesktopAccent(QObject):
    """Read and follow the GNOME accent colour through the settings portal."""
    NAMESPACE = "org.gnome.desktop.interface"

    def __init__(self, changed, parent=None):
        super().__init__(parent)
        self.changed = changed
        self.name = None
        self.font_name = None
        try:
            from PySide6.QtDBus import QDBus, QDBusConnection, QDBusMessage
        except ImportError:
            return
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return
        message = QDBusMessage.createMethodCall(
            "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Settings", "ReadOne")
        def read(key):
            message.setArguments([self.NAMESPACE, key])
            reply = bus.call(message, QDBus.CallMode.Block, 500)
            if reply.type() == QDBusMessage.MessageType.ReplyMessage and reply.arguments():
                return self.unwrap(reply.arguments()[0])
            return None
        self.name = read("accent-color")
        self.font_name = read("font-name")
        bus.connect("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                    "org.freedesktop.portal.Settings", "SettingChanged", self, SLOT("setting_changed(QDBusMessage)"))

    @staticmethod
    def unwrap(value):
        while hasattr(value, "variant"):
            value = value.variant()
        return value if isinstance(value, str) else None

    @Slot("QDBusMessage")
    def setting_changed(self, message):
        arguments = message.arguments()
        if len(arguments) == 3 and arguments[0] == self.NAMESPACE and arguments[1] == "accent-color":
            self.name = self.unwrap(arguments[2])
            self.changed()

    def color(self):
        return accent_color(self.name) if self.name else DEFAULT_ACCENT


def parse_font(description):
    """Split a GSettings font such as 'Cantarell Bold 11' into family and point size."""
    parts = str(description or "").split()
    if len(parts) < 2:
        return None
    try:
        size = float(parts[-1])
    except ValueError:
        return None
    family = " ".join(parts[:-1])
    for style in ("Bold", "Italic", "Regular", "Medium", "Light", "Semi-Bold", "Oblique"):
        family = family.removesuffix(" " + style)
    return (family, size) if family and 4 <= size <= 72 else None


def apply_desktop_font(app):
    """Use the GNOME interface font when Qt's platform theme did not provide one."""
    from PySide6.QtGui import QFont, QFontDatabase
    parsed = parse_font(getattr(getattr(app, "desktop_accent", None), "font_name", None))
    if parsed is None or parsed[0] not in QFontDatabase.families():
        return False
    font = QFont(app.font())
    font.setFamily(parsed[0])
    font.setPointSizeF(parsed[1])
    app.setFont(font)
    return True


def apply_appearance(app):
    app.setStyle("Fusion")
    original = QPalette(app.palette())
    state = {"scheme": app.styleHints().colorScheme()}

    def refresh():
        scheme = state["scheme"]
        # Qt style sheets cache resolved palette roles on individual widgets.
        # Unpolish first so open dialogs inherit the new palette as well.
        app.setStyleSheet("")
        accent = app.desktop_accent.color()
        if scheme == Qt.ColorScheme.Unknown:
            app.setPalette(original)
            dark = original.color(QPalette.ColorRole.Window).lightness() < 128
        else:
            dark = scheme == Qt.ColorScheme.Dark
            app.setPalette(palette_for(original, dark, accent))
        app.setStyleSheet(stylesheet(DARK if dark else LIGHT, accent))

    def follow_system(scheme):
        state["scheme"] = scheme
        refresh()

    app.desktop_accent = DesktopAccent(refresh, app)
    app.styleHints().colorSchemeChanged.connect(follow_system)
    follow_system(app.styleHints().colorScheme())
