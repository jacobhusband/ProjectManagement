"""The ACIES Ribbon installs only from the office update server, never from GitHub.

The ribbon archive sits in the same server folder as the app builds and must match the
SHA-256 pinned in main.py. Off the office network the plugin list says why the ribbon
cannot be installed instead of looking anywhere else.
"""
import hashlib
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import main as main_module
from main import Api

COMBINED = "AciesRibbon.bundle"


def ribbon_zip(tag):
    files = {"PackageContents.xml": '<ApplicationPackage Name="AciesRibbon" />',
             "commands.json": "{}", "version.txt": tag,
             "Contents/lisp/AciesRibbon.AutoLispCommands.lsp": "lisp"}
    for fw in ("net48", "net8.0-windows"):
        for module in ("AciesRibbon", "AciesRibbon.Tools", "AciesRibbon.PublishWorker",
                       "AutoCADCommands.GeneralCommands", "AutoCADCommands.Loader",
                       "AutoCADCommands.CleanCADCommands", "AutoCADCommands.LFSCommands"):
            files[f"Contents/{fw}/{module}.dll"] = "dll"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(f"{COMBINED}/{name}", text)
    return buffer.getvalue()


class RibbonServerInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="acies-ribbon-server-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.server = root / "server" / "_acies-scheduler"
        self.plugins = root / "ApplicationPlugins"
        self.plugins.mkdir()

        self.tag = "v9.8.7"
        self.file = f"AciesRibbon-{self.tag}.zip"
        self.package = ribbon_zip(self.tag)
        for patcher in (
            patch.dict(os.environ, {"ACIES_UPDATE_SERVER_DIR": str(self.server)}),
            patch.object(main_module, "OFFICE_RIBBON_TAG", self.tag),
            patch.object(main_module, "OFFICE_RIBBON_FILE", self.file),
            patch.object(main_module, "OFFICE_RIBBON_SHA256", hashlib.sha256(self.package).hexdigest()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("ACIES_SERVER_PAYLOAD_DIR", None)
        network = patch.object(main_module.requests, "get")
        self.network = network.start()
        self.addCleanup(network.stop)

        self.api = Api.__new__(Api)
        self.api.app_plugins_folder = str(self.plugins)
        self.api._is_autocad_running = lambda: False

    def publish(self, data=None):
        self.server.mkdir(parents=True, exist_ok=True)
        (self.server / self.file).write_bytes(self.package if data is None else data)

    def ribbon_status(self):
        result = self.api.get_bundle_statuses()
        self.assertEqual("success", result["status"])
        return result, next(item for item in result["data"] if item["bundle_name"] == COMBINED)

    def test_the_ribbon_is_offered_from_the_server_folder(self):
        self.publish()
        result, ribbon = self.ribbon_status()

        self.assertEqual("not_installed", ribbon["state"])
        self.assertEqual(self.tag, ribbon["remote_version"])
        self.assertEqual({"name": self.file}, ribbon["asset"])
        self.assertNotIn("notice", result)
        self.network.assert_not_called()

    def test_the_launcher_payload_folder_is_used_when_no_override_is_set(self):
        self.publish()
        with patch.dict(os.environ, {"ACIES_SERVER_PAYLOAD_DIR": str(self.server)}):
            os.environ.pop("ACIES_UPDATE_SERVER_DIR")
            _result, ribbon = self.ribbon_status()
        self.assertEqual("not_installed", ribbon["state"])

    def test_the_default_server_folder_is_the_app_update_folder(self):
        os.environ.pop("ACIES_UPDATE_SERVER_DIR")
        self.assertEqual(
            Path(main_module.APP_UPDATE_SERVER_DIR) / self.file,
            main_module._office_ribbon_archive(),
        )

    def test_an_unreachable_server_explains_itself_and_never_tries_github(self):
        result, ribbon = self.ribbon_status()

        self.assertEqual("not_published", ribbon["state"])
        self.assertIsNone(ribbon["asset"])
        self.assertIn("could not be reached", result["notice"])
        self.assertIn("office network", result["notice"])
        self.network.assert_not_called()

    def test_a_reachable_server_without_the_ribbon_says_it_was_not_copied(self):
        self.server.mkdir(parents=True)
        result, _ribbon = self.ribbon_status()
        self.assertIn("has not been copied", result["notice"])

    def test_install_reads_the_server_archive_and_ignores_any_url_from_the_page(self):
        self.publish()
        result = self.api.install_single_bundle(
            {"name": self.file, "browser_download_url": "https://evil.example/ribbon.zip"})

        self.assertEqual("success", result["status"], result.get("message"))
        self.assertEqual(self.tag, (self.plugins / COMBINED / "version.txt").read_text())
        self.network.assert_not_called()

    def test_install_refuses_a_server_copy_that_fails_the_checksum(self):
        self.publish(b"not the pinned ribbon")
        result = self.api.install_single_bundle({"name": self.file})

        self.assertEqual("error", result["status"])
        self.assertIn("checksum", result["message"])
        self.assertFalse((self.plugins / COMBINED).exists())

    def test_install_refuses_anything_but_the_pinned_ribbon_archive(self):
        self.publish()
        result = self.api.install_single_bundle({"name": "AciesRibbon-v0.0.1.zip"})

        self.assertEqual("error", result["status"])
        self.assertFalse((self.plugins / COMBINED).exists())

    def test_install_off_the_office_network_says_to_connect(self):
        result = self.api.install_single_bundle({"name": self.file})

        self.assertEqual("error", result["status"])
        self.assertIn("office network", result["message"])
        self.network.assert_not_called()


if __name__ == "__main__":
    unittest.main()
