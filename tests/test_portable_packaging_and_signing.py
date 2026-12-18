"""Tests for portable data mode, UPX/version metadata, portable zip packaging, and signing pipeline."""
import hashlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILD_CONFIG_DIR = REPO_ROOT / "build-config"
if str(BUILD_CONFIG_DIR) not in sys.path:
    sys.path.insert(0, str(BUILD_CONFIG_DIR))

import main as main_module
import version_info


class PortableDataModeTests(unittest.TestCase):
    def setUp(self):
        main_module._APP_DATA_DIR_CACHE.clear()

    def tearDown(self):
        main_module._APP_DATA_DIR_CACHE.clear()

    def test_portable_flag_beside_frozen_exe_redirects_app_data_and_db(self):
        with tempfile.TemporaryDirectory(prefix="acies-portable-") as tmp:
            app_dir = Path(tmp) / "ACIES Scheduler"
            app_dir.mkdir()
            fake_exe = app_dir / "ACIES Scheduler.exe"
            fake_exe.write_bytes(b"")
            (app_dir / "portable.flag").write_text("", encoding="utf-8")

            env_patch = {"ACIES_PORTABLE": "", "ACIES_DB_PATH": ""}
            with patch.object(main_module.sys, "frozen", True, create=True), \
                 patch.object(main_module.sys, "executable", str(fake_exe)), \
                 patch.dict(os.environ, env_patch, clear=False):
                os.environ.pop("ACIES_DB_PATH", None)
                resolved = main_module.get_app_data_dir()
                expected = str(app_dir / "data")
                self.assertEqual(expected, resolved)
                self.assertTrue(os.path.isdir(expected))
                self.assertEqual(
                    str(app_dir / "data" / "acies_project.db"),
                    os.environ.get("ACIES_DB_PATH"),
                )

    def test_without_portable_flag_uses_standard_documents_dir(self):
        with tempfile.TemporaryDirectory(prefix="acies-nonportable-") as tmp:
            app_dir = Path(tmp) / "ACIES Scheduler"
            docs_dir = Path(tmp) / "Documents"
            app_dir.mkdir()
            docs_dir.mkdir()
            fake_exe = app_dir / "ACIES Scheduler.exe"
            fake_exe.write_bytes(b"")

            with patch.object(main_module.sys, "frozen", True, create=True), \
                 patch.object(main_module.sys, "executable", str(fake_exe)), \
                 patch.object(main_module.sys, "platform", "win32"), \
                 patch.object(main_module, "_migrate_legacy_app_data"), \
                 patch.object(main_module, "_get_windows_documents_dir", return_value=str(docs_dir)), \
                 patch.dict(os.environ, {"ACIES_PORTABLE": ""}, clear=False):
                self.assertIsNone(main_module.get_portable_data_dir())
                resolved = main_module.get_app_data_dir()
                self.assertEqual(str(docs_dir / "ProjectManagementApp"), resolved)

    def test_env_flag_enables_portable_mode_without_flag_file(self):
        with tempfile.TemporaryDirectory(prefix="acies-portable-env-") as tmp:
            app_dir = Path(tmp) / "ACIES Scheduler"
            app_dir.mkdir()
            fake_exe = app_dir / "ACIES Scheduler.exe"
            fake_exe.write_bytes(b"")

            with patch.object(main_module.sys, "frozen", True, create=True), \
                 patch.object(main_module.sys, "executable", str(fake_exe)), \
                 patch.dict(os.environ, {"ACIES_PORTABLE": "1"}, clear=False):
                self.assertEqual(str(app_dir / "data"), main_module.get_portable_data_dir())
                self.assertEqual(str(app_dir / "data"), main_module.get_app_data_dir())

    def test_unwritable_portable_dir_falls_back_to_user_profile(self):
        with tempfile.TemporaryDirectory(prefix="acies-portable-ro-") as tmp:
            app_dir = Path(tmp) / "ReadOnlyShare"
            docs_dir = Path(tmp) / "Documents"
            app_dir.mkdir()
            docs_dir.mkdir()
            fake_exe = app_dir / "ACIES Scheduler.exe"
            fake_exe.write_bytes(b"")
            (app_dir / "portable.flag").write_text("", encoding="utf-8")

            real_makedirs = os.makedirs

            def flaky_makedirs(path, exist_ok=False):
                if os.path.normcase(str(path)) == os.path.normcase(str(app_dir / "data")):
                    raise PermissionError("Read-only share")
                return real_makedirs(path, exist_ok=exist_ok)

            with patch.object(main_module.sys, "frozen", True, create=True), \
                 patch.object(main_module.sys, "executable", str(fake_exe)), \
                 patch.object(main_module.sys, "platform", "win32"), \
                 patch.object(main_module, "_migrate_legacy_app_data"), \
                 patch.object(main_module, "_get_windows_documents_dir", return_value=str(docs_dir)), \
                 patch.object(main_module.os, "makedirs", side_effect=flaky_makedirs), \
                 patch.dict(os.environ, {"ACIES_PORTABLE": ""}, clear=False):
                resolved = main_module.get_app_data_dir()
                self.assertEqual(str(docs_dir / "ProjectManagementApp"), resolved)


