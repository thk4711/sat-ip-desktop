import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

from satip_desktop.local_backend import LocalBackend, private_json, source_url


class LocalBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name) / "backend"
        self.backend = LocalBackend(Path(self.temp.name) / "bundled-tvheadend", self.directory)
        self.version = patch("satip_desktop.local_backend.subprocess.check_output", return_value="tvheadend: version 4.3-test\n")
        self.version.start()

    def tearDown(self):
        self.backend.close()
        self.version.stop()
        self.temp.cleanup()

    def test_seed_is_private_separates_roles_and_has_no_anonymous_admin(self):
        self.backend.prepare()
        credentials = self.backend.credentials
        self.assertNotEqual(credentials["admin"]["password"], credentials["playback"]["password"])
        self.assertEqual((self.directory / "credentials.json").stat().st_mode & 0o777, 0o600)
        records = [json.loads(path.read_text()) for path in (self.directory / "tvheadend/accesscontrol").iterdir()]
        self.assertEqual(len(records), 2)
        self.assertTrue(all(record["prefix"] == "127.0.0.1/32" and record["username"] for record in records))
        playback = next(record for record in records if record["username"].endswith("playback"))
        self.assertFalse(playback["admin"])
        self.assertFalse(playback["webui"])
        self.assertEqual(playback["streaming"], ["basic"])
        self.assertEqual(playback["dvr"], [])
        self.assertEqual(playback["conn_limit"], 1)
        self.backend.prepare()
        self.assertEqual(self.backend.credentials, credentials)

    def test_unknown_database_is_never_replaced(self):
        database = self.directory / "tvheadend"
        database.mkdir(parents=True)
        original = database / "config"
        original.write_text("existing user data")
        with self.assertRaises(ValueError):
            self.backend.prepare()
        self.assertEqual(original.read_text(), "existing user data")

    def test_discovery_mode_change_restarts_backend_without_exposing_services(self):
        self.backend.prepare()
        saved = {"url": "http://tuner/desc.xml", "frontend": "saved-tuner", "position": 3}
        private_json(self.directory / "source.json", saved)
        api = Mock()
        ids = self.backend.credentials["ids"]
        api.grid.return_value = [
            {"username": self.backend.credentials[role]["username"], "uuid": ids[role + "_acl"]}
            for role in ("admin", "playback")]
        process = Mock()
        process.poll.return_value = None
        with patch.object(self.backend, "api", return_value=api), \
                patch("satip_desktop.local_backend.subprocess.Popen", return_value=process) as spawn, \
                patch("satip_desktop.local_backend.socket.socket"):
            self.backend.start(discover=False)
            self.assertIn("--nosatipcli", spawn.call_args.args[0])
            self.backend.start(discover=True)
            self.assertEqual(spawn.call_count, 2)
            command = spawn.call_args.args[0]
            self.assertNotIn("--nosatipcli", command)
            self.assertEqual(command[command.index("--bindaddr") + 1], "127.0.0.1")
            self.backend.start(discover=True)
            self.assertEqual(spawn.call_count, 2)
        self.assertEqual(json.loads((self.directory / "source.json").read_text()), saved)

    def test_second_instance_cannot_own_same_profile(self):
        self.backend.acquire()
        other = LocalBackend(self.backend.binary, self.directory)
        try:
            with self.assertRaises(ValueError):
                other.acquire()
            self.backend.close()
            other.acquire()
        finally:
            other.close()

    def test_port_conflict_never_starts_or_stops_external_process(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            self.backend.http_port = server.getsockname()[1]
            with patch("satip_desktop.local_backend.subprocess.Popen") as spawn:
                with self.assertRaisesRegex(ValueError, "occupied"):
                    self.backend.start()
                spawn.assert_not_called()
            self.assertGreaterEqual(server.fileno(), 0)

    def test_private_write_and_url_validation_do_not_include_credentials_in_args(self):
        path = Path(self.temp.name) / "state.json"
        private_json(path, {"value": 1})
        self.assertEqual(json.loads(path.read_text()), {"value": 1})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for value in (
            123,
            None,
            "file:///etc/passwd",
            "http://user:pass@tuner/desc.xml",
            "http://@192.168.1.2:49000/satipdesc.xml",
            "http://:@192.168.1.2:49000/satipdesc.xml",
            "http://host:0/desc.xml",
            "http://host:99999/a",
            "http://192.168.1.2:/desc.xml",
            "http://host/desc.xml\n",
            "http://host/desc.xml#fragment",
            "http://host/desc.xml?token=1",
            "http://host/desc.xml?",
            "http://192.168.1.2",
            "http://192.168.1.2/",
            "http://192.168.1.2/../secret.xml",
            "http://127.0.0.1:49000/satipdesc.xml",
            "http://[::1]:49000/satipdesc.xml",
            "http://[::ffff:127.0.0.1]:49000/satipdesc.xml",
            "http://[::ffff:8.8.8.8]:49000/satipdesc.xml",
            "http://localhost:49000/satipdesc.xml",
            "http://sub.localhost:49000/satipdesc.xml",
            "http://169.254.169.254/latest/meta-data",
            "http://8.8.8.8:49000/satipdesc.xml",
            "http://0.0.0.0:49000/satipdesc.xml",
            "http://224.0.0.1:49000/satipdesc.xml",
            "http://255.255.255.255:49000/satipdesc.xml",
            "http://127.1:49000/satipdesc.xml",
            "http://2130706433:49000/satipdesc.xml",
            "http://0x7f000001:49000/satipdesc.xml",
            "http://0177.0.0.1:49000/satipdesc.xml",
        ):
            with self.subTest(url=value):
                with self.assertRaises(ValueError):
                    source_url(value)
        for valid in (
            "",
            "http://192.0.2.1:8080/desc.xml",
            "http://192.168.178.1:49000/satipdesc.xml",
            "http://fritz.box:49000/satipdesc.xml",
            "http://10.0.0.5:8875/desc.xml",
            "http://[fd00::1]:8080/desc.xml",
            "https://192.168.178.1:49443/satipdesc.xml",
        ):
            with self.subTest(url=valid):
                self.assertEqual(source_url(valid), valid)

    def test_nonprivate_or_linked_credentials_are_refused(self):
        self.backend.prepare()
        path = self.directory / "credentials.json"
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.backend.prepare()
        path.unlink()
        target = Path(self.temp.name) / "outside.json"
        target.write_text("{}")
        path.symlink_to(target)
        with self.assertRaises(ValueError):
            self.backend.prepare()
