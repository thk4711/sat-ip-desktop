"""Explicit local MPEG-TS fixture server; never accesses a tuner or Pi backend."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

from .config import Connection


class DemoServer:
    def __init__(self, path):
        path = Path(path).resolve(strict=True)
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError("Select a nonempty MPEG-TS demo file")
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != f"/stream/channel/{'d' * 32}?profile=pass":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Content-Length", str(path.stat().st_size))
                self.end_headers()
                try:
                    with path.open("rb") as source:
                        while chunk := source.read(65536):
                            self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, name="demo-http")
        self.thread.start()
        self.connection = Connection(address=f"http://127.0.0.1:{self.server.server_port}",
                                     channel_uuid="d" * 32, channel_name="Local test pattern")

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
