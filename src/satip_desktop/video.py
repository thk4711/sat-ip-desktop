"""libmpv render API surface; all OpenGL calls use Qt's owning thread/context."""
from PySide6.QtCore import QByteArray, Qt, Signal
from PySide6.QtGui import QOpenGLContext
from PySide6.QtOpenGLWidgets import QOpenGLWidget


def framebuffer_size(width, height, ratio):
    return max(1, round(width * ratio)), max(1, round(height * ratio))


class Video(QOpenGLWidget):
    render_requested = Signal()

    def __init__(self, player, parent=None):
        super().__init__(parent)
        self.player = player
        self.renderer = None
        self.stopped = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 200)
        self.render_requested.connect(self.update, Qt.ConnectionType.QueuedConnection)
        self.frameSwapped.connect(self.report_swap)

    def report_swap(self):
        if self.renderer is not None and not self.stopped:
            self.renderer.report_swap()

    def initializeGL(self):
        if self.stopped:
            return
        try:
            if self.player.core is None:
                self.player.initialize()
            mpv = self.player.binding
            self.get_proc = mpv.MpvGlGetProcAddressFn(
                lambda _context, name: QOpenGLContext.currentContext().getProcAddress(QByteArray(name)))
            self.renderer = mpv.MpvRenderContext(
                self.player.core, "opengl", opengl_init_params={"get_proc_address": self.get_proc})
            self.renderer.update_cb = self.render_requested.emit
            self.context().aboutToBeDestroyed.connect(self.free_renderer, Qt.ConnectionType.DirectConnection)
            self.player.ready.emit()
        except Exception:
            self.free_renderer()
            self.player.error.emit("Cannot display video. Check your graphics driver and restart the application.")

    def paintGL(self):
        if self.renderer is None or self.stopped:
            return
        try:
            width, height = framebuffer_size(self.width(), self.height(), self.devicePixelRatioF())
            self.renderer.update()
            self.renderer.render(opengl_fbo={"fbo": self.defaultFramebufferObject(),
                                             "w": width, "h": height, "internal_format": 0},
                                 flip_y=True)
        except Exception:
            self.stopped = True
            self.player.stop()
            self.player.set_state("broken")
            self.player.error.emit("Video rendering failed; restart the desktop application")

    def free_renderer(self):
        if self.renderer is not None:
            self.makeCurrent()
            self.renderer.update_cb = None
            self.renderer.free()
            self.renderer = None
            self.doneCurrent()

    def shutdown(self):
        self.stopped = True
        self.free_renderer()
