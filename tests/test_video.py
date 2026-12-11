import unittest
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from satip_desktop.player import Player
from satip_desktop.video import Video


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
