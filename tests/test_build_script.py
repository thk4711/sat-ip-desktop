from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


PACKAGING = Path(__file__).resolve().parents[1] / "packaging"


class BuildScriptTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.checkout = self.root / "checkout with spaces"
        packaging = self.checkout / "packaging"
        packaging.mkdir(parents=True)
        self.script = packaging / "build-appimage.sh"
        shutil.copy2(PACKAGING / self.script.name, self.script)
        (packaging / "stage-source.py").write_text(
            "from pathlib import Path\nimport sys\n"
            "Path(sys.argv[2], 'staged').write_text(sys.argv[1])\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for command in ("mkdir", "mktemp", "id", "dirname"):
            (self.bin / command).symlink_to(shutil.which(command))
        (self.bin / "python3").symlink_to(sys.executable)
        self.executable("uname", '#!/bin/sh\ncase "$1" in\n'
                        '-s) echo "${TEST_OS:-Linux}";;\n'
                        '-m) echo "${TEST_ARCH:-x86_64}";;\nesac\n')
        self.executable("docker", f"#!{sys.executable}\n" +
                        "import json, os, sys\n"
                        "with open(os.environ['DOCKER_LOG'], 'a') as log:\n"
                        "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                        "if sys.argv[1] == 'info':\n"
                        "    print(os.environ.get('TEST_DAEMON', 'linux/x86_64'))\n"
                        "    sys.exit(int(os.environ.get('TEST_DOCKER_EXIT', '0')))\n")
        self.tmp = self.root / "temporary files"
        self.tmp.mkdir()
        self.log = self.root / "docker.jsonl"
        self.environment = {**os.environ, "PATH": str(self.bin),
                            "TMPDIR": str(self.tmp), "DOCKER_LOG": str(self.log)}
        self.environment.pop("BUILD_JOBS", None)

    def executable(self, name, content):
        path = self.bin / name
        path.write_text(content)
        path.chmod(0o755)

    def run_script(self, *args, **environment):
        return subprocess.run(["/bin/bash", str(self.script), *args],
                              cwd=self.root, env={**self.environment, **environment},
                              text=True, capture_output=True)

    def test_help_needs_no_prerequisites(self):
        result = self.run_script("--help", PATH="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage:", result.stdout)
        self.assertFalse(self.log.exists())

    def test_missing_prerequisites_fail_before_creating_output(self):
        for command in ("python3", "docker"):
            with self.subTest(command=command):
                path = self.bin / command
                saved = self.bin / (command + ".saved")
                path.rename(saved)
                try:
                    result = self.run_script()
                finally:
                    saved.rename(path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Missing " + command, result.stderr)
                self.assertFalse((self.checkout / "dist").exists())

    def test_unsupported_hosts_and_daemons_fail_early(self):
        for environment, message in (
                ({"TEST_OS": "Darwin"}, "Linux x86-64"),
                ({"TEST_ARCH": "riscv64"}, "Unsupported target architecture"),
                ({"TEST_ARCH": "aarch64", "TEST_DAEMON": "linux/x86_64"}, "Linux/arm64 daemon"),
                ({"TEST_DAEMON": "linux/aarch64"}, "Linux/amd64 daemon"),
                ({"TEST_DOCKER_EXIT": "1"}, "Cannot access Docker")):
            with self.subTest(environment=environment):
                result = self.run_script(**environment)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse((self.checkout / "dist").exists())

    def test_arm64_native_and_cross_build_modes(self):
        # Native ARM64 host + arm64 Docker daemon uses Dockerfile.aarch64 without --platform.
        result = self.run_script(TEST_ARCH="aarch64", TEST_DAEMON="linux/arm64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.checkout / "dist/appimage-aarch64").is_dir())
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([call[0] for call in calls], ["info", "build", "run", "build", "run"])
        self.assertIn("satip-desktop-builder:debian13-aarch64", calls[-2])
        self.assertTrue(any(arg.endswith("Dockerfile.aarch64") for arg in calls[-2]))
        self.assertIn("TARGET_ARCH=aarch64", calls[-1])
        self.assertNotIn("--platform", calls[-2])

        # Explicit cross-build from x86_64 host with ALLOW_CROSS_BUILD=1 passes --platform linux/arm64.
        self.log.unlink()
        cross = self.run_script("--arch", "aarch64", "arm-out", ALLOW_CROSS_BUILD="1")
        self.assertEqual(cross.returncode, 0, cross.stderr)
        cross_calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertIn("--platform", cross_calls[-2])
        self.assertIn("linux/arm64", cross_calls[-2])
        self.assertIn("--platform", cross_calls[-1])
        self.assertIn("linux/arm64", cross_calls[-1])

    def test_invalid_jobs_and_extra_arguments_are_rejected(self):
        for jobs in ("0", "-1", "abc", "1.5"):
            result = self.run_script(BUILD_JOBS=jobs)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("positive integer", result.stderr)
        self.assertEqual(self.run_script("one", "two").returncode, 2)

    def test_tmpdir_output_paths_and_jobs_are_forwarded(self):
        result = self.run_script("custom output", BUILD_JOBS="2")
        self.assertEqual(result.returncode, 0, result.stderr)
        staging = list(self.tmp.glob("satip-appimage-source-*"))
        self.assertEqual(len(staging), 1)
        self.assertEqual((staging[0] / "staged").read_text(), str(self.checkout))
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([call[0] for call in calls], ["info", "build", "run", "build", "run"])
        self.assertIn("BUILD_JOBS=2", calls[-2])
        self.assertIn("satip-desktop-builder:debian12", calls[-2])
        self.assertIn("BUILD_JOBS=2", calls[-1])
        self.assertIn("satip-desktop-builder:debian12", calls[-1])
        self.assertIn(str(self.root / "custom output") + ":/output", calls[-1])
        self.assertIn(str(staging[0]) + ":/source:ro", calls[-1])

    def test_default_output_is_relative_to_checkout(self):
        result = self.run_script(TEST_DAEMON="linux/amd64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.checkout / "dist/appimage").is_dir())

    def test_invalid_tmpdir_reports_clear_error(self):
        result = self.run_script(TMPDIR=str(self.root / "missing"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot create staging directory", result.stderr)

    def test_runtime_is_built_with_source_inventory_instead_of_downloaded_binary(self):
        script = (PACKAGING / "build-in-container.sh").read_text()
        self.assertIn("runtime-release/runtime", script)
        self.assertIn("runtime_sha256", script)
        self.assertIn("runtime-build.json", script)
        self.assertNotIn("/releases/assets/", script)
        self.assertNotIn("/releases/download/continuous/", script)

    def test_container_build_cleans_temporary_appdir_and_squashfs_on_exit(self):
        script_path = PACKAGING / "build-in-container.sh"
        syntax = subprocess.run(["/bin/bash", "-n", str(script_path)], text=True, capture_output=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        script = script_path.read_text()
        self.assertIn("trap cleanup EXIT", script)
        self.assertIn('rm -rf -- "$app" "$app.squashfs"', script)