class VersionMetadataAndSpecTests(unittest.TestCase):
    def test_parse_version_tuple_handles_semver_and_four_part(self):
        self.assertEqual((2, 5, 3, 0), version_info.parse_version_tuple("2.5.3"))
        self.assertEqual((3, 1, 0, 42), version_info.parse_version_tuple("3.1.0.42"))
        with self.assertRaises(ValueError):
            version_info.parse_version_tuple("not-a-version")

    def test_build_version_info_embeds_company_product_and_version(self):
        vi = version_info.build_version_info(
            REPO_ROOT,
            file_description="ACIES Scheduler",
            internal_name="ACIES Scheduler",
            original_filename="ACIES Scheduler.exe",
        )
        if vi is None:
            self.skipTest("PyInstaller Windows versioninfo unavailable on this host")
        expected_version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        major, minor, patch, build = version_info.parse_version_tuple(expected_version)
        self.assertEqual((major << 16) | minor, vi.ffi.fileVersionMS)
        self.assertEqual((patch << 16) | build, vi.ffi.fileVersionLS)
        raw = vi.toRaw()
        self.assertGreater(len(raw), 100)
        string_entries = {s.name: s.val for s in vi.kids[0].kids[0].kids}
        self.assertEqual("ACIES Engineering", string_entries["CompanyName"])
        self.assertEqual("ACIES Scheduler", string_entries["ProductName"])
        self.assertEqual("ACIES Scheduler.exe", string_entries["OriginalFilename"])
        self.assertEqual(expected_version, string_entries["ProductVersion"])

    def test_both_specs_disable_upx_and_attach_version_metadata(self):
        for rel in ("ACIES Scheduler.spec", "build-config/ACIES Scheduler.spec"):
            with self.subTest(spec=rel):
                text = (REPO_ROOT / rel).read_text(encoding="utf-8")
                self.assertNotIn("upx=True", text)
                self.assertGreaterEqual(text.count("upx=False"), 3)
                self.assertIn("build_version_info", text)
                self.assertIn("version=main_version_info", text)
                self.assertIn("version=helper_version_info", text)


