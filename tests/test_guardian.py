import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest


class GuardianTests(unittest.TestCase):
    def test_parent_pipe_eof_stops_only_owned_child(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "pid"
            child = ("import os,time,pathlib,sys; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)")
            unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            guardian = subprocess.Popen([sys.executable, "-m", "satip_desktop.backend_guardian",
                                         sys.executable, "-c", child, str(marker)], stdin=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 3
                while not marker.exists() and time.monotonic() < deadline:
                    threading.Event().wait(.02)
                self.assertTrue(marker.exists())
                pid = int(marker.read_text())
                guardian.stdin.close()
                guardian.wait(timeout=4)
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
                self.assertIsNone(unrelated.poll())
            finally:
                if not guardian.stdin.closed:
                    guardian.stdin.close()
                if guardian.poll() is None:
                    guardian.terminate()
                    guardian.wait(timeout=12)
                unrelated.terminate()
                unrelated.wait()
