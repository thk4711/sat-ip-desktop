"""Private child-process guardian: pipe EOF releases only the backend it owns."""
import signal
import subprocess
import sys
import threading


def main():
    ended = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: ended.set())
    child = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def read_pipe():
        sys.stdin.buffer.read()
        ended.set()
    threading.Thread(target=read_pipe, daemon=True, name="parent-lifetime").start()
    try:
        while child.poll() is None and not ended.wait(.2):
            pass
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    return child.returncode


if __name__ == "__main__":
    raise SystemExit(main())
