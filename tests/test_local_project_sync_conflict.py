import os
import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import json
import tempfile
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

# Stubs for GUI libraries in main.py
import sys
import types

def _ensure_stubs():
    # google.genai
    try:
        from google import genai as _genai
        from google.genai import types as _types
    except Exception:
        google_module = types.ModuleType("google")
        google_module.__path__ = []
        sys.modules["google"] = google_module
        genai_module = types.ModuleType("google.genai")
        genai_types_module = types.ModuleType("google.genai.types")
        genai_module.types = genai_types_module
        google_module.genai = genai_module
        sys.modules["google.genai"] = genai_module
        sys.modules["google.genai.types"] = genai_types_module

    # webview
    try:
        import webview
    except Exception:
        webview_module = types.ModuleType("webview")
        webview_module.windows = []
        webview_module.create_window = lambda *args, **kwargs: None
        webview_module.start = lambda *args, **kwargs: None
        sys.modules["webview"] = webview_module

    # dotenv
    try:
        from dotenv import load_dotenv
    except Exception:
        dotenv_module = types.ModuleType("dotenv")
        dotenv_module.load_dotenv = lambda *args, **kwargs: False
        sys.modules["dotenv"] = dotenv_module

    # requests
    try:
        import requests
    except Exception:
        requests_module = types.ModuleType("requests")
        requests_module.get = lambda *args, **kwargs: None
        requests_module.post = lambda *args, **kwargs: None
        sys.modules["requests"] = requests_module

    # pydantic
    try:
        from pydantic import BaseModel, Field
    except Exception:
        pydantic_module = types.ModuleType("pydantic")
        class BaseModel: pass
        def Field(*args, **kwargs):
            return args[0] if args else kwargs.get("default")
        pydantic_module.BaseModel = BaseModel
        pydantic_module.Field = Field
        sys.modules["pydantic"] = pydantic_module

_ensure_stubs()

import main
from main import Api

class LocalProjectSyncConflictTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.local_dir = os.path.join(self.temp_dir, "local")
        self.server_dir = os.path.join(self.temp_dir, "server")
        os.makedirs(self.local_dir)
        os.makedirs(self.server_dir)
        
        self.temp_metadata_file = os.path.join(self.temp_dir, "sync_metadata.json")
        self.patcher = patch("main.SYNC_METADATA_FILE", self.temp_metadata_file)
        self.patcher.start()
        
        self.api = Api.__new__(Api)
        self.api.get_user_settings = MagicMock(return_value={})
        
    def tearDown(self):
        self.patcher.stop()
        shutil.rmtree(self.temp_dir)

    def test_sync_initial_files_and_detect_conflict(self):
        # Create a file on server
        test_file = "Electrical/test.txt"
        local_test_file = os.path.join(self.local_dir, test_file)
        server_test_file = os.path.join(self.server_dir, test_file)
        os.makedirs(os.path.dirname(server_test_file), exist_ok=True)
        
        with open(server_test_file, "w") as f:
            f.write("server version")
            
        # Copy to local
        res = self.api._apply_local_project_manager_direction(
            self.local_dir, self.server_dir, [test_file], direction="to_local"
        )
        self.assertEqual(res["status"], "success")
        self.assertTrue(os.path.exists(local_test_file))
        
        # Verify metadata is written
        self.assertTrue(os.path.exists(self.temp_metadata_file))
        
        # Modify both local and server to introduce conflict
        future_time = os.path.getmtime(local_test_file) + 10.0
        with open(local_test_file, "w") as f:
            f.write("local modification")
        os.utime(local_test_file, (future_time, future_time))

        with open(server_test_file, "w") as f:
            f.write("server modification")
        os.utime(server_test_file, (future_time, future_time))
            
        # Run compare
        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        conflict_candidates = comparison.get("conflictCandidates", [])
        self.assertEqual(len(conflict_candidates), 1)
        self.assertEqual(os.path.normpath(conflict_candidates[0]["relativePath"]), os.path.normpath(test_file))
        
        # Resolve conflict - keeping local
        res_resolve = self.api.resolve_local_project_manager_conflict(
            self.local_dir, self.server_dir, test_file, "keep_local"
        )
        self.assertEqual(res_resolve["status"], "success")
        
        # Verify server is updated to local version
        with open(server_test_file, "r") as f:
            self.assertEqual(f.read(), "local modification")
            
        # Verification: run compare again. Conflict should be gone and files should be equal.
        comparison2 = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        self.assertEqual(len(comparison2.get("conflictCandidates", [])), 0)
        self.assertEqual(len(comparison2.get("equalFiles", [])), 1)

    def test_sync_deletion_propagation(self):
        # Create a file, sync to local
        test_file = "Electrical/delete_me.txt"
        local_test_file = os.path.join(self.local_dir, test_file)
        server_test_file = os.path.join(self.server_dir, test_file)
        os.makedirs(os.path.dirname(server_test_file), exist_ok=True)
        
        with open(server_test_file, "w") as f:
            f.write("content")
            
        self.api._apply_local_project_manager_direction(
            self.local_dir, self.server_dir, [test_file], direction="to_local"
        )
        
        # Delete local file
        os.remove(local_test_file)
        
        # Compare project files
        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        self.assertEqual(comparison["status"], "success")
        
        # We expect a delete candidate
        local_to_server = comparison.get("localToServerCandidates", [])
        delete_candidates = [x for x in local_to_server if x.get("reason") == "local_deleted"]
        self.assertEqual(len(delete_candidates), 1)
        self.assertEqual(os.path.normpath(delete_candidates[0]["relativePath"]), os.path.normpath(test_file))
        
        # Sync deletion to server
        res_sync = self.api._apply_local_project_manager_direction(
            self.local_dir, self.server_dir, [test_file], direction="to_server"
        )
        self.assertEqual(res_sync["status"], "success")
        
        # Verify server file is deleted
        self.assertFalse(os.path.exists(server_test_file))

    def _write(self, root, rel_path, content, mtime=None):
        full_path = os.path.join(root, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w") as f:
            f.write(content)
        if mtime is not None:
            os.utime(full_path, (mtime, mtime))
        return full_path

    def _copy_to_local(self, rel_path):
        result = self.api._apply_local_project_manager_direction(
            self.local_dir, self.server_dir, [rel_path], direction="to_local"
        )
        self.assertEqual("success", result["status"])
        return os.path.join(self.local_dir, rel_path)

    def _candidates(self, comparison, key):
        return {
            os.path.normpath(entry["relativePath"]): entry
            for entry in comparison.get(key, [])
        }

    def test_additive_only_folders_never_offer_deletions(self):
        rel_path = os.path.join("Reports", "notes.txt")
        self._write(self.server_dir, rel_path, "notes")
        os.remove(self._copy_to_local(rel_path))

        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)

        self.assertNotIn(rel_path, self._candidates(comparison, "localToServerCandidates"))
        restore = self._candidates(comparison, "serverToLocalCandidates")[rel_path]
        self.assertEqual("Deleted locally", restore["directionLabel"])
        self.assertFalse(restore["selectedByDefault"])

    def test_managed_deletions_are_never_preselected(self):
        rel_path = os.path.join("Electrical", "E01.00.dwg")
        self._write(self.server_dir, rel_path, "sheet")
        os.remove(self._copy_to_local(rel_path))

        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)

        deletion = self._candidates(comparison, "localToServerCandidates")[rel_path]
        self.assertEqual("deleted", deletion["changeType"])
        self.assertFalse(deletion["selectedByDefault"])

    def test_file_deleted_on_server_is_not_reuploaded_by_default(self):
        rel_path = os.path.join("Electrical", "old-sheet.dwg")
        server_file = self._write(self.server_dir, rel_path, "obsolete")
        self._copy_to_local(rel_path)
        os.remove(server_file)

        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)

        upload = self._candidates(comparison, "localToServerCandidates")[rel_path]
        self.assertEqual("Deleted on server", upload["directionLabel"])
        self.assertFalse(upload["selectedByDefault"])

    def test_no_deletions_are_offered_when_a_scan_is_incomplete(self):
        rel_path = os.path.join("Electrical", "E02.00.dwg")
        self._write(self.server_dir, rel_path, "lighting")
        os.remove(self._copy_to_local(rel_path))
        real_scan = self.api._scan_copy_project_files

        def scan_with_local_error(root, **kwargs):
            result = real_scan(root, **kwargs)
            if os.path.normpath(root) == os.path.normpath(self.local_dir):
                result = dict(result, scanErrors=[{"relativePath": "Electrical", "path": root, "error": "denied"}])
            return result

        with patch.object(self.api, "_scan_copy_project_files", side_effect=scan_with_local_error):
            comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)

        reasons = [entry["reason"] for entry in comparison["localToServerCandidates"]]
        self.assertNotIn("local_deleted", reasons)

    def test_the_side_that_changed_wins_even_with_an_older_timestamp(self):
        rel_path = os.path.join("Electrical", "panel.xlsx")
        self._write(self.server_dir, rel_path, "v1", mtime=2_000_000_000)
        local_file = self._copy_to_local(rel_path)
        # Restore an older local version: its timestamp is older than the server's.
        self._write(self.local_dir, rel_path, "older restore", mtime=1_900_000_000)

        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)

        self.assertIn(rel_path, self._candidates(comparison, "localToServerCandidates"))
        self.assertNotIn(rel_path, self._candidates(comparison, "serverToLocalCandidates"))
        self.assertTrue(os.path.exists(local_file))

    def test_projects_copied_before_baselines_existed_still_detect_conflicts(self):
        rel_path = os.path.join("Electrical", "E03.00.dwg")
        self._write(self.server_dir, rel_path, "same", mtime=2_000_000_000)
        self._write(self.local_dir, rel_path, "same", mtime=2_000_000_000)
        self.assertFalse(os.path.exists(self.temp_metadata_file))

        first = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        self.assertEqual(1, len(first["equalFiles"]))
        self.assertTrue(os.path.exists(self.temp_metadata_file))

        self._write(self.local_dir, rel_path, "local edit", mtime=2_000_000_600)
        self._write(self.server_dir, rel_path, "server edit!", mtime=2_000_000_300)
        second = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)

        self.assertEqual([rel_path], [os.path.normpath(c["relativePath"]) for c in second["conflictCandidates"]])
        self.assertNotIn(rel_path, self._candidates(second, "localToServerCandidates"))

    def test_same_timestamp_with_different_sizes_is_a_conflict_without_a_baseline(self):
        rel_path = os.path.join("Electrical", "E04.00.dwg")
        self._write(self.server_dir, rel_path, "server copy", mtime=2_000_000_000)
        self._write(self.local_dir, rel_path, "a different local copy", mtime=2_000_000_002)

        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)

        self.assertEqual(1, comparison["conflictCandidateCount"])
        self.assertEqual([], comparison["equalFiles"])

    def test_keep_server_resolution_replaces_the_local_copy_after_backing_it_up(self):
        rel_path = os.path.join("Electrical", "E05.00.dwg")
        server_file = self._write(self.server_dir, rel_path, "base", mtime=2_000_000_000)
        local_file = self._copy_to_local(rel_path)
        self._write(self.local_dir, rel_path, "local edit", mtime=2_000_000_600)
        self._write(self.server_dir, rel_path, "server edit!", mtime=2_000_000_300)
        documents_root = os.path.join(self.temp_dir, "Documents")

        with patch.object(main, "_get_windows_documents_dir", return_value=documents_root):
            result = self.api.resolve_local_project_manager_conflict(
                self.local_dir, self.server_dir, rel_path, "keep_server"
            )

        self.assertEqual("success", result["status"])
        with open(local_file) as f:
            self.assertEqual("server edit!", f.read())
        self.assertTrue(result["backupPath"].startswith(documents_root))
        with open(os.path.join(result["backupPath"], rel_path)) as f:
            self.assertEqual("local edit", f.read())
        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        self.assertEqual(0, comparison["conflictCandidateCount"])
        self.assertTrue(os.path.exists(server_file))

    def test_conflict_resolution_rejects_paths_outside_the_project(self):
        result = self.api.resolve_local_project_manager_conflict(
            self.local_dir, self.server_dir, os.path.join("..", "outside.txt"), "keep_local"
        )
        self.assertEqual("error", result["status"])

    def test_conflict_only_comparison_reports_conflict_summary(self):
        rel_path = os.path.join("Electrical", "E06.00.dwg")
        self._write(self.server_dir, rel_path, "base", mtime=2_000_000_000)
        self._copy_to_local(rel_path)
        self._write(self.local_dir, rel_path, "local edit", mtime=2_000_000_600)
        self._write(self.server_dir, rel_path, "server edit!", mtime=2_000_000_300)

        result = self.api.compare_project_timestamps(self.local_dir, self.server_dir)

        self.assertEqual("success", result["status"])
        self.assertEqual("conflict", result["summary"])
        self.assertEqual("resolve-conflicts", result["recommendation"])
        self.assertEqual(1, result["conflictCandidateCount"])

    def test_atomic_copy_preserves_destination_and_cleans_temp_on_failure(self):
        rel_path = os.path.join("Electrical", "E07.00.dwg")
        server_file = self._write(self.server_dir, rel_path, "original server content")
        local_file = self._write(self.local_dir, rel_path, "new local content")

        def fail_mid_copy(src, dst):
            with open(dst, "w") as handle:
                handle.write("partial")
            raise OSError("simulated network drop")

        with patch("main.shutil.copy2", side_effect=fail_mid_copy):
            with self.assertRaises(OSError):
                self.api._copy_local_project_manager_file(local_file, server_file)

        with open(server_file) as handle:
            self.assertEqual("original server content", handle.read())
        leftover_tmps = [
            name for name in os.listdir(os.path.dirname(server_file))
            if name.endswith(".acies_tmp")
        ]
        self.assertEqual([], leftover_tmps)

    def test_autocad_dwl_lock_blocks_overwrite_and_reports_owner(self):
        locked_rel = os.path.join("Electrical", "E08.00.dwg")
        unlocked_rel = os.path.join("Electrical", "E09.00.dwg")
        self._write(self.server_dir, locked_rel, "server v1", mtime=2_000_000_000)
        self._write(self.server_dir, unlocked_rel, "server v1", mtime=2_000_000_000)
        self._copy_to_local(locked_rel)
        self._copy_to_local(unlocked_rel)

        self._write(self.local_dir, locked_rel, "local v2", mtime=2_000_000_600)
        self._write(self.local_dir, unlocked_rel, "local v2", mtime=2_000_000_600)
        self._write(self.server_dir, os.path.join("Electrical", "E08.00.dwl"), "jsmith\nCAD-WS01\n")

        result = self.api._apply_local_project_manager_direction(
            self.local_dir, self.server_dir, [locked_rel, unlocked_rel], direction="to_server"
        )

        self.assertEqual("success", result["status"])
        self.assertEqual(1, result["copiedFileCount"])
        self.assertEqual(1, result["blockedEntryCount"])
        blocked = result["blockedEntries"][0]
        self.assertEqual("file_locked", blocked["reason"])
        self.assertIn("jsmith", blocked["error"])
        self.assertIn("CAD-WS01", blocked["error"])
        with open(os.path.join(self.server_dir, locked_rel)) as handle:
            self.assertEqual("server v1", handle.read())
        with open(os.path.join(self.server_dir, unlocked_rel)) as handle:
            self.assertEqual("local v2", handle.read())

    def test_office_lock_blocks_overwrite_and_conflict_resolution(self):
        rel_path = os.path.join("Electrical", "PanelSchedule.xlsx")
        self._write(self.server_dir, rel_path, "v1", mtime=2_000_000_000)
        self._copy_to_local(rel_path)
        self._write(self.local_dir, rel_path, "local edit", mtime=2_000_000_600)
        self._write(self.server_dir, rel_path, "server edit!", mtime=2_000_000_300)
        self._write(self.server_dir, os.path.join("Electrical", "~$PanelSchedule.xlsx"), "lock")

        res = self.api.resolve_local_project_manager_conflict(
            self.local_dir, self.server_dir, rel_path, "keep_local"
        )
        self.assertEqual("error", res["status"])
        self.assertEqual("file_locked", res["code"])
        self.assertIn("Microsoft Office", res["message"])

    def test_apply_evaluates_selected_paths_without_full_tree_scan(self):
        rel_path = os.path.join("Electrical", "E10.00.dwg")
        self._write(self.server_dir, rel_path, "v1", mtime=2_000_000_000)
        self._copy_to_local(rel_path)
        self._write(self.local_dir, rel_path, "v2", mtime=2_000_000_600)

        with patch.object(self.api, "_scan_copy_project_files", side_effect=AssertionError("should not full-scan")):
            result = self.api._apply_local_project_manager_direction(
                self.local_dir, self.server_dir, [rel_path], direction="to_server"
            )

        self.assertEqual("success", result["status"])
        self.assertEqual(1, result["copiedFileCount"])

    def test_apply_does_not_treat_an_unreadable_local_file_as_deleted(self):
        rel_path = os.path.join("Electrical", "unreadable.dwg")
        server_file = self._write(self.server_dir, rel_path, "server copy")
        self._copy_to_local(rel_path)
        local_file = self.api._to_windows_extended_path(os.path.join(self.local_dir, rel_path))
        original_lstat = os.lstat

        def deny_local_read(path, *args, **kwargs):
            if path == local_file:
                raise PermissionError("simulated access denied")
            return original_lstat(path, *args, **kwargs)

        with patch("main.os.lstat", side_effect=deny_local_read):
            result = self.api.apply_local_project_manager_sync(
                self.local_dir, self.server_dir, [rel_path], selected_deletion_relative_paths=[rel_path]
            )

        self.assertEqual(0, result["deletedFileCount"])
        self.assertEqual("scan_error", result["blockedEntries"][0]["reason"])
        self.assertTrue(os.path.isfile(server_file))

    def test_public_apply_requires_a_reviewed_deletion_when_the_selection_changes(self):
        rel_path = os.path.join("Electrical", "disappeared.dwg")
        server_file = self._write(self.server_dir, rel_path, "server copy")
        self._copy_to_local(rel_path)
        os.unlink(os.path.join(self.local_dir, rel_path))

        result = self.api.apply_local_project_manager_sync(
            self.local_dir, self.server_dir, [rel_path], selected_deletion_relative_paths=[]
        )

        self.assertEqual(0, result["deletedFileCount"])
        self.assertEqual("selection_changed", result["blockedEntries"][0]["reason"])
        self.assertTrue(os.path.isfile(server_file))

        result = self.api.apply_local_project_manager_sync(
            self.local_dir, self.server_dir, [rel_path], selected_deletion_relative_paths=[rel_path]
        )

        self.assertEqual(1, result["deletedFileCount"])
        self.assertTrue(result["backupCreated"])
        self.assertFalse(os.path.exists(server_file))
    def test_keep_both_conflict_resolution_preserves_both_versions_and_clears_conflict(self):
        rel_path = os.path.join("Electrical", "E11.00.dwg")
        self._write(self.server_dir, rel_path, "base", mtime=2_000_000_000)
        self._copy_to_local(rel_path)
        self._write(self.local_dir, rel_path, "local edit", mtime=2_000_000_600)
        self._write(self.server_dir, rel_path, "server edit!", mtime=2_000_000_300)
        documents_root = os.path.join(self.temp_dir, "Documents")

        with patch.object(main, "_get_windows_documents_dir", return_value=documents_root):
            res = self.api.resolve_local_project_manager_conflict(
                self.local_dir, self.server_dir, rel_path, "keep_both"
            )

        self.assertEqual("success", res["status"])
        self.assertEqual("keep_both", res["strategy"])
        copy_rel = res["conflictCopyRelativePath"]
        self.assertIn("Local Copy", copy_rel)
        with open(os.path.join(self.local_dir, rel_path)) as f:
            self.assertEqual("server edit!", f.read())
        with open(os.path.join(self.local_dir, copy_rel)) as f:
            self.assertEqual("local edit", f.read())
        with open(os.path.join(self.server_dir, copy_rel)) as f:
            self.assertEqual("local edit", f.read())

        after = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        self.assertEqual(0, after["conflictCandidateCount"])
        self.assertEqual([], after["localToServerCandidates"])
        self.assertEqual([], after["serverToLocalCandidates"])

    def test_batch_resolution_preserves_every_replaced_copy_in_one_backup(self):
        paths = [os.path.join("Electrical", f"batch-{i}.dwg") for i in range(7)]
        for path in paths:
            self._write(self.local_dir, path, "local revision", mtime=2_000_000_000)
            self._write(self.server_dir, path, "server copy", mtime=2_000_000_000)
        self._write(self.server_dir, os.path.splitext(paths[-1])[0] + ".dwl", "designer")

        result = self.api.resolve_local_project_manager_conflicts(
            self.local_dir, self.server_dir, paths, "keep_local"
        )

        self.assertEqual("success", result["status"])
        self.assertEqual(6, len(result["resolvedFiles"]))
        self.assertEqual("file_locked", result["failedFiles"][0]["code"])
        backup = Path(result["backupPath"])
        self.assertEqual(1, len(list(backup.parent.iterdir())))
        for path in paths[:-1]:
            self.assertEqual("server copy", (backup / path).read_text())
            self.assertEqual("local revision", (Path(self.server_dir) / path).read_text())
        self.assertEqual("server copy", (Path(self.server_dir) / paths[-1]).read_text())

    def test_keep_both_preserves_originals_if_the_server_copy_name_is_claimed(self):
        path = os.path.join("Electrical", "collision.dwg")
        copy_path = os.path.join("Electrical", "collision (Local Copy).dwg")
        local = self._write(self.local_dir, path, "local revision", mtime=2_000_000_000)
        server = self._write(self.server_dir, path, "server copy", mtime=2_000_000_000)

        def claim_server_copy_name(*args):
            self._write(self.server_dir, copy_path, "another user's file")
            return copy_path

        with (
            patch.object(main, "_get_windows_documents_dir", return_value=self.temp_dir),
            patch.object(
                self.api, "_reserve_local_project_manager_conflict_copy_relative_path",
                side_effect=claim_server_copy_name,
            ),
        ):
            result = self.api.resolve_local_project_manager_conflict(
                self.local_dir, self.server_dir, path, "keep_both"
            )

        self.assertEqual("error", result["status"])
        self.assertEqual("local revision", Path(local).read_text())
        self.assertEqual("server copy", Path(server).read_text())
        self.assertEqual("another user's file", (Path(self.server_dir) / copy_path).read_text())
        self.assertFalse((Path(self.local_dir) / copy_path).exists())

    def test_apply_emits_live_per_file_progress_when_activity_id_is_provided(self):
        rel_a = os.path.join("Electrical", "E12.00.dwg")
        rel_b = os.path.join("Electrical", "E13.00.dwg")
        self._write(self.local_dir, rel_a, "local a")
        self._write(self.local_dir, rel_b, "local b")
        events = []

        def fake_notify(tool_id, message, activity_id=None, **payload):
            events.append((tool_id, message, activity_id, payload.get("progress")))

        with patch.object(self.api, "_notify_tool_status", side_effect=fake_notify):
            res = self.api._apply_local_project_manager_direction(
                self.local_dir,
                self.server_dir,
                [rel_a, rel_b],
                launch_context={"activityId": "act_test_1"},
                direction="to_server",
            )

        self.assertEqual("success", res["status"])
        self.assertEqual(2, len(events))
        self.assertEqual("toolCopyProjectLocally", events[0][0])
        self.assertEqual("act_test_1", events[0][2])
        self.assertIn("(1/2): E12.00.dwg", events[0][1])
        self.assertIn("(2/2): E13.00.dwg", events[1][1])
        self.assertLess(events[0][3], events[1][3])



    def test_copy_project_locally_excludes_lock_and_junk_files_and_records_baselines_directly(self):
        project_name = "Exclude Test Project"
        server_project = os.path.join(self.temp_dir, "ServerExclude", project_name)
        documents_root = os.path.join(self.temp_dir, "DocsExclude")
        self._write(server_project, os.path.join("Electrical", "E01.dwg"), "dwg-data", mtime=2_000_000_000)
        self._write(server_project, os.path.join("Electrical", "E01.dwl"), "alex\nWS-01\n", mtime=2_000_000_000)
        self._write(server_project, os.path.join("Electrical", "E01.bak"), "bak-data", mtime=2_000_000_000)
        self._write(server_project, os.path.join("Electrical", "~$Schedule.xlsx"), "lock", mtime=2_000_000_000)
        self._write(server_project, os.path.join("Electrical", "plot.log"), "log", mtime=2_000_000_000)
        self._write(server_project, os.path.join("Photos", "IMG_001.jpg"), "photo", mtime=2_000_000_000)

        with patch.object(main, "_get_windows_documents_dir", return_value=documents_root), \
             patch.object(self.api, "_compare_local_project_manager_files") as mock_compare:
            result = self.api.copy_project_locally(
                server_project_path=server_project,
                selected_folder_names=["Electrical"],
            )

        self.assertEqual("success", result["status"])
        mock_compare.assert_not_called()
        local_electrical = os.path.join(result["localProjectPath"], "Electrical")
        self.assertTrue(os.path.isfile(os.path.join(local_electrical, "E01.dwg")))
        self.assertFalse(os.path.exists(os.path.join(local_electrical, "E01.dwl")))
        self.assertFalse(os.path.exists(os.path.join(local_electrical, "E01.bak")))
        self.assertFalse(os.path.exists(os.path.join(local_electrical, "~$Schedule.xlsx")))
        self.assertFalse(os.path.exists(os.path.join(local_electrical, "plot.log")))
        baselines = main._get_sync_baseline_files(result["localProjectPath"], server_project)
        self.assertIn(main._normalize_sync_metadata_file_key(os.path.join("Electrical", "E01.dwg")), baselines)

    def test_pull_candidates_in_uncopied_folders_are_not_preselected(self):
        self._write(self.local_dir, os.path.join("Electrical", "E01.dwg"), "same", mtime=2_000_000_000)
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "same", mtime=2_000_000_000)
        self._write(self.server_dir, os.path.join("Electrical", "E02.dwg"), "new-e", mtime=2_000_000_100)
        self._write(self.server_dir, os.path.join("Photos", "IMG_001.jpg"), "photo", mtime=2_000_000_100)

        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        by_path = {
            os.path.normpath(entry["relativePath"]): entry
            for entry in comparison["serverToLocalCandidates"]
        }

        e02 = by_path[os.path.join("Electrical", "E02.dwg")]
        photo = by_path[os.path.join("Photos", "IMG_001.jpg")]
        self.assertTrue(e02["selectedByDefault"])
        self.assertEqual("Missing locally", e02["directionLabel"])
        self.assertFalse(photo["selectedByDefault"])
        self.assertEqual("Folder not copied locally", photo["directionLabel"])

    def test_preview_surfaces_lock_warning_and_unselects_locked_destination(self):
        rel_path = os.path.join("Electrical", "E09.dwg")
        self._write(self.server_dir, rel_path, "server-old", mtime=2_000_000_000)
        self._write(self.server_dir, os.path.join("Electrical", "E09.dwl"), "alex\nCAD-02\n", mtime=2_000_000_000)
        self._write(self.local_dir, rel_path, "local-newer-edit", mtime=2_000_000_100)

        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        candidates = comparison["localToServerCandidates"]
        self.assertEqual(1, len(candidates))
        self.assertIn("alex", candidates[0]["lockWarning"])
        self.assertFalse(candidates[0]["selectedByDefault"])

    def test_quick_edit_after_10_seconds_without_baseline_wins_instead_of_conflict(self):
        rel_path = os.path.join("Electrical", "E10.dwg")
        self._write(self.server_dir, rel_path, "server-base", mtime=2_000_000_000)
        self._write(self.local_dir, rel_path, "local-quick-edit", mtime=2_000_000_010)

        comparison = self.api._compare_local_project_manager_files(self.local_dir, self.server_dir)
        self.assertEqual(0, comparison["conflictCandidateCount"])
        self.assertIn(rel_path, self._candidates(comparison, "localToServerCandidates"))

    @unittest.skipUnless(os.name == "nt", "Windows share locks only")
    def test_pdf_held_open_without_sharing_is_reported_as_locked(self):
        import ctypes
        from ctypes import wintypes

        rel_path = os.path.join("Electrical", "Cutsheet.pdf")
        self._write(self.server_dir, rel_path, "%PDF-1.7", mtime=2_000_000_000)
        pdf_path = os.path.join(self.server_dir, rel_path)
        self.assertEqual("", self.api._detect_local_project_manager_file_lock(pdf_path))

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        # Open it the way a PDF viewer does: read access, no sharing.
        holder = kernel32.CreateFileW(pdf_path, 0x80000000, 0, None, 3, 0x80, None)
        self.assertNotIn(holder, (None, ctypes.c_void_p(-1).value))
        try:
            self.assertEqual(
                "PDF is currently open in another application.",
                self.api._detect_local_project_manager_file_lock(pdf_path),
            )
        finally:
            kernel32.CloseHandle(holder)

        self.assertEqual("", self.api._detect_local_project_manager_file_lock(pdf_path))


class LocalProjectManagerComparisonScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.local_dir = os.path.join(self.temp_dir, "local")
        self.server_dir = os.path.join(self.temp_dir, "server")
        os.makedirs(self.local_dir)
        os.makedirs(self.server_dir)
        # Comparisons record sync baselines; keep them out of the real app data.
        self.patcher = patch("main.SYNC_METADATA_FILE", os.path.join(self.temp_dir, "sync_metadata.json"))
        self.patcher.start()

        self.api = Api.__new__(Api)
        self.api.get_user_settings = MagicMock(return_value={})

    def tearDown(self):
        self.patcher.stop()
        shutil.rmtree(self.temp_dir)

    def _write(self, root, rel_path, content, mtime=None):
        full_path = os.path.join(root, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w") as f:
            f.write(content)
        if mtime is not None:
            os.utime(full_path, (mtime, mtime))
        return full_path

    def _compare_candidates(self):
        comparison = self.api._compare_local_project_manager_files(
            self.local_dir, self.server_dir
        )
        self.assertEqual(comparison["status"], "success")
        return comparison

    def test_newer_local_file_outside_managed_folder_is_left_alone(self):
        # "Reports" is not a discipline folder or Xrefs -> additive_only scope.
        rel_path = "Reports/notes.txt"
        server_file = self._write(self.server_dir, rel_path, "server version")
        base_mtime = os.path.getmtime(server_file)
        # Make the local copy clearly newer than the server copy.
        self._write(self.local_dir, rel_path, "local version", mtime=base_mtime + 600.0)
        os.utime(server_file, (base_mtime, base_mtime))

        comparison = self._compare_candidates()

        self.assertEqual([], comparison["localToServerCandidates"])
        self.assertEqual([], comparison["serverToLocalCandidates"])
        self.assertEqual([], comparison["conflictCandidates"])

    def test_newer_server_file_outside_managed_folder_is_left_alone(self):
        rel_path = "Photos/site.jpg"
        local_file = self._write(self.local_dir, rel_path, "local version")
        base_mtime = os.path.getmtime(local_file)
        self._write(self.server_dir, rel_path, "a newer server version", mtime=base_mtime + 600.0)

        comparison = self._compare_candidates()

        self.assertEqual([], comparison["localToServerCandidates"])
        self.assertEqual([], comparison["serverToLocalCandidates"])
        self.assertEqual([], comparison["conflictCandidates"])

    def test_files_changed_on_both_sides_outside_managed_folders_are_not_conflicts(self):
        rel_path = os.path.join("Arch", "2026-01-05 DD60", "plans.dwg")
        self._write(self.server_dir, rel_path, "base", mtime=2_000_000_000)
        self._copy_to_local_for_scope_test(rel_path)
        self._write(self.local_dir, rel_path, "local edit", mtime=2_000_000_600)
        self._write(self.server_dir, rel_path, "server edit!", mtime=2_000_000_300)

        comparison = self._compare_candidates()

        self.assertEqual(0, comparison["conflictCandidateCount"])
        self.assertEqual([], comparison["localToServerCandidates"])
        self.assertEqual([], comparison["serverToLocalCandidates"])

    def test_new_files_outside_managed_folders_are_still_offered_both_ways(self):
        local_only = os.path.join("Arch", "2026-02-01 DD90", "new-background.dwg")
        server_only = os.path.join("RFI", "RFI 004.pdf")
        self._write(self.local_dir, local_only, "from local")
        self._write(self.server_dir, server_only, "from server")

        comparison = self._compare_candidates()

        to_server = {os.path.normpath(c["relativePath"]): c for c in comparison["localToServerCandidates"]}
        to_local = {os.path.normpath(c["relativePath"]): c for c in comparison["serverToLocalCandidates"]}
        self.assertEqual("missing", to_server[local_only]["changeType"])
        self.assertEqual("missing", to_local[server_only]["changeType"])
        self.assertEqual("additive_only", to_server[local_only]["scopeType"])

    def test_newer_file_inside_managed_folder_is_still_replaced(self):
        rel_path = os.path.join("Electrical", "E01.00.dwg")
        server_file = self._write(self.server_dir, rel_path, "server version")
        base_mtime = os.path.getmtime(server_file)
        self._write(self.local_dir, rel_path, "local version", mtime=base_mtime + 600.0)

        comparison = self._compare_candidates()

        newer = {os.path.normpath(c["relativePath"]): c for c in comparison["localToServerCandidates"]}
        self.assertEqual("newer", newer[rel_path]["changeType"])
        self.assertEqual("managed", newer[rel_path]["scopeType"])

    def test_plot_logs_backups_caches_and_lock_files_are_never_compared(self):
        by_products = [
            os.path.join("Electrical", "plot.log"),
            os.path.join("Electrical", "E01.00.bak"),
            os.path.join("Electrical", "E01.00_1_1_1234.sv$"),
            os.path.join("Xrefs", "Thumbs.db"),
            os.path.join("Photos", "Report", "~$Survey Report.doc"),
            ".pdf_size_cache.json",
        ]
        for rel_path in by_products:
            server_file = self._write(self.server_dir, rel_path, "server")
            self._write(
                self.local_dir, rel_path, "newer local copy",
                mtime=os.path.getmtime(server_file) + 600.0,
            )
        # Present on one side only: must not be offered as an addition either.
        self._write(self.local_dir, os.path.join("Mechanical", "plot.log"), "local only")
        self._write(self.server_dir, os.path.join("Plumbing", "P-1.bak"), "server only")
        real_change = os.path.join("Electrical", "E01.00.dwg")
        server_file = self._write(self.server_dir, real_change, "server version")
        self._write(
            self.local_dir, real_change, "local version",
            mtime=os.path.getmtime(server_file) + 600.0,
        )

        comparison = self._compare_candidates()

        self.assertEqual(
            [real_change],
            [os.path.normpath(c["relativePath"]) for c in comparison["localToServerCandidates"]],
        )
        self.assertEqual([], comparison["serverToLocalCandidates"])
        self.assertEqual([], comparison["conflictCandidates"])

    def test_a_fresh_plot_log_alone_does_not_report_newer_local_files(self):
        rel_path = os.path.join("Electrical", "plot.log")
        server_file = self._write(self.server_dir, rel_path, "old log")
        self._write(
            self.local_dir, rel_path, "new, longer log",
            mtime=os.path.getmtime(server_file) + 600.0,
        )

        result = self.api.compare_project_timestamps(self.local_dir, self.server_dir)

        self.assertEqual("success", result["status"])
        self.assertEqual("equal", result["summary"])
        self.assertEqual(0, result["managedLocalToServerNewerCount"])

    def test_apply_never_overwrites_a_file_that_appeared_outside_managed_folders(self):
        rel_path = os.path.join("Documents", "RFI log.xlsx")
        self._write(self.server_dir, rel_path, "server log")
        local_file = os.path.join(self.local_dir, rel_path)

        def save_local_copy_during_backup(*args, **kwargs):
            # Someone saves a different copy locally after the comparison and before the copy.
            self._write(self.local_dir, rel_path, "newer local log")
            return {"status": "success", "backupCreated": False, "backupPath": "", "failedFiles": []}

        with patch.object(
            self.api,
            "_create_local_project_manager_backup",
            side_effect=save_local_copy_during_backup,
        ):
            result = self.api._apply_local_project_manager_direction(
                self.local_dir, self.server_dir, [rel_path], direction="to_local"
            )

        self.assertEqual("success", result["status"])
        self.assertEqual(0, result["copiedFileCount"])
        self.assertEqual(
            [{"relativePath": rel_path, "reason": "already_exists"}],
            [
                {"relativePath": entry["relativePath"], "reason": entry["reason"]}
                for entry in result["skippedFiles"]
            ],
        )
        with open(local_file) as f:
            self.assertEqual("newer local log", f.read())

    def _copy_to_local_for_scope_test(self, rel_path):
        result = self.api._apply_local_project_manager_direction(
            self.local_dir, self.server_dir, [rel_path], direction="to_local"
        )
        self.assertEqual("success", result["status"])


class CopyProjectSourcePathResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.api = Api.__new__(Api)
        self.api.get_user_settings = MagicMock(return_value={})

    def tearDown(self):
        shutil.rmtree(self.temp_dir)

    def test_workroom_uses_saved_path_without_six_digit_id(self):
        # A real project folder that does not follow the 6-digit-ID naming convention.
        project_dir = os.path.join(self.temp_dir, "Maple Street Renovation")
        os.makedirs(project_dir)
        launch_context = {
            "source": "workroom",
            "projectPath": project_dir,
            "rootProjectPath": project_dir,
        }

        resolution = self.api._resolve_copy_project_source_path(
            None, launch_context, {}
        )
        self.assertEqual(resolution["status"], "success")
        self.assertEqual(
            os.path.normpath(resolution["path"]), os.path.normpath(project_dir)
        )


class ProjectSyncScopeAndCancellationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.local_dir = os.path.join(self.temp_dir, "local", "260243 Sample")
        self.server_dir = os.path.join(self.temp_dir, "server", "260243 Sample")
        os.makedirs(self.local_dir)
        os.makedirs(self.server_dir)
        self.temp_metadata_file = os.path.join(self.temp_dir, "sync_metadata.json")
        self.patcher = patch("main.SYNC_METADATA_FILE", self.temp_metadata_file)
        self.patcher.start()
        self.api = Api.__new__(Api)
        self.api.get_user_settings = MagicMock(return_value={"discipline": ["Electrical"]})
        self.api._script_cancel_requests = set()
        self.api._script_processes_by_activity = {}
        self.api._clean_cancel_events_by_activity = {}
        self.api._script_cancel_lock = __import__("threading").Lock()

    def tearDown(self):
        self.patcher.stop()
        shutil.rmtree(self.temp_dir)

    def _write(self, root, rel_path, content):
        full = os.path.join(root, rel_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as handle:
            handle.write(content)
        return full

    def test_sync_scope_excludes_nested_archive_by_default_and_allows_explicit_opt_in(self):
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "active")
        self._write(self.server_dir, os.path.join("Electrical", "Archive", "old.dwg"), "archive")
        self._write(self.server_dir, os.path.join("Xrefs", "x-bg.dwg"), "xref")
        self._write(self.server_dir, os.path.join("Arch", "2026-12-10", "A101.dwg"), "arch")

        default_scope = self.api._get_default_sync_scope()
        self.assertEqual(["Electrical", "Xrefs"], default_scope["includedPaths"])
        self.assertTrue(default_scope["excludeArchiveFolders"])

        cmp_default = self.api.compare_project_timestamps(
            self.local_dir, self.server_dir, sync_scope=default_scope
        )
        self.assertEqual("success", cmp_default["status"])
        server_rels = {
            os.path.normpath(item["relativePath"])
            for item in cmp_default["serverToLocalCandidates"]
        }
        self.assertIn(os.path.normpath("Electrical/E01.dwg"), server_rels)
        self.assertIn(os.path.normpath("Xrefs/x-bg.dwg"), server_rels)
        self.assertNotIn(os.path.normpath("Electrical/Archive/old.dwg"), server_rels)
        self.assertNotIn(os.path.normpath("Arch/2026-12-10/A101.dwg"), server_rels)

        # Opting into Electrical\Archive and Arch\2026-12-10 includes only those subtrees.
        custom_scope = {
            "includedPaths": ["Electrical", "Electrical\\Archive", "Arch\\2026-12-10"],
            "excludedPaths": [],
            "excludeArchiveFolders": True,
        }
        cmp_custom = self.api.compare_project_timestamps(
            self.local_dir, self.server_dir, sync_scope=custom_scope
        )
        self.assertEqual("success", cmp_custom["status"])
        custom_rels = {
            os.path.normpath(item["relativePath"])
            for item in cmp_custom["serverToLocalCandidates"]
        }
        self.assertIn(os.path.normpath("Electrical/E01.dwg"), custom_rels)
        self.assertIn(os.path.normpath("Electrical/Archive/old.dwg"), custom_rels)
        self.assertIn(os.path.normpath("Arch/2026-12-10/A101.dwg"), custom_rels)
        self.assertNotIn(os.path.normpath("Xrefs/x-bg.dwg"), custom_rels)

    def test_copy_project_locally_with_sync_scope_skips_nested_archive(self):
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "active")
        self._write(self.server_dir, os.path.join("Electrical", "Archive", "old.dwg"), "archive")
        self._write(self.server_dir, os.path.join("Electrical", "Product Literature", "cut.pdf"), "pdf")
        self._write(self.server_dir, os.path.join("Xrefs", "x-bg.dwg"), "xref")
        docs_root = os.path.join(self.temp_dir, "Docs")
        scope = {
            "includedPaths": ["Electrical", "Xrefs"],
            "excludedPaths": ["Electrical\\Product Literature"],
            "excludeArchiveFolders": True,
        }
        with patch.object(main, "_get_windows_documents_dir", return_value=docs_root):
            res = self.api.copy_project_locally(self.server_dir, sync_scope=scope)

        self.assertEqual("success", res["status"])
        local_root = res["localProjectPath"]
        self.assertTrue(os.path.exists(os.path.join(local_root, "Electrical", "E01.dwg")))
        self.assertTrue(os.path.exists(os.path.join(local_root, "Xrefs", "x-bg.dwg")))
        self.assertFalse(os.path.exists(os.path.join(local_root, "Electrical", "Archive", "old.dwg")))
        self.assertFalse(os.path.exists(os.path.join(local_root, "Electrical", "Product Literature", "cut.pdf")))

    def test_preview_sync_folder_children_supports_nested_levels_and_archive_flag(self):
        self._write(self.server_dir, os.path.join("Electrical", "Archive", "2025", "old.dwg"), "old")
        self._write(self.server_dir, os.path.join("Electrical", "Checkset", "E01.pdf"), "pdf")
        self._write(self.server_dir, os.path.join("Xrefs", "bg.dwg"), "bg")

        scope = {
            "includedPaths": ["Electrical", "Xrefs"],
            "excludedPaths": [],
            "excludeArchiveFolders": True,
        }
        el_children = self.api.preview_sync_folder_children(
            self.server_dir, "Electrical", sync_scope=scope
        )
        self.assertEqual("success", el_children["status"])
        by_name = {item["name"]: item for item in el_children["children"]}
        self.assertEqual("excluded", by_name["Archive"]["syncState"])
        self.assertTrue(by_name["Archive"]["isArchiveFolder"])
        self.assertTrue(by_name["Archive"]["hasChildFolders"])
        self.assertEqual("included", by_name["Checkset"]["syncState"])
        self.assertFalse(by_name["Checkset"]["isArchiveFolder"])

    def test_compare_project_timestamps_respects_activity_cancellation(self):
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "active")
        self.api.cancel_activity("act-sync-cancel-1")
        result = self.api.compare_project_timestamps(
            self.local_dir,
            self.server_dir,
            sync_scope=self.api._get_default_sync_scope(),
            activity_id="act-sync-cancel-1",
        )
        self.assertEqual("cancelled", result["status"])

    def test_copy_project_locally_respects_activity_cancellation(self):
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "active")
        docs_root = os.path.join(self.temp_dir, "DocsCancel")
        self.api.cancel_activity("act-download-cancel-1")
        with patch.object(main, "_get_windows_documents_dir", return_value=docs_root):
            result = self.api.copy_project_locally(
                self.server_dir,
                launch_context={"activityId": "act-download-cancel-1"},
                sync_scope=self.api._get_default_sync_scope(),
            )
        self.assertEqual("cancelled", result["status"])

    def test_copy_project_locally_honors_explicit_non_discipline_folders_despite_context_sync_scope(self):
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "elec")
        self._write(self.server_dir, os.path.join("Mechanical", "M01.dwg"), "mech")
        self._write(self.server_dir, os.path.join("Plumbing", "P01.dwg"), "plumb")
        docs_root = os.path.join(self.temp_dir, "DocsExplicit")

        with patch.object(main, "_get_windows_documents_dir", return_value=docs_root):
            res = self.api.copy_project_locally(
                self.server_dir,
                launch_context={"syncScope": self.api._get_default_sync_scope()},
                selected_folder_names=["Mechanical", "Plumbing"],
            )

        self.assertEqual("success", res["status"])
        local_root = res["localProjectPath"]
        self.assertTrue(os.path.exists(os.path.join(local_root, "Mechanical", "M01.dwg")))
        self.assertTrue(os.path.exists(os.path.join(local_root, "Plumbing", "P01.dwg")))
        self.assertFalse(os.path.exists(os.path.join(local_root, "Electrical", "E01.dwg")))

    def test_scope_expansion_reports_missing_files_and_empty_directories_for_non_discipline_folders(self):
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "elec")
        self._write(self.local_dir, os.path.join("Electrical", "E01.dwg"), "elec")
        self._write(self.server_dir, os.path.join("Mechanical", "M01.dwg"), "mech")
        os.makedirs(os.path.join(self.server_dir, "Plumbing"), exist_ok=True)
        os.makedirs(os.path.join(self.server_dir, "Plumbing", "Archive"), exist_ok=True)

        expanded_scope = {
            "includedPaths": ["Electrical", "Xrefs", "Mechanical", "Plumbing"],
            "excludedPaths": [],
            "excludeArchiveFolders": True,
        }
        cmp_res = self.api.compare_project_timestamps(
            self.local_dir, self.server_dir, sync_scope=expanded_scope
        )
        self.assertEqual("success", cmp_res["status"])
        mech_candidates = [
            item for item in cmp_res["serverToLocalCandidates"]
            if os.path.normpath(item["relativePath"]) == os.path.normpath("Mechanical/M01.dwg")
        ]
        self.assertEqual(1, len(mech_candidates))
        self.assertEqual("missing", mech_candidates[0]["changeType"])
        self.assertTrue(mech_candidates[0]["selectedByDefault"])
        self.assertIn("Plumbing", cmp_res["missingLocalDirectories"])
        self.assertNotIn(os.path.join("Plumbing", "Archive"), cmp_res["missingLocalDirectories"])

        dir_res = self.api.ensure_sync_scope_local_directories(
            self.local_dir,
            self.server_dir,
            cmp_res["missingLocalDirectories"],
            sync_scope=expanded_scope,
        )
        self.assertEqual("success", dir_res["status"])
        self.assertTrue(os.path.isdir(os.path.join(self.local_dir, "Plumbing")))
        self.assertFalse(os.path.exists(os.path.join(self.local_dir, "Plumbing", "Archive")))

    def test_get_local_project_copy_info_validates_explicit_local_path(self):
        docs_root = os.path.join(self.temp_dir, "Docs")
        default_local_root = os.path.join(docs_root, "Local Projects")
        os.makedirs(default_local_root, exist_ok=True)
        missing_explicit = os.path.join(default_local_root, "MissingProject")
        custom_existing = os.path.join(self.temp_dir, "CustomLocalCopy")
        os.makedirs(custom_existing, exist_ok=True)

        with patch.object(main, "_get_windows_documents_dir", return_value=docs_root):
            # Missing explicit path and no default copy -> exists False.
            missing_res = self.api.get_local_project_copy_info(
                self.server_dir, missing_explicit
            )
            self.assertEqual("success", missing_res["status"])
            self.assertFalse(missing_res["exists"])

            # Missing explicit path with empty server path must not resolve to Local Projects\.
            empty_server_res = self.api.get_local_project_copy_info("", missing_explicit)
            self.assertEqual("success", empty_server_res["status"])
            self.assertFalse(empty_server_res["exists"])
            self.assertEqual("", empty_server_res["path"])

            # Existing custom explicit path -> exists True even with empty server path.
            existing_res = self.api.get_local_project_copy_info("", custom_existing)
            self.assertEqual("success", existing_res["status"])
            self.assertTrue(existing_res["exists"])
            self.assertEqual(os.path.normpath(custom_existing), existing_res["path"])

            # Missing explicit path falls back to existing default copy derived from server path.
            default_copy = os.path.join(default_local_root, os.path.basename(self.server_dir))
            os.makedirs(default_copy, exist_ok=True)
            fallback_res = self.api.get_local_project_copy_info(
                self.server_dir, missing_explicit
            )
            self.assertEqual("success", fallback_res["status"])
            self.assertTrue(fallback_res["exists"])
            self.assertEqual(os.path.normpath(default_copy), fallback_res["path"])

    def test_resolve_conflict_in_opted_in_non_discipline_folder(self):
        import time

        local_file = self._write(self.local_dir, os.path.join("Documents", "spec.pdf"), "local-edit-1")
        server_file = self._write(self.server_dir, os.path.join("Documents", "spec.pdf"), "server-edit-22")
        stamp = time.time() - 10
        os.utime(local_file, (stamp, stamp))
        os.utime(server_file, (stamp, stamp))
        scope = {
            "includedPaths": ["Electrical", "Xrefs", "Documents"],
            "excludedPaths": [],
            "excludeArchiveFolders": True,
        }

        cmp_res = self.api.compare_project_timestamps(
            self.local_dir, self.server_dir, sync_scope=scope
        )
        self.assertEqual("conflict", cmp_res["summary"])
        self.assertEqual(1, cmp_res["conflictCandidateCount"])

        resolved = self.api.resolve_local_project_manager_conflicts(
            self.local_dir,
            self.server_dir,
            [os.path.join("Documents", "spec.pdf")],
            "keep_local",
            sync_scope=scope,
        )
        self.assertEqual("success", resolved["status"])
        self.assertEqual(1, len(resolved["resolvedFiles"]))
        self.assertEqual([], resolved["failedFiles"])
        with open(server_file, "rb") as handle:
            self.assertEqual(b"local-edit-1", handle.read())

    def test_resolve_conflicts_surfaces_comparison_error(self):
        self._write(self.local_dir, os.path.join("Electrical", "E01.dwg"), "local")
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "server")
        with patch.object(
            self.api,
            "_compare_local_project_manager_files",
            return_value={"status": "error", "message": "Share offline"},
        ):
            res = self.api.resolve_local_project_manager_conflicts(
                self.local_dir,
                self.server_dir,
                [os.path.join("Electrical", "E01.dwg")],
                "keep_local",
            )
        self.assertEqual("error", res["status"])
        self.assertEqual("Share offline", res["message"])

    def test_copy_project_locally_honors_custom_local_project_path(self):
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "server-v1")
        custom_local = os.path.join(self.temp_dir, "CustomLocalCopy")
        self._write(custom_local, os.path.join("Electrical", "E01.dwg"), "local-v1")
        docs_root = os.path.join(self.temp_dir, "DocsCustom")
        launch_context = {"localProjectPath": custom_local}

        with patch.object(main, "_get_windows_documents_dir", return_value=docs_root):
            preview = self.api.preview_copy_project_locally(self.server_dir, launch_context)
            self.assertEqual("success", preview["status"])
            self.assertTrue(preview["localProjectExists"])
            self.assertEqual(os.path.normpath(custom_local), preview["localProjectPath"])

            replace_preview = self.api.preview_copy_project_locally_replacement(
                self.server_dir,
                launch_context,
                selected_folder_names=["Electrical"],
            )
            self.assertEqual("success", replace_preview["status"])
            self.assertTrue(replace_preview["localProjectExists"])
            self.assertEqual(os.path.normpath(custom_local), replace_preview["localProjectPath"])

            copy_res = self.api.copy_project_locally(
                self.server_dir,
                launch_context,
                selected_folder_names=["Electrical"],
                replace_existing_local=True,
            )
        self.assertEqual("success", copy_res["status"])
        self.assertEqual(os.path.normpath(custom_local), copy_res["localProjectPath"])
        with open(os.path.join(custom_local, "Electrical", "E01.dwg"), "rb") as handle:
            self.assertEqual(b"server-v1", handle.read())

    def test_copy_project_locally_skips_nested_archive_and_cancels_subset_copy(self):
        self._write(self.server_dir, os.path.join("Electrical", "E01.dwg"), "active")
        self._write(self.server_dir, os.path.join("Electrical", "Archive", "Old.dwg"), "old")
        self._write(
            self.server_dir,
            os.path.join("Electrical", "SubA", "Archive", "SubOld.dwg"),
            "subold",
        )
        self._write(self.server_dir, os.path.join("Electrical", "SubA", "A01.dwg"), "subactive")
        docs_root = os.path.join(self.temp_dir, "DocsArchive")
        scope = self.api._get_default_sync_scope()

        with patch.object(main, "_get_windows_documents_dir", return_value=docs_root):
            res = self.api.copy_project_locally(
                self.server_dir,
                launch_context={"syncScope": scope},
                selected_folder_names=["Electrical"],
            )
            self.assertEqual("success", res["status"])
            local_root = res["localProjectPath"]
            self.assertTrue(os.path.exists(os.path.join(local_root, "Electrical", "E01.dwg")))
            self.assertFalse(
                os.path.exists(os.path.join(local_root, "Electrical", "Archive", "Old.dwg"))
            )
            self.assertFalse(
                os.path.exists(
                    os.path.join(local_root, "Electrical", "SubA", "Archive", "SubOld.dwg")
                )
            )

        self.api.cancel_activity("act-subset-cancel-1")
        with patch.object(main, "_get_windows_documents_dir", return_value=docs_root):
            cancel_res = self.api.copy_project_locally(
                self.server_dir,
                launch_context={"activityId": "act-subset-cancel-1", "syncScope": scope},
                selected_folder_requests=[
                    {
                        "name": "Electrical",
                        "mode": "subset",
                        "selectedChildNames": ["SubA"],
                        "includeParentRootFiles": True,
                    }
                ],
                replace_existing_local=True,
            )
        self.assertEqual("cancelled", cancel_res["status"])

    def test_cleanup_old_backups_removes_read_only_files_and_preserves_project_archive(self):
        import stat as stat_mod

        archive_dir = os.path.join(self.server_dir, "Archive")
        milestone_dir = os.path.join(archive_dir, "2025-01-01 Milestone")
        self._write(milestone_dir, "keep.dwg", "milestone")
        lpm_backup_root = os.path.join(archive_dir, "Local Project Manager")
        for idx in range(7):
            folder = os.path.join(lpm_backup_root, f"2026010{idx}_000000")
            ro_file = self._write(folder, "old.dwg", f"backup-{idx}")
            os.chmod(ro_file, stat_mod.S_IREAD)
            stamp = 1700000000 + idx * 100
            os.utime(folder, (stamp, stamp))

        self.api._cleanup_old_backups(lpm_backup_root, max_backups=5)
        remaining = sorted(os.listdir(lpm_backup_root))
        self.assertEqual(5, len(remaining))
        self.assertTrue(os.path.exists(os.path.join(milestone_dir, "keep.dwg")))
        self.api._remove_copy_project_tree(lpm_backup_root)


if __name__ == "__main__":
    unittest.main()
