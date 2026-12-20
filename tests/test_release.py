import hashlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SOURCE = runpy.run_path(str(ROOT / 'packaging/collect-sources.py'))
VERSION = runpy.run_path(str(ROOT / 'packaging/version.py'))
VERIFY = runpy.run_path(str(ROOT / 'packaging/verify-release.py'))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archive(path, files):
    with tarfile.open(path, 'w:gz') as stream:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            stream.addfile(member, io.BytesIO(data))


class ReleaseTests(unittest.TestCase):
    def test_single_version_drives_metadata_filename_and_tag(self):
        from satip_desktop import __version__
        version, image, tag = VERSION['identifiers'](ROOT)
        self.assertEqual(version, __version__)
        self.assertEqual(image, 'SAT-IP-Desktop-0.1.0-x86_64.AppImage')
        self.assertEqual(tag, 'v' + version)

    def test_bad_version_cannot_become_a_filename(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'src/satip_desktop/__init__.py'
            path.parent.mkdir(parents=True)
            path.write_text('__version__ = "../../bad"')
            with self.assertRaisesRegex(ValueError, 'Unsupported'):
                VERSION['identifiers'](root)

    def test_release_is_manual_reviewed_with_scoped_write_permission(self):
        workflow = (ROOT / '.github/workflows/release.yml').read_text()
        self.assertIn('workflow_dispatch:', workflow)
        self.assertNotIn('  push:', workflow)
        self.assertIn('inputs.licence_reviewed', workflow)
        self.assertIn('--verify-tag', workflow)
        self.assertNotIn('--draft', workflow)
        self.assertNotIn('--prerelease', workflow)
        self.assertIn('--checkout "$PWD" --release', workflow)
        self.assertIn('validation/check-appimage.sh', workflow)
        self.assertEqual(workflow.count('contents: write'), 1)
        self.assertNotIn('actions/upload-artifact', (ROOT / '.github/workflows/checks.yml').read_text())

    def test_debian_source_checksums_and_sizes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.tar.gz'
            source.write_bytes(b'source')
            dsc = root / 'source.dsc'
            dsc.write_text('Checksums-Sha256:\n ' + sha(b'source') + ' 6 source.tar.gz\n')
            self.assertEqual(SOURCE['dsc_files'](dsc), [dsc, source])
            source.write_bytes(b'tamper')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                SOURCE['dsc_files'](dsc)

    def test_debian_source_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            dsc = Path(directory) / 'source.dsc'
            dsc.write_text('Checksums-Sha256:\n ' + 'a' * 64 + ' 1 ../escape\n')
            with self.assertRaisesRegex(ValueError, 'Unsafe'):
                SOURCE['dsc_files'](dsc)

    def test_debian_source_without_sha256_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            dsc = Path(directory) / 'source.dsc'
            dsc.write_text('Checksums-Sha1:\n abc 1 source.tar.gz\n')
            with self.assertRaisesRegex(ValueError, 'Missing SHA256'):
                SOURCE['dsc_files'](dsc)

    def test_pinned_download_reuses_only_matching_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.tar.gz'
            path.write_bytes(b'verified')
            pin = dict(name=path.name, url='https://example.invalid/source', sha256=sha(b'verified'))
            with patch('urllib.request.urlopen') as fetch:
                self.assertEqual(SOURCE['download'](pin, root), path)
                fetch.assert_not_called()
            path.write_bytes(b'bad')
            with patch('urllib.request.urlopen', return_value=io.BytesIO(b'wrong')):
                with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                    SOURCE['download'](pin, root)
            self.assertEqual(path.read_bytes(), b'bad')

    def test_notices_preserve_paths_without_extracting_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'sources.tar.gz'
            archive(path, {'src/LICENSES/MIT.txt': b'MIT', 'src/NOTICE': b'notice', 'src/code.c': b'code'})
            self.assertEqual(SOURCE['copy_notices'](path, root / 'notices'), 2)
            self.assertEqual((root / 'notices/src/LICENSES/MIT.txt').read_bytes(), b'MIT')
            self.assertFalse((root / 'notices/src/code.c').exists())

    def test_unsafe_notices_and_release_archives_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'sources.tar.gz'
            archive(path, {'../LICENSE': b'bad'})
            with self.assertRaisesRegex(ValueError, 'Unsafe'):
                SOURCE['copy_notices'](path, root / 'notices')
            with self.assertRaisesRegex(ValueError, 'Unsafe'):
                VERIFY['archive_hashes'](path)

    def test_unknown_owner_is_not_silently_omitted(self):
        result = subprocess.CompletedProcess([], 1, '', '')
        with patch('subprocess.run', return_value=result):
            with self.assertRaisesRegex(ValueError, 'No unique'):
                SOURCE['owner'](Path('/usr/lib/no-such-library.so'))

    def test_pins_are_safe_unique_and_cover_runtime(self):
        pins = json.loads((ROOT / 'packaging/source-pins.json').read_text())
        names = set()
        for pin in pins['archives']:
            self.assertEqual(Path(pin['name']).name, pin['name'])
            self.assertRegex(pin['sha256'], r'^[0-9a-f]{64}$')
            self.assertTrue(pin['url'].startswith('https://'))
            self.assertNotIn(pin['name'], names)
            names.add(pin['name'])
        self.assertTrue({'runtime-sources.tar.gz', 'fuse-3.15.0.tar.xz', 'squashfuse-0.5.2.tar.gz',
                         f"Python-{pins['python_version']}.tar.xz"} <= names)

    def test_debian_snapshot_requires_pinned_matching_uris(self):
        with tempfile.TemporaryDirectory() as directory:
            sources = Path(directory) / 'debian.sources'
            sources.write_text(
                'Types: deb deb-src\n'
                'URIs: http://snapshot.debian.org/archive/debian/20261218T000000Z\n'
                'Suites: bookworm\n\n'
                'Types: deb deb-src\n'
                'URIs: http://snapshot.debian.org/archive/debian-security/20261218T000000Z\n'
                'Suites: bookworm-security\n'
            )
            info = SOURCE['debian_snapshot'](sources)
            self.assertEqual(info['timestamp'], '20261218T000000Z')
            self.assertEqual(len(info['uris']), 2)
            sources.write_text('Types: deb\nURIs: http://deb.debian.org/debian\n')
            with self.assertRaisesRegex(ValueError, 'Unpinned Debian APT'):
                SOURCE['debian_snapshot'](sources)
            sources.write_text(
                'URIs: http://snapshot.debian.org/archive/debian/20261218T000000Z\n'
                'URIs: http://snapshot.debian.org/archive/debian-security/20261217T000000Z\n'
            )
            with self.assertRaisesRegex(ValueError, 'Mismatched Debian APT snapshot'):
                SOURCE['debian_snapshot'](sources)

    def test_python_source_pin_check_fails_closed(self):
        pins = {'python_version': '3.13.18', 'archives': [{'name': 'Python-3.13.18.tar.xz'}]}
        SOURCE['check_python_source'](Path('/unused'), pins, version='3.13.18')
        with self.assertRaisesRegex(ValueError, 'Bundled Python version mismatch'):
            SOURCE['check_python_source'](Path('/unused'), pins, version='3.13.5')
        with self.assertRaisesRegex(ValueError, 'Missing pinned Python source archive'):
            SOURCE['check_python_source'](Path('/unused'), {'python_version': '3.13.18', 'archives': []}, version='3.13.18')

    def test_run_apt_retries_transient_snapshot_errors_only(self):
        transient = subprocess.CompletedProcess([], 100, '', 'E: Failed to fetch ... 503 Service Unavailable')
        success = subprocess.CompletedProcess([], 0, 'ok', '')
        with patch('subprocess.run', side_effect=[transient, success]) as run, patch('time.sleep'):
            self.assertEqual(SOURCE['run_apt']('update', attempts=3), 'ok')
            self.assertEqual(run.call_count, 2)
        missing = subprocess.CompletedProcess([], 100, '', 'E: Unable to find a source package for foo')
        with patch('subprocess.run', return_value=missing) as run, patch('time.sleep'):
            with self.assertRaises(RuntimeError):
                SOURCE['run_apt']('source', 'foo=1', attempts=3)
            self.assertEqual(run.call_count, 1)


class AssetVerificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.output = self.root / 'release'
        self.output.mkdir()
        self.files = {'README.md': b'frontend source'}
        hashes = {p: sha(data) for p, data in self.files.items()}
        self.manifest = dict(revision=None, checkout_dirty=True, sha256=hashes,
                             source_id=sha(json.dumps(hashes, sort_keys=True).encode()))
        self.json_asset('source-manifest.json', self.manifest)
        self.backend = {'tvheadend.tar.gz': b'backend', 'runtime-sources.tar.gz': b'runtime'}
        self.runtime = dict(runtime_size=7, runtime_sha256=sha(b'runtime'), files={'musl.tar.gz': sha(b'musl')})
        runtime_archive = self.root / 'runtime-build-sources.tar.gz'
        archive(runtime_archive, {'musl.tar.gz': b'musl'})
        self.dependencies = dict(schema=1, runtime_build=self.runtime,
                                 debian_binaries=[dict(package='libtest:amd64', source='test', source_version='1')],
                                 debian_sources=[dict(package='test', version='1', files=[dict(path='debian/test.tar.gz', sha256=sha(b'debian'))])],
                                 upstream_sources=[dict(path='runtime/runtime-build-sources.tar.gz', sha256=sha(runtime_archive.read_bytes()))])
        self.json_asset('dependency-sources.json', self.dependencies)
        archive(self.output / 'desktop-build-sources.tar.gz', {
            **self.files, **self.backend, 'source-manifest.json': (self.output / 'source-manifest.json').read_bytes()})
        archive(self.output / 'third-party-sources.tar.gz', {
            'debian/test.tar.gz': b'debian', 'runtime/runtime-build-sources.tar.gz': runtime_archive.read_bytes(),
            'dependency-sources.json': (self.output / 'dependency-sources.json').read_bytes()})
        names = ('THIRD_PARTY.md', 'common/GPL-3', 'common/LGPL-3', 'satip-desktop-MIT.txt',
                 'python3.13-PSF.txt', 'tvheadend.txt', 'AppImage-runtime-MIT.txt',
                 'adwaita-icon-theme.txt', 'libtest_amd64.txt')
        self.notices = {'licenses/' + n: b'notice' for n in names}
        archive(self.output / 'LICENSES.tar.gz', self.notices)
        for name in ('THIRD_PARTY.md', 'BUILD-PACKAGES.txt', 'requirements-appimage.txt'):
            (self.output / name).write_bytes(b'inventory')
        (self.output / 'SAT-IP-Desktop-test-x86_64.AppImage').write_bytes(b'runtimepayload')
        self.checksums()
        self.addCleanup(patch.stopall)
        patch.dict(VERIFY['verify'].__globals__, BACKEND_SOURCES={p: sha(d) for p, d in self.backend.items()}).start()

    def json_asset(self, name, data):
        (self.output / name).write_text(json.dumps(data, indent=2) + '\n')

    def checksums(self):
        (self.output / 'SHA256SUMS').write_text(''.join(
            sha(p.read_bytes()) + '  ' + p.name + '\n'
            for p in sorted(self.output.iterdir()) if p.name != 'SHA256SUMS'))

    def test_complete_assets_pass(self):
        self.assertEqual(VERIFY['verify'](self.output), self.manifest['source_id'])

    def test_binary_tampering_is_rejected(self):
        (self.output / 'SAT-IP-Desktop-test-x86_64.AppImage').write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            VERIFY['verify'](self.output)

    def test_missing_asset_even_with_new_checksums_is_rejected(self):
        (self.output / 'LICENSES.tar.gz').unlink()
        self.checksums()
        with self.assertRaisesRegex(ValueError, 'Missing required'):
            VERIFY['verify'](self.output)

    def test_missing_licence_is_rejected(self):
        self.notices.pop('licenses/common/GPL-3')
        archive(self.output / 'LICENSES.tar.gz', self.notices)
        self.checksums()
        with self.assertRaisesRegex(ValueError, 'Missing release licence'):
            VERIFY['verify'](self.output)

    def test_source_mismatch_is_rejected(self):
        archive(self.output / 'desktop-build-sources.tar.gz', {**self.files, **self.backend, 'README.md': b'wrong'})
        self.checksums()
        with self.assertRaisesRegex(ValueError, 'Application source archive mismatch'):
            VERIFY['verify'](self.output)

    def test_dirty_release_is_rejected(self):
        for name, data in self.files.items():
            (self.root / name).write_bytes(data)
        with patch('subprocess.check_output', side_effect=['commit\n', ' M README.md\n']):
            with self.assertRaisesRegex(ValueError, 'clean committed'):
                VERIFY['verify'](self.output, self.root, release=True)

    def test_wrong_runtime_even_with_new_checksums_is_rejected(self):
        (self.output / 'SAT-IP-Desktop-test-x86_64.AppImage').write_bytes(b'changedpayload')
        self.checksums()
        with self.assertRaisesRegex(ValueError, 'runtime/source identity'):
            VERIFY['verify'](self.output)


class QtSourceCoverageTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.pyside = Path(self.directory.name) / 'PySide6'
        self.libs = self.pyside / 'Qt/lib'
        self.libs.mkdir(parents=True)
        self.distributions = [SimpleNamespace(metadata={'Name': name}, version='6.12.0')
                              for name in ('PySide6_Essentials', 'shiboken6')]
        self.mock = patch('importlib.metadata.distributions', return_value=self.distributions)
        self.mock.start()
        self.addCleanup(self.mock.stop)

    def test_known_libraries_are_covered(self):
        for name in ('libQt6Core.so.6', 'libQt6QmlCompiler.so.6', 'libQt6WaylandClient.so.6', 'libicuuc.so.73'):
            (self.libs / name).touch()
        SOURCE['check_qt_sources'](self.pyside, {'qt_version': '6.12.0'})

    def test_unknown_library_requires_source_mapping_review(self):
        (self.libs / 'libQt6NewModule.so.6').touch()
        with self.assertRaisesRegex(ValueError, 'No pinned source mapping'):
            SOURCE['check_qt_sources'](self.pyside, {'qt_version': '6.12.0'})

    def test_wheel_and_icu_version_changes_fail_closed(self):
        self.distributions[0].version = '6.12.1'
        with self.assertRaisesRegex(ValueError, 'Wheel/source version mismatch'):
            SOURCE['check_qt_sources'](self.pyside, {'qt_version': '6.12.0'})
        self.distributions[0].version = '6.12.0'
        (self.libs / 'libicuuc.so.74').touch()
        with self.assertRaisesRegex(ValueError, 'Review ICU'):
            SOURCE['check_qt_sources'](self.pyside, {'qt_version': '6.12.0'})