class PortableBuildAndSigningPipelineTests(unittest.TestCase):
    def test_build_script_supports_portable_zip_and_staged_packaging(self):
        text = (REPO_ROOT / "build-config" / "build.ps1").read_text(encoding="utf-8")
        for token in (
            "[switch]$PortableOnly",
            "[switch]$SkipPackaging",
            "[switch]$PackageOnly",
            "New-PortableZip",
            "acies-scheduler-portable.zip",
            "ACIES Scheduler.exe.config",
            "PORTABLE-README.txt",
            "portable.flag",
            "Assert-ExecutableVersionMetadata",
        ):
            with self.subTest(token=token):
                self.assertIn(token, text)

    def test_dotnet_host_config_enables_load_from_remote_sources(self):
        cfg_path = REPO_ROOT / "build-config" / "ACIES Scheduler.exe.config"
        self.assertTrue(cfg_path.is_file())
        text = cfg_path.read_text(encoding="utf-8")
        self.assertIn('<loadFromRemoteSources enabled="true" />', text)

    def test_sign_targets_lists_only_acies_binaries(self):
        if sys.platform != "win32":
            self.skipTest("PowerShell sign-targets script test runs on Windows")
        with tempfile.TemporaryDirectory(prefix="acies-sign-targets-") as tmp:
            bundle = Path(tmp) / "ACIES Scheduler"
            scripts_dir = bundle / "_internal" / "scripts"
            (scripts_dir / "CleanCAD-bin" / "net48").mkdir(parents=True)
            (bundle / "ACIES Scheduler.exe").write_bytes(b"")
            (bundle / "acies-pdf-tools.exe").write_bytes(b"")
            (scripts_dir / "StripRefPaths.dll").write_bytes(b"")
            (scripts_dir / "CleanCAD-bin" / "net48" / "AutoCADCommands.CleanCADCommands.dll").write_bytes(b"")
            # Third-party DLL that must NOT be selected for re-signing.
            (scripts_dir / "CleanCAD-bin" / "net48" / "Newtonsoft.Json.dll").write_bytes(b"")

            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(REPO_ROOT / "build-config" / "sign-targets.ps1"),
                    "-BundleDir",
                    str(bundle),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            listed = [Path(line.strip()).name for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(
                [
                    "ACIES Scheduler.exe",
                    "acies-pdf-tools.exe",
                    "StripRefPaths.dll",
                    "AutoCADCommands.CleanCADCommands.dll",
                ],
                listed,
            )
            self.assertNotIn("Newtonsoft.Json.dll", listed)

    def test_release_workflow_signs_before_packaging_and_publishes_portable_zip(self):
        workflow_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
        workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        self.assertEqual("write", workflow["permissions"]["id-token"])
        self.assertEqual("write", workflow["permissions"]["contents"])

        steps = workflow["jobs"]["release"]["steps"]
        names = [step.get("name") for step in steps]
        by_name = {step.get("name"): step for step in steps}

        # Ordering: bundle -> check signing -> login -> sign bundle -> verify bundle -> package -> sign installer -> verify installer -> publish
        expected_order = [
            "Build application bundle",
            "Check code-signing configuration",
            "Azure login",
            "Sign application binaries",
            "Verify application signatures",
            "Package portable archive and installer",
            "Sign installer",
            "Verify installer signature",
            "Publish GitHub release",
        ]
        indices = [names.index(n) for n in expected_order]
        self.assertEqual(sorted(indices), indices)

        self.assertIn("-SkipPackaging", by_name["Build application bundle"]["run"])
        self.assertIn("-PackageOnly", by_name["Package portable archive and installer"]["run"])
        self.assertEqual("azure/artifact-signing-action@v2", by_name["Sign application binaries"]["uses"])
        self.assertEqual("azure/artifact-signing-action@v2", by_name["Sign installer"]["uses"])
        self.assertEqual("SHA256", by_name["Sign application binaries"]["with"]["file-digest"])
        self.assertEqual(
            "http://timestamp.acs.microsoft.com",
            by_name["Sign application binaries"]["with"]["timestamp-rfc3161"],
        )

        published_files = by_name["Publish GitHub release"]["with"]["files"]
        self.assertIn("dist/setup/acies-scheduler-setup.exe", published_files)
        self.assertIn("dist/portable/acies-scheduler-portable.zip", published_files)


def _make_portable_zip_bytes(version_marker="2.6.0", *, nested=True, include_helper=True, extra_entries=None):
    buf = io.BytesIO()
    prefix = "ACIES Scheduler/" if nested else ""
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{prefix}ACIES Scheduler.exe", f"exe-{version_marker}".encode("utf-8"))
        if include_helper:
            zf.writestr(f"{prefix}acies-pdf-tools.exe", f"helper-{version_marker}".encode("utf-8"))
        zf.writestr(
            f"{prefix}ACIES Scheduler.exe.config",
            "<configuration><runtime><loadFromRemoteSources enabled=\"true\" /></runtime></configuration>",
        )
        zf.writestr(f"{prefix}PORTABLE-README.txt", f"ACIES Scheduler {version_marker}")
        zf.writestr(f"{prefix}_internal/VERSION", version_marker)
        zf.writestr(f"{prefix}_internal/new_module.py", "# new")
        for name, content in (extra_entries or {}).items():
            zf.writestr(name, content)
    return buf.getvalue()


class _FakeStreamResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=8192):
        yield self.body


