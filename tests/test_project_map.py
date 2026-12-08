"""Verify project-map folders and how the desktop app uses them."""

import json
import os
import tempfile
import unittest

import main as main_module
import project_map


class ProjectMapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="acies-project-map-")
        self.addCleanup(self.temp.cleanup)
        self.root = os.path.join(self.temp.name, "P", "Client", "2026", "261739 Midway Commerce Center")
        for folder in ("Arch", "BGD", "Electrical", "E-Sheets", "Xrefs"):
            os.makedirs(os.path.join(self.root, folder))

    def _write_map(self, folders):
        os.makedirs(os.path.join(self.root, ".acies"), exist_ok=True)
        with open(os.path.join(self.root, ".acies", "project-map.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "projectNumber": "261739", "folders": folders}, handle)

    def test_reads_relative_absolute_and_plain_entries(self):
        outside = os.path.join(self.temp.name, "Shared Backgrounds")
        os.makedirs(outside)
        self._write_map({
            "xrefs": {"path": "BGD", "by": "jsmith", "utc": "2026-12-03T18:00:00Z"},
            "Electrical": "E-Sheets",
            "arch": {"path": outside},
            "pdf": {"path": "."},
        })
        self.assertEqual(os.path.join(self.root, "BGD"), project_map.read_project_map_folder(self.root, "xrefs"))
        self.assertEqual(os.path.join(self.root, "E-Sheets"), project_map.read_project_map_folder(self.root, "electrical"))
        self.assertEqual(outside, project_map.read_project_map_folder(self.root, "arch"))
        self.assertEqual(os.path.normpath(self.root), project_map.read_project_map_folder(self.root, "pdf"))

    def test_ignores_missing_folders_maps_and_roles(self):
        self.assertEqual("", project_map.read_project_map_folder(self.root, "xrefs"))
        self._write_map({"xrefs": {"path": "Gone"}})
        self.assertEqual("", project_map.read_project_map_folder(self.root, "xrefs"))
        self.assertEqual("", project_map.read_project_map_folder(self.root, "mechanical"))
        self.assertEqual("", project_map.read_project_map_folder("", "xrefs"))

    def test_desktop_folder_lookups_use_confirmed_folders(self):
        self._write_map({"xrefs": {"path": "BGD"}, "electrical": {"path": "E-Sheets"}})
        api = main_module.Api.__new__(main_module.Api)

        resolution = api._resolve_workroom_discipline_folder(self.root, "Electrical")
        self.assertEqual(os.path.join(self.root, "E-Sheets"), resolution["resolved_folder"])
        self.assertEqual("project_map_confirmed", resolution["mode"])
        self.assertEqual(os.path.join(self.root, "BGD"), api._resolve_project_xrefs_folder(self.root))

    def test_desktop_folder_lookups_are_unchanged_without_a_map(self):
        api = main_module.Api.__new__(main_module.Api)
        resolution = api._resolve_workroom_discipline_folder(self.root, "Electrical")
        self.assertEqual(os.path.join(self.root, "Electrical"), resolution["resolved_folder"])
        self.assertNotEqual("project_map_confirmed", resolution["mode"])
        self.assertEqual(os.path.join(self.root, "Xrefs"), api._resolve_project_xrefs_folder(self.root))


if __name__ == "__main__":
    unittest.main()
