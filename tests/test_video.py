import unittest
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

import ctypes

from satip_desktop.player import Player
from satip_desktop.video import Video, hwdec_interop_for_vendor, native_display_params


APP = QApplication.instance() or QApplication([])


class Context(QObject):
    aboutToBeDestroyed = Signal()



class Renderer:
    def __init__(self):
        self.update_cb = None
        self.freed = False
        self.frames = []
        self.updates = 0

    def update(self):
        self.updates += 1

    def render(self, **kwargs):
        self.frames.append(kwargs)

    def free(self):
        self.freed = True

    def report_swap(self):
        pass


class Binding:
    def __init__(self):
        self.renderer = Renderer()

    def MpvGlGetProcAddressFn(self, callback):
        return callback

    def MpvRenderContext(self, core, api, **kwargs):
        self.arguments = core, api, kwargs
        return self.renderer


class Surface(Video):
    def __init__(self, player):
        super().__init__(player)
        self.test_context = Context()
        self.context_calls = []

    def context(self):
        return self.test_context

    def makeCurrent(self):
        self.context_calls.append("current")

    def doneCurrent(self):
        self.context_calls.append("done")

    def defaultFramebufferObject(self):
        return 45

    def devicePixelRatioF(self):
        return 2


class RenderLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.player = Player()
        self.player.core = object()
        self.player.binding = Binding()
        self.surface = Surface(self.player)
        self.renderer = self.player.binding.renderer

    def tearDown(self):
        self.surface.shutdown()
        self.surface.close()
        self.player.timeout.stop()
        self.player.stop_deadline.stop()

    def test_render_api_callback_and_framebuffer_use_qt_context(self):
        ready = []
        self.player.ready.connect(lambda: ready.append(True))
        self.surface.initializeGL()
        self.assertEqual(ready, [True])
        core, api, arguments = self.player.binding.arguments
        self.assertIs(core, self.player.core)
        self.assertEqual(api, "opengl")
        with patch("satip_desktop.video.QOpenGLContext") as context:
            context.currentContext.return_value.getProcAddress.return_value = 1234
            self.assertEqual(arguments["opengl_init_params"]["get_proc_address"](None, b"glGetString"), 1234)
        self.surface.resize(640, 360)
        self.surface.paintGL()
        self.assertEqual(self.renderer.updates, 1)
        self.assertEqual(self.renderer.frames, [{"opengl_fbo": {"fbo": 45, "w": 1280,
                                                                "h": 720, "internal_format": 0},
                                                 "flip_y": True}])

    def test_context_destruction_clears_callback_and_frees_once(self):
        self.surface.initializeGL()
        self.surface.test_context.aboutToBeDestroyed.emit()
        self.assertIsNone(self.renderer.update_cb)
        self.assertTrue(self.renderer.freed)
        self.assertIsNone(self.surface.renderer)
        self.assertEqual(self.surface.context_calls, ["current", "done"])
        self.surface.shutdown()
        self.assertEqual(self.surface.context_calls, ["current", "done"])

    def test_shutdown_prevents_late_render_and_reinitialization(self):
        self.surface.initializeGL()
        self.surface.shutdown()
        self.surface.paintGL()
        self.surface.initializeGL()
        self.assertEqual(self.renderer.frames, [])
        self.assertIsNone(self.surface.renderer)

    def test_hardware_decoding_failure_falls_back_to_software(self):
        self.player.hardware_decoding = True
        self.player.core = None
        notices, ready, errors = [], [], []
        self.player.notice.connect(notices.append)
        self.player.ready.connect(lambda: ready.append(True))
        self.player.error.connect(errors.append)

        init_calls = []

        def fake_init(*, force_software=False, hwdec_interop="auto"):
            init_calls.append((force_software, hwdec_interop))
            self.player.core = object()
            self.player.active_hardware_decoding = not force_software

        attempts = {"count": 0}
        original_ctx = self.player.binding.MpvRenderContext

        def flaky_ctx(core, api, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("VA-API init failed")
            return original_ctx(core, api, **kwargs)

        self.player.initialize = fake_init
        self.player.binding.MpvRenderContext = flaky_ctx
        with patch("satip_desktop.video.detect_hwdec_interop", return_value="vaapi"):
            self.surface.initializeGL()
        self.assertEqual(init_calls, [(False, "vaapi"), (True, "auto")])
        self.assertEqual(ready, [True])
        self.assertEqual(errors, [])
        self.assertEqual(len(notices), 1)
        self.assertIn("software decoding", notices[0])
        self.assertFalse(self.player.active_hardware_decoding)

    def test_native_display_params_extracts_wayland_and_x11_handles(self):
        class FakeNative:
            def __init__(self, value):
                self._value = value

            def display(self):
                return self._value

        class FakeApp:
            def __init__(self, platform, native):
                self._platform = platform
                self._native = native

            def platformName(self):
                return self._platform

            def nativeInterface(self):
                return self._native

        with patch("satip_desktop.video.QGuiApplication") as qgui:
            qgui.instance.return_value = FakeApp("wayland", FakeNative(0x123456))
            params = native_display_params()
            self.assertIn("wl_display", params)
            self.assertIsInstance(params["wl_display"], ctypes.c_void_p)
            self.assertEqual(params["wl_display"].value, 0x123456)

            qgui.instance.return_value = FakeApp("xcb", FakeNative(0x789ABC))
            params = native_display_params()
            self.assertIn("x11_display", params)
            self.assertEqual(params["x11_display"].value, 0x789ABC)

            qgui.instance.return_value = FakeApp("offscreen", None)
            self.assertEqual(native_display_params(), {})

    def test_renderer_passes_display_handle_only_when_hwdec_is_active(self):
        wl_ptr = ctypes.c_void_p(0xCAFE)
        with patch("satip_desktop.video.native_display_params", return_value={"wl_display": wl_ptr}):
            self.player.active_hardware_decoding = False
            self.surface.initializeGL()
            _, _, args_sw = self.player.binding.arguments
            self.assertNotIn("wl_display", args_sw)

        self.surface.free_renderer()
        with patch("satip_desktop.video.native_display_params", return_value={"wl_display": wl_ptr}):
            self.player.active_hardware_decoding = True
            self.surface.initializeGL()
            _, _, args_hw = self.player.binding.arguments
            self.assertIs(args_hw.get("wl_display"), wl_ptr)

    def test_hwdec_interop_for_vendor_avoids_cuda_probe_on_non_nvidia(self):
        self.assertEqual(hwdec_interop_for_vendor("AMD"), "vaapi")
        self.assertEqual(hwdec_interop_for_vendor("Intel"), "vaapi")
        self.assertEqual(hwdec_interop_for_vendor(b"Mesa"), "vaapi")
        self.assertEqual(hwdec_interop_for_vendor("NVIDIA Corporation"), "auto")
        self.assertEqual(hwdec_interop_for_vendor(""), "auto")
        self.assertEqual(hwdec_interop_for_vendor(None), "auto")