class PortableAutoUpdaterTests(unittest.TestCase):
    def _new_api(self):
        api = main_module.Api.__new__(main_module.Api)
        api.app_version = "2.5.3"
        api.app_update_repo = "jacobhusband/ProjectManagement"
        api.app_installer_name = main_module.APP_INSTALLER_NAME
        api.app_portable_archive_name = main_module.APP_PORTABLE_ARCHIVE_NAME
        return api

    def test_is_portable_install_distinguishes_portable_vs_inno_setup_vs_source(self):
        api = self._new_api()
        with tempfile.TemporaryDirectory(prefix="acies-install-detect-") as tmp:
            app_dir = Path(tmp) / "ACIES Scheduler"
            app_dir.mkdir()
            exe = app_dir / "ACIES Scheduler.exe"
            exe.write_bytes(b"")

            # Source run (unfrozen) -> not portable.
            with patch.object(main_module.sys, "frozen", False, create=True):
                self.assertFalse(api._is_portable_install())

            # Frozen without unins*.exe -> portable.
            with patch.object(main_module.sys, "frozen", True, create=True), \
                 patch.object(main_module.sys, "executable", str(exe)):
                self.assertTrue(api._is_portable_install())

            # Frozen with Inno Setup unins000.exe -> installed.
            (app_dir / "unins000.exe").write_bytes(b"")
            with patch.object(main_module.sys, "frozen", True, create=True), \
                 patch.object(main_module.sys, "executable", str(exe)):
                self.assertFalse(api._is_portable_install())

    def test_fetch_latest_release_selects_portable_zip_when_portable(self):
        api = self._new_api()
        payload = {
            "tag_name": "v2.6.0",
            "body": "Notes",
            "html_url": "https://github.com/jacobhusband/ProjectManagement/releases/tag/v2.6.0",
            "assets": [
                {
                    "name": "acies-scheduler-setup.exe",
                    "browser_download_url": "https://github.com/jacobhusband/ProjectManagement/releases/download/v2.6.0/acies-scheduler-setup.exe",
                    "digest": "sha256:" + "a" * 64,
                },
                {
                    "name": "acies-scheduler-portable.zip",
                    "browser_download_url": "https://github.com/jacobhusband/ProjectManagement/releases/download/v2.6.0/acies-scheduler-portable.zip",
                    "digest": "sha256:" + "b" * 64,
                },
            ],
        }
        with patch.object(api, "_github_api_json", return_value=payload), \
             patch.object(api, "_is_portable_install", return_value=True):
            status = api.get_app_update_status(force=True)
        self.assertEqual("success", status["status"])
        self.assertTrue(status["update_available"])
        self.assertEqual("portable", status["update_kind"])
        self.assertTrue(status["download_url"].endswith("acies-scheduler-portable.zip"))

    def test_portable_updater_verifies_digest_validates_zip_and_launches_helper(self):
        api = self._new_api()
        zip_bytes = _make_portable_zip_bytes("2.6.0")
        good_digest = "sha256:" + hashlib.sha256(zip_bytes).hexdigest()
        portable_url = (
            "https://github.com/jacobhusband/ProjectManagement/releases/download/v2.6.0/"
            "acies-scheduler-portable.zip"
        )
        release = {
            "download_url": portable_url,
            "portable_download_url": portable_url,
            "digest": good_digest,
            "portable_digest": good_digest,
            "latest_version": "2.6.0",
            "update_kind": "portable",
        }

        with tempfile.TemporaryDirectory(prefix="acies-portable-upd-") as tmp:
            app_dir = Path(tmp) / "ACIES Scheduler"
            app_dir.mkdir()
            exe = app_dir / "ACIES Scheduler.exe"
            exe.write_bytes(b"old")

            launched_cmd = []

            def fake_popen(cmd, **kwargs):
                launched_cmd.append(cmd)
                return MagicMock()

            with patch.object(main_module.sys, "frozen", True, create=True), \
                 patch.object(main_module.sys, "executable", str(exe)), \
                 patch.object(api, "_fetch_latest_release", return_value=release), \
                 patch.object(main_module.requests, "get", return_value=_FakeStreamResponse(zip_bytes)), \
                 patch.object(main_module.subprocess, "Popen", side_effect=fake_popen), \
                 patch.object(main_module.threading, "Thread") as fake_thread:
                result = api.download_and_install_app_update("https://evil.example/fake.zip")

            self.assertEqual("success", result["status"])
            self.assertEqual("portable", result["update_kind"])
            self.assertEqual(1, len(launched_cmd))
            self.assertIn("-File", launched_cmd[0])
            helper_ps1 = Path(launched_cmd[0][-1])
            self.assertTrue(helper_ps1.is_file())
            helper_ps1.unlink(missing_ok=True)
            Path(result["archive_path"]).unlink(missing_ok=True)
            fake_thread.assert_called_once()

    def test_portable_updater_rejects_zip_slip_and_bad_digest_before_exiting(self):
        api = self._new_api()
        evil_zip = _make_portable_zip_bytes(
            "2.6.0",
            extra_entries={"../../evil.txt": "pwned"},
        )
        evil_digest = "sha256:" + hashlib.sha256(evil_zip).hexdigest()
        portable_url = (
            "https://github.com/jacobhusband/ProjectManagement/releases/download/v2.6.0/"
            "acies-scheduler-portable.zip"
        )
        release = {
            "download_url": portable_url,
            "portable_download_url": portable_url,
            "digest": evil_digest,
            "portable_digest": evil_digest,
            "latest_version": "2.6.0",
            "update_kind": "portable",
        }
        with tempfile.TemporaryDirectory(prefix="acies-portable-evil-") as tmp:
            app_dir = Path(tmp) / "ACIES Scheduler"
            app_dir.mkdir()
            exe = app_dir / "ACIES Scheduler.exe"
            exe.write_bytes(b"old")
            with patch.object(main_module.sys, "frozen", True, create=True), \
                 patch.object(main_module.sys, "executable", str(exe)), \
                 patch.object(api, "_fetch_latest_release", return_value=release), \
                 patch.object(main_module.requests, "get", return_value=_FakeStreamResponse(evil_zip)), \
                 patch.object(main_module.subprocess, "Popen") as popen:
                result = api.download_and_install_app_update()
            self.assertEqual("error", result["status"])
            self.assertIn("Unsafe path", result["message"])
            popen.assert_not_called()

    def test_portable_update_powershell_swaps_files_and_preserves_user_data(self):
        if sys.platform != "win32":
            self.skipTest("PowerShell portable update script runs on Windows")
        with tempfile.TemporaryDirectory(prefix="acies-portable-swap-") as tmp:
            root = Path(tmp)
            app_dir = root / "ACIES Scheduler"
            (app_dir / "_internal").mkdir(parents=True)
            (app_dir / "data").mkdir(parents=True)
            (app_dir / "ACIES Scheduler.exe").write_text("exe-2.5.3", encoding="utf-8")
            (app_dir / "acies-pdf-tools.exe").write_text("helper-2.5.3", encoding="utf-8")
            (app_dir / "_internal" / "VERSION").write_text("2.5.3", encoding="utf-8")
            (app_dir / "_internal" / "stale_old_file.py").write_text("# old", encoding="utf-8")
            (app_dir / "portable.flag").write_text("", encoding="utf-8")
            (app_dir / "data" / "tasks.json").write_text('[{"id":"250421"}]', encoding="utf-8")
            (app_dir / "my-custom-notes.txt").write_text("keep me", encoding="utf-8")

            zip_path = root / "acies-scheduler-portable.zip"
            zip_path.write_bytes(_make_portable_zip_bytes("2.6.0"))

            helper_ps1 = root / "run-update.ps1"
            helper_ps1.write_text(
                main_module.Api._build_portable_update_ps_script(
                    app_pid=0,
                    zip_path=zip_path,
                    app_dir=app_dir,
                    exe_path=app_dir / "ACIES Scheduler.exe",
                    relaunch=False,
                    show_dialogs=False,
                ),
                encoding="utf-8",
            )

            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(helper_ps1),
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(0, proc.returncode, proc.stdout + "\n" + proc.stderr)

            # New files installed, stale _internal file removed.
            self.assertEqual("exe-2.6.0", (app_dir / "ACIES Scheduler.exe").read_text(encoding="utf-8"))
            self.assertEqual("helper-2.6.0", (app_dir / "acies-pdf-tools.exe").read_text(encoding="utf-8"))
            self.assertEqual("2.6.0", (app_dir / "_internal" / "VERSION").read_text(encoding="utf-8"))
            self.assertTrue((app_dir / "_internal" / "new_module.py").is_file())
            self.assertFalse((app_dir / "_internal" / "stale_old_file.py").exists())
            self.assertTrue((app_dir / "ACIES Scheduler.exe.config").is_file())

            # User data, portable.flag, and custom user files preserved.
            self.assertTrue((app_dir / "portable.flag").is_file())
            self.assertEqual('[{"id":"250421"}]', (app_dir / "data" / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual("keep me", (app_dir / "my-custom-notes.txt").read_text(encoding="utf-8"))

            # Temp archive, backup dir, and helper script cleaned up.
            self.assertFalse(zip_path.exists())
            self.assertFalse(helper_ps1.exists())
            self.assertEqual([], list(app_dir.glob(".update-backup-*")))


if __name__ == "__main__":
    unittest.main()
