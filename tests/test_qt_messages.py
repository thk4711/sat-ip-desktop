import io
import os
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QLoggingCategory, QtMsgType, qCWarning, qInstallMessageHandler, qWarning

from satip_desktop.qt_messages import DUPLICATE_PORTAL_WARNING, install_qt_message_filter


class QtMessageTests(unittest.TestCase):
    def test_only_exact_duplicate_warning_is_filtered_in_real_qt_logging(self):
        messages = []
        original = qInstallMessageHandler(lambda kind, context, message: messages.append(message))
        try:
            with patch.dict(os.environ, {"SATIP_DESKTOP_VERBOSE_QT": "0"}):
                install_qt_message_filter()
            category = QLoggingCategory("qt.qpa.services")
            other = QLoggingCategory("satip.test.other")
            qCWarning(category, DUPLICATE_PORTAL_WARNING)
            qCWarning(other, DUPLICATE_PORTAL_WARNING)
            qCWarning(category, "Failed to register with host portal: Access denied")
            qCWarning(category, DUPLICATE_PORTAL_WARNING + " additional details")
            qWarning("Unrelated rendering warning")
            self.assertEqual(messages, [DUPLICATE_PORTAL_WARNING,
                                       "Failed to register with host portal: Access denied",
                                       DUPLICATE_PORTAL_WARNING + " additional details",
                                       "Unrelated rendering warning"])
        finally:
            qInstallMessageHandler(original)

    def test_other_severities_including_fatal_are_forwarded(self):
        messages = []
        def previous(kind, context, message):
            messages.append((kind, context, message))
        with (patch.dict(os.environ, {"SATIP_DESKTOP_VERBOSE_QT": "0"}),
              patch("satip_desktop.qt_messages.qInstallMessageHandler", return_value=previous) as install):
            install_qt_message_filter()
        handler = install.call_args.args[0]
        context = SimpleNamespace(category="qt.qpa.services")
        kinds = (QtMsgType.QtDebugMsg, QtMsgType.QtInfoMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg)
        for kind in kinds:
            handler(kind, context, DUPLICATE_PORTAL_WARNING)
        self.assertEqual(messages, [(kind, context, DUPLICATE_PORTAL_WARNING) for kind in kinds])

    def test_native_log_format_is_used_when_no_previous_handler_exists(self):
        original = qInstallMessageHandler(None)
        output = io.StringIO()
        try:
            with patch.dict(os.environ, {"SATIP_DESKTOP_VERBOSE_QT": "0"}), patch("sys.stderr", output):
                install_qt_message_filter()
                category = QLoggingCategory("qt.qpa.services")
                qCWarning(category, DUPLICATE_PORTAL_WARNING)
                self.assertEqual(output.getvalue(), "")
                qCWarning(category, "Real portal error")
                self.assertIn("qt.qpa.services: Real portal error", output.getvalue())
        finally:
            qInstallMessageHandler(original)

    def test_verbose_switch_does_not_install_a_filter(self):
        with (patch.dict(os.environ, {"SATIP_DESKTOP_VERBOSE_QT": "1"}),
              patch("satip_desktop.qt_messages.qInstallMessageHandler") as install):
            install_qt_message_filter()
        install.assert_not_called()

    def test_filter_is_staged_and_installed_before_qapplication(self):
        root = Path(__file__).resolve().parents[1]
        staged = runpy.run_path(str(root / "packaging/stage-source.py"))["DESKTOP"]
        self.assertIn("qt_messages", staged)
        startup = (root / "src/satip_desktop/__main__.py").read_text()
        self.assertLess(startup.index("install_qt_message_filter()"), startup.index("app = QApplication("))
