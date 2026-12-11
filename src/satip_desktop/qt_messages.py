"""Keep a known duplicate portal-registration warning out of normal startup."""
import os
import sys

from PySide6.QtCore import QtMsgType, qFormatLogMessage, qInstallMessageHandler


DUPLICATE_PORTAL_WARNING = (
    'Failed to register with host portal QDBusError('
    '"org.freedesktop.portal.Error.Failed", '
    '"Could not register app ID: Connection already associated with an application ID")'
)


def install_qt_message_filter():
    # This is log filtering only: keep portal integration and genuine errors intact.
    if os.environ.get("SATIP_DESKTOP_VERBOSE_QT") == "1":
        return
    previous = None

    def handler(kind, context, message):
        if (kind == QtMsgType.QtWarningMsg
                and context.category == "qt.qpa.services"
                and message == DUPLICATE_PORTAL_WARNING):
            return
        if previous is not None:
            previous(kind, context, message)
        else:
            formatted = qFormatLogMessage(kind, context, message)
            if formatted:
                print(formatted, file=sys.stderr, flush=True)

    previous = qInstallMessageHandler(handler)
    return previous
