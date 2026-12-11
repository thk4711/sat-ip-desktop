"""Decouple SSDP from HTTP/HTSP binding in the pinned desktop-only backend."""
from pathlib import Path
import sys


def apply(root):
    path = root / "src/main.c"
    text = path.read_text()
    original = "  tvhftrace(LS_MAIN, upnp_server_init, opt_bindaddr);"
    if text.count(original) != 1:
        raise ValueError("Unexpected Tvheadend UPnP initialization; review discovery patch")
    replacement = ("  /* Desktop: keep HTTP/HTSP on loopback, but allow LAN SSDP replies. */\n"
                   "  tvhftrace(LS_MAIN, upnp_server_init, NULL);")
    path.write_text(text.replace(original, replacement))


if __name__ == "__main__":
    apply(Path(sys.argv[1]))
