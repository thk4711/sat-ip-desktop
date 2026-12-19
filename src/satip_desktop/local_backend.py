"""Linux AppImage-owned Tvheadend. No root, no system service, no host binary."""
import base64
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import subprocess
import sys
import time
import re
from urllib.parse import urlsplit

from .config import Connection
from .backend import API
from .core.discovery import is_private_lan_ip, is_valid_lan_hostname, validate_description_path


def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name("." + path.name + "-" + secrets.token_hex(8))
    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def source_url(value):
    if value == "":
        return ""
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Invalid SAT-IP description URL")
    if ("\\" in value or "?" in value or "#" in value
            or any(ord(c) < 33 or ord(c) == 127 or c.isspace() for c in value)):
        raise ValueError("Use the tuner's private LAN HTTP(S) description URL without credentials")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid SAT-IP description URL") from None
    host = parsed.hostname
    valid_host = bool(host) and (is_private_lan_ip(host) or is_valid_lan_hostname(host))
    if (parsed.scheme not in ("http", "https") or not valid_host
            or parsed.netloc.endswith(":")
            or (port is not None and not 1 <= port <= 65535)
            or parsed.username is not None or parsed.password is not None
            or parsed.fragment or parsed.query
            or not validate_description_path(parsed.path)):
        raise ValueError("Use the tuner's private LAN HTTP(S) description URL without credentials")
    return value


class LocalBackend:
    def __init__(self, binary, directory, http_port=19981, htsp_port=19982):
        self.binary, self.directory = Path(binary), Path(directory)
        self.http_port, self.htsp_port = http_port, htsp_port
        self.process = None
        self.lock = None
        self.source = None
        self.discovery_enabled = False
        self.credentials = None

    def acquire(self):
        import fcntl  # Linux-specific lifetime ownership is kept out of portable code.
        if self.lock is not None:
            return
        self.directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(path.is_symlink() for path in (self.directory, *self.directory.parents)):
            raise ValueError("Cannot open your TV settings from a linked folder. Use a regular settings folder.")
        info = self.directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Cannot open your TV settings. Check the folder ownership and permissions.")
        self.lock = os.open(self.directory / "owner.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.lock)
            self.lock = None
            raise ValueError("SAT-IP Desktop is already running. Close the other window and try again.") from None

    def prepare(self):
        self.acquire()
        path = self.directory / "credentials.json"
        database = self.directory / "tvheadend"
        marker = self.directory / "seed-complete.json"
        if not path.exists():
            if database.exists() and any(database.iterdir()):
                raise ValueError("Your saved TV settings could not be opened. Please restore a working copy of your settings.")
            identities = {role: {"username": "satip-desktop-" + role, "password": secrets.token_urlsafe(32)}
                          for role in ("admin", "playback")}
            identities["ids"] = {name: secrets.token_hex(16) for name in
                                   ("admin_acl", "playback_acl", "admin_password", "playback_password", "pass")}
            private_json(path, identities)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Cannot open your TV settings. Check the settings file ownership and permissions.")
        self.credentials = json.loads(path.read_text())
        identities = self.credentials
        names = {"admin_acl", "playback_acl", "admin_password", "playback_password", "pass"}
        try:
            valid = (set(identities) == {"admin", "playback", "ids"}
                     and set(identities["ids"]) == names
                     and all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value)
                             for value in identities["ids"].values())
                     and len(set(identities["ids"].values())) == len(names))
            for role in ("admin", "playback"):
                account = identities[role]
                valid &= (set(account) == {"username", "password"}
                          and account["username"] == "satip-desktop-" + role
                          and isinstance(account["password"], str) and 1 <= len(account["password"]) <= 1024
                          and all(ord(char) >= 32 for char in account["password"]))
        except (KeyError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise ValueError("Your TV sign-in settings could not be read. Please restore a working copy of your settings.")
        if marker.exists():
            return
        version = subprocess.check_output([str(self.binary), "--version"], text=True, timeout=5).strip().rsplit("version ", 1)[-1]
        ids = self.credentials["ids"]
        records = {"config": {"version": 24, "full_version": version, "digest": 0,
                               "wizard": "", "server_name": "SAT-IP Desktop"},
                   "profile/" + ids["pass"]: {"class": "profile-mpegts", "name": "pass", "enabled": True}}
        for role in ("admin", "playback"):
            account = self.credentials[role]
            records["passwd/" + ids[role + "_password"]] = {
                "enabled": True, "username": account["username"],
                "password2": base64.b64encode(("TVHeadend-Hide-" + account["password"]).encode()).decode()}
            records["accesscontrol/" + ids[role + "_acl"]] = {
                "enabled": True, "username": account["username"], "prefix": "127.0.0.1/32",
                "admin": role == "admin", "webui": role == "admin",
                "streaming": ["basic"] if role == "playback" else [], "dvr": [],
                "profile": [ids["pass"]], "conn_limit": 1 if role == "playback" else 0,
                "channel_min": 0, "channel_max": 0}
        if database.exists():
            for item in database.rglob("*"):
                if item.is_symlink() or (item.is_file() and item.relative_to(database).as_posix() not in records):
                    raise ValueError("TV setup is incomplete. Please restore a working copy of your settings.")
        for name, value in records.items():
            private_json(database / name, value)
        private_json(marker, {"version": 1})

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    def api(self):
        account = self.credentials["admin"]
        return API(Connection(address=f"http://127.0.0.1:{self.http_port}", username=account["username"]), account["password"])

    def playback(self, uuid, name):
        account = self.credentials["playback"]
        return Connection(address=f"http://127.0.0.1:{self.http_port}", channel_uuid=uuid,
                          channel_name=name, username=account["username"]), account["password"]

    def start(self, url="", discover=False):
        url = source_url(url)
        discovery_enabled = bool(url) or discover
        self.prepare()
        if self.running:
            if self.source == url and self.discovery_enabled == discovery_enabled:
                return self.api()
            self.stop()
        # Do not interfere with an existing system/user backend, even at our ports.
        for port in (self.http_port, self.htsp_port):
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind(("127.0.0.1", port))
                except OSError:
                    raise ValueError("The TV connection is occupied by another application. Close it and try again.") from None
        command = [str(self.binary), "--config", str(self.directory / "tvheadend"),
                   "--bindaddr", "127.0.0.1", "--http_port", str(self.http_port),
                   "--htsp_port", str(self.htsp_port), "--nosyslog", "--nostderr"]
        if url:
            command += ["--satip_xml", url]
        elif not discover:
            command += ["--nosatipcli"]
        self.process = subprocess.Popen([sys.executable, "-s", "-m", "satip_desktop.backend_guardian", *command],
                                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.source = url
        self.discovery_enabled = discovery_enabled
        deadline = time.monotonic() + 15
        api = self.api()
        while time.monotonic() < deadline and self.running:
            try:
                access = api.grid("access/entry/grid")
                expected = {self.credentials[role]["username"] for role in ("admin", "playback")}
                ids = self.credentials["ids"]
                if ({item.get("username") for item in access} != expected
                        or {item.get("uuid") for item in access} != {ids["admin_acl"], ids["playback_acl"]}):
                    raise ValueError("Your TV access settings could not be verified.")
                return api
            except ValueError:
                time.sleep(.2)
        self.stop()
        raise ValueError("Could not start TV. Close other TV applications and try again.")

    def stop(self):
        if self.process is not None:
            self.process.stdin.close()  # EOF makes the guardian stop only its child.
            try:
                self.process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=12)
            self.process = None

    def close(self):
        try:
            self.stop()
        finally:
            if self.lock is not None:
                os.close(self.lock)
                self.lock = None
