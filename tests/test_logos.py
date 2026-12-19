import hashlib
import io
import json
import os
from pathlib import Path
import struct
import tarfile
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QColor, QImage, QPalette
from PySide6.QtWidgets import QApplication

from satip_desktop.config import Preferences
from satip_desktop.epg import ProgrammeGuide
from satip_desktop.guide_dialog import GuideDialog
from satip_desktop.logos import (
    DownloadCancelled,
    LogoStore,
    build_service_ref,
    download_picons,
    format_size,
    orbital_namespace,
    parse_picons_release,
    remove_picons,
    srp_wildcard_key,
    utf8_snp_candidates,
    utf8_snp_key,
)
from satip_desktop.preferences_pages import LogosPage
from satip_desktop.receiver import Receiver, service_ref_for
from satip_desktop.receiver_gui import LocalSettingsDialog, ReceiverDialog
from satip_desktop.widgets import ChannelList


def make_png(rgba=(20, 120, 220, 255), width=4, height=2):
    """Build a valid minimal RGBA PNG byte sequence without external image libs."""
    def chunk(tag, data):
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = b"".join(b"\x00" + bytes(rgba) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def make_tar_xz(entries):
    """Build an in-memory .tar.xz archive.

    entries: list of tuples:
      ("file", name, data_bytes)
      ("hardlink", name, target_name)
      ("symlink", name, target_name)
      ("dir", name, None)
    """
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        for kind, name, payload in entries:
            info = tarfile.TarInfo(name=name)
            if kind == "file":
                info.type = tarfile.REGTYPE
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            elif kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = payload
                info.size = 0
                tf.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = payload
                info.size = 0
                tf.addfile(info)
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
    return buf.getvalue()


class _FakeResponse:
    def __init__(self, data):
        self._stream = io.BytesIO(data)
        self.headers = {"Content-Length": str(len(data))}

    def read(self, size=-1):
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _fake_opener_for(url_map):
    class _Opener:
        def open(self, request, timeout=15.0):
            url = request.full_url
            if url not in url_map:
                raise AssertionError(f"Unexpected URL requested: {url}")
            return _FakeResponse(url_map[url])

    return _Opener()


def _build_release_fixture(tag="2026-12-12--19-02-21"):
    light_png_ard = make_png((10, 20, 30, 255))
    dark_png_ard = make_png((240, 245, 250, 255))
    light_png_zdf = make_png((200, 90, 10, 255))
    dark_png_zdf = make_png((250, 180, 60, 255))

    srp_light = make_tar_xz([
        ("dir", "picons", None),
        ("file", "picons/1_0_19_283D_3FB_1_C00000_0_0_0.png", light_png_ard),
        ("hardlink", "picons/1_0_1_283E_3FB_1_C00000_0_0_0.png", "picons/1_0_19_283D_3FB_1_C00000_0_0_0.png"),
        ("file", "picons/1_0_19_2B66_3F3_1_C00000_0_0_0.png", light_png_zdf),
    ])
    srp_dark = make_tar_xz([
        ("file", "picons/1_0_19_283D_3FB_1_C00000_0_0_0.png", dark_png_ard),
        ("hardlink", "picons/1_0_1_283E_3FB_1_C00000_0_0_0.png", "picons/1_0_19_283D_3FB_1_C00000_0_0_0.png"),
        ("file", "picons/1_0_19_2B66_3F3_1_C00000_0_0_0.png", dark_png_zdf),
    ])
    snp_light = make_tar_xz([
        ("file", "picons/das erste hd.png", light_png_ard),
        ("file", "picons/arte.png", light_png_zdf),
    ])
    snp_dark = make_tar_xz([
        ("file", "picons/das erste hd.png", dark_png_ard),
        ("file", "picons/arte.png", dark_png_zdf),
    ])

    assets_data = [
        (f"srp-full.100x60-86x46.dark.on.transparent_{tag}.hardlink.tar.xz", srp_light),
        (f"srp-full.100x60-86x46.light.on.transparent_{tag}.hardlink.tar.xz", srp_dark),
        (f"utf8snp-full.100x60-86x46.dark.on.transparent_{tag}.hardlink.tar.xz", snp_light),
        (f"utf8snp-full.100x60-86x46.light.on.transparent_{tag}.hardlink.tar.xz", snp_dark),
    ]
    api_url = "https://api.github.com/repos/picons/picons/releases/latest"
    url_map = {}
    asset_entries = []
    for name, payload in assets_data:
        dl_url = f"https://github.com/picons/picons/releases/download/{tag}/{name}"
        url_map[dl_url] = payload
        asset_entries.append({
            "name": name,
            "browser_download_url": dl_url,
            "size": len(payload),
            "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
        })
    url_map[api_url] = json.dumps({"tag_name": tag, "assets": asset_entries}).encode("utf-8")
    return api_url, url_map, {
        "light_ard": light_png_ard,
        "dark_ard": dark_png_ard,
        "light_zdf": light_png_zdf,
        "dark_zdf": dark_png_zdf,
    }


def _spin_until(predicate, timeout_ms=3000):
    app = QApplication.instance()
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(15)
    deadline = QTimer()
    deadline.setSingleShot(True)

    def check():
        if predicate():
            timer.stop()
            deadline.stop()
            loop.quit()

    timer.timeout.connect(check)
    deadline.timeout.connect(loop.quit)
    timer.start()
    deadline.start(timeout_ms)
    if not predicate():
        loop.exec()
    app.processEvents()


class LogoCoreTests(unittest.TestCase):
    def test_orbital_namespace_and_service_ref(self):
        self.assertEqual(f"{orbital_namespace('19.2E'):X}", "C00000")
        self.assertEqual(f"{orbital_namespace('13.0E'):X}", "820000")
        self.assertEqual(f"{orbital_namespace('28.2E'):X}", "11A0000")
        self.assertEqual(f"{orbital_namespace('0.8W'):X}", "E080000")
        ref = build_service_ref(0x19, 0x283D, 0x3FB, 0x1, "19.2E")
        self.assertEqual(ref, "1_0_19_283D_3FB_1_C00000_0_0_0")
        self.assertEqual(srp_wildcard_key(ref), "283D_3FB_1_C00000")
        self.assertEqual(build_service_ref(0x19, 0, 0x3FB, 0x1, "19.2E"), "")
        self.assertEqual(build_service_ref(0x19, 0x283D, 0xFFFF, 0x1, "19.2E"), "")
        self.assertEqual(build_service_ref(0x19, 0x283D, 0x3FB, 0x1, "invalid"), "")

    def test_utf8_snp_normalization_and_candidates(self):
        self.assertEqual(utf8_snp_key("  Das Erste HD  "), "das erste hd")
        self.assertEqual(utf8_snp_key("Pro7: <Test> / *?."), "pro7 test")
        self.assertEqual(utf8_snp_candidates("ARTE HD"), ["arte hd", "arte"])
        self.assertEqual(utf8_snp_candidates("ZDF SD"), ["zdf sd", "zdf"])
        self.assertEqual(utf8_snp_candidates("3sat"), ["3sat"])

    def test_parse_release_validation(self):
        _api_url, url_map, _imgs = _build_release_fixture()
        meta = json.loads(url_map["https://api.github.com/repos/picons/picons/releases/latest"])
        release = parse_picons_release(meta)
        self.assertEqual(release.tag, "2026-12-12--19-02-21")
        self.assertEqual(len(release.assets), 4)
        self.assertEqual([(a.kind, a.theme) for a in release.assets], [
            ("srp", "light_ui"), ("srp", "dark_ui"),
            ("utf8snp", "light_ui"), ("utf8snp", "dark_ui"),
        ])

        with self.assertRaises(ValueError):
            parse_picons_release({"tag_name": "v1", "assets": []})

        bad_url_meta = {
            "tag_name": "v1",
            "assets": [{
                "name": "srp-full.100x60-86x46.dark.on.transparent_v1.hardlink.tar.xz",
                "browser_download_url": "http://127.0.0.1/evil.tar.xz",
                "size": 100,
            }],
        }
        with self.assertRaises(ValueError):
            parse_picons_release(bad_url_meta)

    def test_download_verify_deduplicate_lookup_and_remove(self):
        api_url, url_map, imgs = _build_release_fixture()
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "satip-desktop" / "logos"
            with patch("urllib.request.build_opener", return_value=_fake_opener_for(url_map)):
                status = download_picons(cache_dir, api_url=api_url, progress=events.append)
            self.assertEqual(status.tag, "2026-12-12--19-02-21")
            self.assertEqual(status.logo_count, 2)
            self.assertGreater(status.total_bytes, 0)
            self.assertTrue(any(e["phase"] == "complete" for e in events))

            # Verify deduplication: hardlinked SRP and UTF8-SNP share the same blob file.
            light_blobs = list((cache_dir / "blobs" / "light_ui").glob("*.png"))
            dark_blobs = list((cache_dir / "blobs" / "dark_ui").glob("*.png"))
            self.assertEqual(len(light_blobs), 2)
            self.assertEqual(len(dark_blobs), 2)

            store = LogoStore(cache_dir)
            self.assertTrue(store.available())
            self.assertEqual(store.status().tag, "2026-12-12--19-02-21")

            # Exact SRP match respects light vs dark UI theme.
            p_light = store.resolve_path("1_0_19_283D_3FB_1_C00000_0_0_0", "Unknown", dark_ui=False)
            p_dark = store.resolve_path("1_0_19_283D_3FB_1_C00000_0_0_0", "Unknown", dark_ui=True)
            self.assertEqual(p_light.read_bytes(), imgs["light_ard"])
            self.assertEqual(p_dark.read_bytes(), imgs["dark_ard"])

            # Hardlink alias resolved properly.
            p_alias = store.resolve_path("1_0_1_283E_3FB_1_C00000_0_0_0", "", dark_ui=False)
            self.assertEqual(p_alias.read_bytes(), imgs["light_ard"])

            # Wildcard service-type SRP fallback (stype 1F instead of 19).
            p_wild = store.resolve_path("1_0_1F_2B66_3F3_1_C00000_0_0_0", "", dark_ui=False)
            self.assertEqual(p_wild.read_bytes(), imgs["light_zdf"])

            # UTF8-SNP fallback (exact & HD-stripped).
            p_snp = store.resolve_path("", "Das Erste HD", dark_ui=True)
            self.assertEqual(p_snp.read_bytes(), imgs["dark_ard"])
            p_snp_strip = store.resolve_path("", "ARTE HD", dark_ui=False)
            self.assertEqual(p_snp_strip.read_bytes(), imgs["light_zdf"])

            # Remove cleans up completely.
            self.assertTrue(remove_picons(cache_dir))
            self.assertFalse(cache_dir.exists())
            self.assertFalse(remove_picons(cache_dir))
            store.reload()
            self.assertFalse(store.available())

    def test_download_rejects_bad_checksum_and_preserves_existing_install(self):
        api_url, url_map, _imgs = _build_release_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "logos"
            with patch("urllib.request.build_opener", return_value=_fake_opener_for(url_map)):
                download_picons(cache_dir, api_url=api_url)
            self.assertTrue(LogoStore(cache_dir).available())

            # Corrupt checksum on second download -> must fail and preserve original cache.
            bad_meta = json.loads(url_map[api_url])
            bad_meta["tag_name"] = "2026-12-19--00-00-00"
            bad_meta["assets"][0]["digest"] = "sha256:" + ("0" * 64)
            bad_map = {**url_map, api_url: json.dumps(bad_meta).encode("utf-8")}
            with patch("urllib.request.build_opener", return_value=_fake_opener_for(bad_map)):
                with self.assertRaisesRegex(ValueError, "checksum"):
                    download_picons(cache_dir, api_url=api_url)
            store = LogoStore(cache_dir)
            self.assertTrue(store.available())
            self.assertEqual(store.status().tag, "2026-12-12--19-02-21")

    def test_download_rejects_malicious_archives_and_symlinks(self):
        valid_png = make_png()
        cases = [
            ("symlink", [("symlink", "picons/1_0_19_1_1_1_C00000_0_0_0.png", "/etc/passwd")]),
            ("traversal", [("file", "../1_0_19_1_1_1_C00000_0_0_0.png", valid_png)]),
            ("invalid PNG", [("file", "picons/1_0_19_1_1_1_C00000_0_0_0.png", b"NOT A PNG FILE")]),
        ]
        for label, entries in cases:
            with self.subTest(case=label):
                bad_archive = make_tar_xz(entries)
                good_archive = make_tar_xz([("file", "picons/1_0_19_1_1_1_C00000_0_0_0.png", valid_png)])
                api_url = "https://api.github.com/repos/picons/picons/releases/latest"
                dl1 = "https://github.com/picons/picons/releases/download/t1/a.tar.xz"
                dl2 = "https://github.com/picons/picons/releases/download/t1/b.tar.xz"
                meta = {
                    "tag_name": "t1",
                    "assets": [
                        {
                            "name": "srp-full.100x60-86x46.dark.on.transparent_t1.hardlink.tar.xz",
                            "browser_download_url": dl1,
                            "size": len(bad_archive),
                            "digest": "sha256:" + hashlib.sha256(bad_archive).hexdigest(),
                        },
                        {
                            "name": "srp-full.100x60-86x46.light.on.transparent_t1.hardlink.tar.xz",
                            "browser_download_url": dl2,
                            "size": len(good_archive),
                            "digest": "sha256:" + hashlib.sha256(good_archive).hexdigest(),
                        },
                    ],
                }
                url_map = {api_url: json.dumps(meta).encode("utf-8"), dl1: bad_archive, dl2: good_archive}
                with tempfile.TemporaryDirectory() as tmp:
                    cache_dir = Path(tmp) / "logos"
                    with patch("urllib.request.build_opener", return_value=_fake_opener_for(url_map)):
                        with self.assertRaises(ValueError):
                            download_picons(cache_dir, api_url=api_url)
                    self.assertFalse(cache_dir.exists())

        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir()
            link = Path(tmp) / "link"
            os.symlink(real, link)
            with self.assertRaises(ValueError):
                remove_picons(link)

    def test_download_cancellation(self):
        api_url, url_map, _imgs = _build_release_fixture()
        cancelled = threading.Event()
        cancelled.set()
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "logos"
            with patch("urllib.request.build_opener", return_value=_fake_opener_for(url_map)):
                with self.assertRaises(DownloadCancelled):
                    download_picons(cache_dir, api_url=api_url, cancelled=cancelled)
            self.assertFalse(cache_dir.exists())

    def test_receiver_service_ref_resolution(self):
        self.assertEqual(
            service_ref_for({"sid": 0x283D, "dvb_servicetype": 0x19}, {"tsid": 0x3FB, "onid": 0x1}, "19.2E"),
            "1_0_19_283D_3FB_1_C00000_0_0_0",
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "scan-results.json").write_text(json.dumps({
                "channels": [{"service_uuid": "svc1", "name": "Das Erste HD",
                              "service_ref": "1_0_19_283D_3FB_1_C00000_0_0_0"}]
            }))
            (base / "channels.json").write_text(json.dumps({
                "channels": [["ch1", "Das Erste HD"], ["ch2", "ZDF HD"]],
                "services": ["svc1", "svc2"],
            }))

            class FakeAPI:
                def grid(self, endpoint):
                    return {
                        "mpegts/network/grid": [{"uuid": "net1", "orbital_pos": "19.2E"}],
                        "mpegts/mux/grid": [{"uuid": "mux2", "network_uuid": "net1", "tsid": 0x3F3, "onid": 0x1}],
                        "mpegts/service/grid": [{"uuid": "svc2", "multiplex_uuid": "mux2",
                                                 "sid": 0x2B66, "dvb_servicetype": 0x19}],
                        "channel/grid": [{"uuid": "ch2", "services": ["svc2"]}],
                    }[endpoint]

            backend = SimpleNamespace(directory=base, running=True, api=lambda: FakeAPI())
            receiver = Receiver(backend, base)
            refs = receiver.channel_service_refs(["ch1", "ch2"])
            self.assertEqual(refs, {
                "ch1": "1_0_19_283D_3FB_1_C00000_0_0_0",
                "ch2": "1_0_19_2B66_3F3_1_C00000_0_0_0",
            })

    def test_format_size(self):
        self.assertEqual(format_size(512), "512 B")
        self.assertEqual(format_size(2048), "2.0 KiB")
        self.assertEqual(format_size(3 * 1024 * 1024), "3.0 MiB")


class LogoGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_logos_page_download_and_remove_flow(self):
        api_url, url_map, _imgs = _build_release_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "logos"
            store = LogoStore(cache_dir)
            changed = []

            def fake_download(target, *, cancelled=None, progress=None):
                with patch("urllib.request.build_opener", return_value=_fake_opener_for(url_map)):
                    return download_picons(target, api_url=api_url, cancelled=cancelled, progress=progress)

            page = LogosPage(store, downloader=fake_download)
            page.logos_changed.connect(lambda: changed.append(True))
            self.assertFalse(page.remove_button.isEnabled())
            self.assertEqual(page.download_button.text(), "Download logos")
            self.assertIn("Not downloaded", page.status_row.subtitle.text())

            page.download_button.click()
            _spin_until(lambda: not page.busy())
            self.assertTrue(store.available())
            self.assertEqual(len(changed), 1)
            self.assertTrue(page.remove_button.isEnabled())
            self.assertEqual(page.download_button.text(), "Update logos")
            self.assertIn("2026-12-12--19-02-21", page.status_row.subtitle.text())

            page.remove_button.click()
            self.assertFalse(store.available())
            self.assertEqual(len(changed), 2)
            self.assertFalse(page.remove_button.isEnabled())
            self.assertEqual(page.download_button.text(), "Download logos")
            self.assertIn("removed", page.status.text().lower())

    def test_logos_page_cancellation_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LogoStore(Path(tmp) / "logos")
            started = threading.Event()

            def slow_download(target, *, cancelled=None, progress=None):
                started.set()
                while not cancelled.wait(0.01):
                    pass
                raise DownloadCancelled("cancelled")

            page = LogosPage(store, downloader=slow_download)
            page.start_download()
            self.assertTrue(started.wait(1.0))
            self.assertTrue(page.busy())
            page.cancel_download()
            _spin_until(lambda: not page.busy())
            self.assertIn("cancelled", page.status.text().lower())

            def failing_download(target, *, cancelled=None, progress=None):
                raise ValueError("Could not reach the logo download server.")

            page2 = LogosPage(store, downloader=failing_download)
            page2.start_download()
            _spin_until(lambda: not page2.busy())
            self.assertIn("Could not reach", page2.status.text())

    def test_preferences_dialogs_expose_logos_page_and_primary_button(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = LogoStore(base / "logos")
            backend = SimpleNamespace(directory=base, running=True, source="")
            dialog = ReceiverDialog(
                backend, base, source_ready=True, preferences=Preferences(),
                save_timeshift=lambda *_: True, save_languages=lambda *_: True,
                logo_store=store,
            )
            try:
                self.assertIn("logos", dialog.page_info)
                dialog.show_page("logos")
                self.assertEqual(dialog.primary_button.text(), "Download logos")
                self.assertTrue(dialog.primary_button.isEnabled())
            finally:
                dialog.close()

            demo = LocalSettingsDialog(Preferences(), lambda *_: True, logo_store=store)
            try:
                self.assertIn("logos", demo.page_info)
                demo.show_page("logos")
                self.assertEqual(demo.primary_button.text(), "Download logos")
            finally:
                demo.close()

    def test_sidebar_and_guide_render_logos_in_light_and_dark_themes(self):
        api_url, url_map, _imgs = _build_release_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "logos"
            with patch("urllib.request.build_opener", return_value=_fake_opener_for(url_map)):
                download_picons(cache_dir, api_url=api_url)
            store = LogoStore(cache_dir)
            refs = {"ch1": "1_0_19_283D_3FB_1_C00000_0_0_0"}

            # Sidebar ChannelList paint with light and dark palette.
            sidebar = ChannelList()
            sidebar.resize(280, 140)
            sidebar.set_logo_store(store)
            sidebar.addItem("Das Erste HD", "ch1")
            sidebar.addItem("ARTE HD", "ch2")
            sidebar.set_service_refs(refs)
            for bg in (QColor("#fafafb"), QColor("#222226")):
                pal = QPalette(sidebar.palette())
                pal.setColor(QPalette.ColorRole.Window, bg)
                sidebar.setPalette(pal)
                image = QImage(sidebar.size(), QImage.Format.Format_ARGB32)
                sidebar.render(image)
            self.assertIsNotNone(store.pixmap(refs["ch1"], "Das Erste HD", dark_ui=False))
            self.assertIsNotNone(store.pixmap(refs["ch1"], "Das Erste HD", dark_ui=True))

            # TV Guide EpgTimeline paint with logos.
            guide = ProgrammeGuide()
            dlg = GuideDialog(
                guide,
                [("ch1", "Das Erste HD"), ("ch2", "ARTE HD")],
                "ch1",
                logo_store=store,
                service_refs=refs,
            )
            try:
                dlg.resize(760, 480)
                img = QImage(dlg.timeline.viewport().size(), QImage.Format.Format_ARGB32)
                dlg.timeline.viewport().render(img)
            finally:
                dlg.close()


if __name__ == "__main__":
    unittest.main()
