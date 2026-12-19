"""libmpv render API surface; all OpenGL calls use Qt's owning thread/context."""
import ctypes

from PySide6.QtCore import QByteArray, Qt, Signal
from PySide6.QtGui import QGuiApplication, QOpenGLContext
from PySide6.QtOpenGLWidgets import QOpenGLWidget


def framebuffer_size(width, height, ratio):
    return max(1, round(width * ratio)), max(1, round(height * ratio))


def hwdec_interop_for_vendor(vendor):
    """Avoid probing CUDA interop on non-NVIDIA OpenGL drivers."""
    if isinstance(vendor, bytes):
        vendor = vendor.decode("utf-8", errors="ignore")
    text = str(vendor or "").strip().lower()
    if not text or "nvidia" in text:
        return "auto"
    return "vaapi"


def detect_hwdec_interop():
    """Choose a libmpv gpu-hwdec-interop matching the current OpenGL vendor."""
    context = QOpenGLContext.currentContext()
    if context is None:
        return "auto"
    try:
        vendor = context.functions().glGetString(0x1F00)  # GL_VENDOR
    except Exception:
        return "auto"
    return hwdec_interop_for_vendor(vendor)


def native_display_params():
    """Return Wayland or X11 display handle parameters for libmpv HW interop."""
    app = QGuiApplication.instance()
    if app is None:
        return {}
    platform = app.platformName()
    native = app.nativeInterface()
    if native is None or not hasattr(native, "display"):
        return {}
    try:
        display = native.display()
        if not display:
            return {}
        pointer = display if isinstance(display, ctypes.c_void_p) else ctypes.c_void_p(int(display))
        if not pointer.value:
            return {}
    except (AttributeError, TypeError, ValueError):
        return {}
    if platform.startswith("wayland"):
        return {"wl_display": pointer}
    if platform == "xcb":
        return {"x11_display": pointer}
    return {}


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

    def _create_renderer(self):
        mpv = self.player.binding
        self.get_proc = mpv.MpvGlGetProcAddressFn(
            lambda _context, name: QOpenGLContext.currentContext().getProcAddress(QByteArray(name)))
        params = {"opengl_init_params": {"get_proc_address": self.get_proc}}
        if self.player.active_hardware_decoding:
            params.update(native_display_params())
        self.renderer = mpv.MpvRenderContext(self.player.core, "opengl", **params)
        self.renderer.update_cb = self.render_requested.emit
        self.context().aboutToBeDestroyed.connect(self.free_renderer, Qt.ConnectionType.DirectConnection)

    def initializeGL(self):
        if self.stopped:
            return
        used_hw = bool(self.player.hardware_decoding)
        try:
            if self.player.core is None:
                if used_hw:
                    self.player.initialize(hwdec_interop=detect_hwdec_interop())
                else:
                    self.player.initialize()
            self._create_renderer()
            self.player.ready.emit()
        except Exception:
            self.free_renderer()
            if used_hw:
                try:
                    self.player.reset_core()
                    self.player.initialize(force_software=True)
                    self._create_renderer()
                    self.player.notice.emit(
                        "Hardware video decoding is unavailable on this graphics driver; using software decoding."
                    )
                    self.player.ready.emit()
                    return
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
