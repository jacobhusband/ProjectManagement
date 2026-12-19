import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ["ACIES_NONINTERACTIVE"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import new_backgrounds
from main import Api


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            err = new_backgrounds.requests.exceptions.HTTPError(response=self)
            raise err

    def json(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class NewBackgroundsDecisionEngineTests(unittest.TestCase):
    def _make_project(self, temp_dir):
        project = Path(temp_dir) / "260100 Example Project"
        electrical = project / "Electrical"
        xrefs = project / "Xrefs"
        old_pkg = project / "Arch" / "2026-01-10 DD60"
        new_pkg = project / "Arch" / "2026-11-25 Permit Set"
        for folder in (electrical, xrefs, old_pkg, new_pkg):
            folder.mkdir(parents=True)

        e_power = electrical / "E01.00 Power.dwg"
        e_power.write_text("power", encoding="utf-8")
        e_light = electrical / "E02.00 Lighting.dwg"
        e_light.write_text("lighting", encoding="utf-8")

        existing_plan = xrefs / "A02-01 (E).dwg"
        existing_plan.write_text("old-floor-plan-bytes", encoding="utf-8")
        existing_rcp = xrefs / "A04-01 (E).dwg"
        existing_rcp.write_text("same-rcp-bytes", encoding="utf-8")
        existing_tb = xrefs / "x-TB.dwg"
        existing_tb.write_text("titleblock-bytes", encoding="utf-8")

        old_ts = 1_768_000_000  # Jan 2026
        for f in (existing_plan, existing_rcp, existing_tb):
            os.utime(f, (old_ts, old_ts))

        old_plan = old_pkg / "A02-01 Floor Plan.dwg"
        old_plan.write_text("older-floor-plan", encoding="utf-8")
        os.utime(old_plan, (old_ts, old_ts))

        # Newer package has a renamed floor plan + byte-identical RCP inside a ZIP
        new_plan = new_pkg / "A2.01 Floor Plan Rev3.dwg"
        new_plan.write_text("brand-new-floor-plan", encoding="utf-8")
        new_zip = new_pkg / "Arch_CAD.zip"
        with zipfile.ZipFile(new_zip, "w") as zf:
            zf.writestr("CAD/A04-01 RCP.dwg", "same-rcp-bytes")

        return project, [str(e_power), str(e_light)], new_plan, new_zip

    def test_decision_2_preview_maps_renamed_plan_skips_titleblock_and_flags_identical_rcp(self):
        with tempfile.TemporaryDirectory(prefix="acies-nbg-") as temp_dir:
            project, dwgs, new_plan, new_zip = self._make_project(temp_dir)
            api = Api.__new__(Api)
            api.test_mode = False

            scan_results = [
                {
                    "sourceDwg": dwgs[0],
                    "references": [
                        {"name": "A02-01 (E)", "path": r"..\Xrefs\A02-01 (E).dwg", "space": "model"},
                        {"name": "x-TB", "path": r"..\Xrefs\x-TB.dwg", "space": "paper"},
                    ],
                },
                {
                    "sourceDwg": dwgs[1],
                    "references": [
                        {"name": "A02-01 (E)", "path": r"..\Xrefs\A02-01 (E).dwg", "space": "model"},
                        {"name": "A04-01 (E)", "path": r"..\Xrefs\A04-01 (E).dwg", "space": "model"},
                        {"name": "x-TB", "path": r"..\Xrefs\x-TB.dwg", "space": "paper"},
                    ],
                },
            ]

            captured_payloads = []

            def fake_post(url, headers=None, json=None, timeout=None, allow_redirects=None):
                captured_payloads.append((url, headers, json))
                self.assertEqual(new_backgrounds.DECISION_URL, url)
                self.assertEqual("gemini-decision-2", json["model"])
                # Never leak full drive paths into the AI payload.
                serialized = __import__("json").dumps(json)
                self.assertNotIn(str(project), serialized)

                q = json["questions"]
                # Blind noul questions must no longer be sent.
                self.assertNotIn("newer_0", q)
                self.assertNotIn("renamed_0", q)
                # Find candidate IDs dynamically from criteria
                plan_cand = next(
                    cid for cid, desc in q["match_0"]["criteria"].items()
                    if "A2.01 Floor Plan Rev3.dwg" in desc
                )
                rcp_cand = next(
                    cid for cid, desc in q["match_2"]["criteria"].items()
                    if "A04-01 RCP.dwg" in desc
                )
                permit_pkg = next(
                    pid for pid, desc in q["latest_arch_package"]["criteria"].items()
                    if "2026-11-25 Permit Set" in desc
                )
                return _FakeResponse({
                    "answers": {
                        "latest_arch_package": {
                            "type": "choice",
                            "choice": permit_pkg,
                            "confidence": 0.96,
                            "probabilities": {permit_pkg: 0.96},
                        },
                        "match_0": {
                            "type": "choice",
                            "choice": plan_cand,
                            "confidence": 0.93,
                            "probabilities": {plan_cand: 0.93},
                        },
                        "match_1": {
                            "type": "choice",
                            "choice": "skip_non_arch",
                            "confidence": 0.98,
                            "probabilities": {"skip_non_arch": 0.98},
                        },
                        "match_2": {
                            "type": "choice",
                            "choice": rcp_cand,
                            "confidence": 0.94,
                            "probabilities": {rcp_cand: 0.94},
                        },
                    }
                })

            settings = {
                "autocadPath": sys.executable,
                "cleanDwgOptions": {
                    "stripXrefs": True,
                    "setByLayer": True,
                    "purge": True,
                    "audit": True,
                    "hatchColor": False,
                },
            }
            launch_context = {"source": "workroom", "projectPath": str(project), "discipline": "Electrical"}

            with patch.object(api, "get_user_settings", return_value=settings), \
                    patch.object(api, "_read_workflow_xref_scan_results", return_value=scan_results), \
                    patch.object(api, "_resolve_panel_schedule_api_key", return_value="fake-api-key"), \
                    patch.object(api, "_notify_tool_status"), \
                    patch.object(new_backgrounds.requests, "post", side_effect=fake_post):
                preview = api.preview_new_backgrounds(launch_context, "act-1")

            self.assertEqual("success", preview["status"])
            self.assertEqual("gemini-decision-2", preview["decisionEngine"])
            self.assertEqual(1, len(captured_payloads))
            self.assertEqual(False, preview["cleanOptions"]["hatchColor"])
            self.assertEqual(True, preview["cleanOptions"]["matchLayerState"])

            items_by_name = {item["xrefName"]: item for item in preview["items"]}
            self.assertEqual({"A02-01 (E)", "x-TB", "A04-01 (E)"}, set(items_by_name))

            # Renamed floor plan: recommended & checked, preserves exact targetBaseName
            plan_row = items_by_name["A02-01 (E)"]
            self.assertEqual("replace", plan_row["recommendedAction"])
            self.assertTrue(plan_row["checkedByDefault"])
            self.assertTrue(plan_row["isRenamed"])
            self.assertEqual("A02-01 (E)", plan_row["targetBaseName"])
            self.assertEqual(["E01.00 Power.dwg", "E02.00 Lighting.dwg"], plan_row["usedBy"])

            # Paper-space titleblock: auto-skipped
            tb_row = items_by_name["x-TB"]
            self.assertEqual("skip_non_arch", tb_row["recommendedAction"])
            self.assertFalse(tb_row["checkedByDefault"])
            self.assertEqual(["paper"], tb_row["spaces"])

            # Identical RCP bytes: caught by SHA-256 check, unchecked, and NOT flagged as renamed/low-conf
            rcp_row = items_by_name["A04-01 (E)"]
            self.assertEqual("skip_not_newer", rcp_row["recommendedAction"])
            self.assertTrue(rcp_row["isIdentical"])
            self.assertFalse(rcp_row["isRenamed"])
            self.assertFalse(rcp_row["checkedByDefault"])
            self.assertEqual(0, preview["summary"]["lowConfidence"])

            # Assumptions clearly explain decisions
            assumption_text = " ".join(a["text"] for a in preview["assumptions"])
            self.assertIn("2026-11-25 Permit Set", assumption_text)
            self.assertIn("non-architectural", assumption_text)
            self.assertIn("different filename/sheet convention", assumption_text)

    def test_heuristic_fallback_works_when_api_key_is_missing(self):
        with tempfile.TemporaryDirectory(prefix="acies-nbg-fb-") as temp_dir:
            project, dwgs, _new_plan, _new_zip = self._make_project(temp_dir)
            api = Api.__new__(Api)
            api.test_mode = False
            scan_results = [
                {
                    "sourceDwg": dwgs[0],
                    "references": [
                        {"name": "A02-01 (E)", "path": r"..\Xrefs\A02-01 (E).dwg", "space": "model"},
                        {"name": "x-TB", "path": r"..\Xrefs\x-TB.dwg", "space": "paper"},
                    ],
                }
            ]
            settings = {"autocadPath": sys.executable, "cleanDwgOptions": {}}
            launch_context = {"source": "workroom", "projectPath": str(project), "discipline": "Electrical"}

            with patch.object(api, "get_user_settings", return_value=settings), \
                    patch.object(api, "_read_workflow_xref_scan_results", return_value=scan_results), \
                    patch.object(api, "_resolve_panel_schedule_api_key", return_value=""), \
                    patch.object(api, "_notify_tool_status"):
                preview = api.preview_new_backgrounds(launch_context, "act-2")

            self.assertEqual("success", preview["status"])
            self.assertEqual("heuristic_fallback", preview["decisionEngine"])
            items_by_name = {item["xrefName"]: item for item in preview["items"]}
            # Even without AI, sheet-signature matching pairs A2.01 Floor Plan Rev3 -> A02-01 (E)!
            self.assertEqual("replace", items_by_name["A02-01 (E)"]["recommendedAction"])
            self.assertTrue(items_by_name["A02-01 (E)"]["checkedByDefault"])
            self.assertEqual("skip_non_arch", items_by_name["x-TB"]["recommendedAction"])

    def test_arch_additions_available_without_existing_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "260101 New"
            (project / "Arch").mkdir(parents=True)
            (project / "Arch" / "A01-01 Plan.dwg").write_bytes(b"arch")
            (project / "Electrical").mkdir()
            api = Api.__new__(Api)
            api.test_mode = False
            with patch.object(api, "get_user_settings", return_value={"autocadPath": sys.executable}), \
                    patch.object(api, "_notify_tool_status"), \
                    patch.object(api, "_read_workflow_xref_scan_results", return_value=[]) as scan:
                context = {"source": "workroom", "projectPath": str(project), "discipline": "Electrical"}
                preview = api.preview_new_backgrounds(context)
                scan.assert_not_called()
                self.assertEqual("success", preview["status"], preview)
                self.assertEqual([], preview["items"])
                self.assertEqual("A01-01 (E)", preview["candidates"][0]["targetBaseName"])
                (project / "Electrical" / "E01.dwg").write_bytes(b"sheet")
                (project / "Xrefs").mkdir(exist_ok=True)
                (project / "Xrefs" / "Other.dwg").write_bytes(b"existing")
                preview = api.preview_new_backgrounds(context)
                scan.assert_called_once()
                self.assertEqual(["Other.dwg"], preview["existingXrefNames"])
                source = dict(preview["candidates"][0]["source"], addOnly=True)
                self.assertTrue(api._normalize_dwg_file_sources([source])[0]["addOnly"])

    def test_preview_falls_back_to_manual_when_project_has_no_arch_folder(self):
        with tempfile.TemporaryDirectory(prefix="acies-nbg-noarch-") as temp_dir:
            project = Path(temp_dir) / "260101 NoArch"
            (project / "Electrical").mkdir(parents=True)
            (project / "Electrical" / "E01.00 Power.dwg").write_text("e", encoding="utf-8")
            api = Api.__new__(Api)
            api.test_mode = False
            with patch.object(api, "get_user_settings", return_value={"autocadPath": sys.executable}), \
                    patch.object(api, "_notify_tool_status"):
                preview = api.preview_new_backgrounds(
                    {"source": "workroom", "projectPath": str(project), "discipline": "Electrical"}
                )
            self.assertEqual("fallback_manual", preview["status"])

    def test_older_package_and_older_mtime_are_excluded_in_favor_of_newer_modified_background(self):
        """Regression test: 2026-06-30 exact-name file must never beat 2026-11-24 file modified 2026-12-01."""
        import datetime as dt

        with tempfile.TemporaryDirectory(prefix="acies-nbg-fresh-") as temp_dir:
            project = Path(temp_dir) / "260200 FreshnessTest"
            elec = project / "Electrical"
            xrefs = project / "Xrefs"
            old_pkg = project / "Arch" / "2026-06-30 Updated SD CAD"
            new_pkg = project / "Arch" / "2026-11-24 CD"
            for folder in (elec, xrefs, old_pkg, new_pkg):
                folder.mkdir(parents=True)

            e_dwg = elec / "E1.0 Overall Electrical Plan.dwg"
            e_dwg.write_text("e", encoding="utf-8")

            existing = xrefs / "A1-201.dwg"
            existing.write_text("existing-v1", encoding="utf-8")
            ts_existing = dt.datetime(2026, 7, 2, 16, 49).timestamp()
            os.utime(existing, (ts_existing, ts_existing))

            # Old package has exact filename A1-201.dwg, even with a later copied mtime!
            old_cand = old_pkg / "A1-201.dwg"
            old_cand.write_text("old-sd-cad", encoding="utf-8")
            ts_copied_later = dt.datetime(2026, 7, 10, 10, 0).timestamp()
            os.utime(old_cand, (ts_copied_later, ts_copied_later))

            # New package has prefixed/descriptive filename modified 2026-12-01 01:59
            new_cand = new_pkg / "BISJ-261124-Sheet - A1-201 - 1ST FLOOR PLAN.dwg"
            new_cand.write_text("new-cd-cad", encoding="utf-8")
            ts_new = dt.datetime(2026, 12, 1, 1, 59).timestamp()
            os.utime(new_cand, (ts_new, ts_new))

            api = Api.__new__(Api)
            api.test_mode = False
            scan_results = [
                {
                    "sourceDwg": str(e_dwg),
                    "references": [
                        {"name": "A1-201", "path": r"..\Xrefs\A1-201.dwg", "space": "model"},
                    ],
                }
            ]

            def fake_post(url, headers=None, json=None, timeout=None, allow_redirects=None):
                criteria = json["questions"]["match_0"]["criteria"]
                # Old 2026-06-30 file must NOT even be offered to gemini-decision-2!
                for desc in criteria.values():
                    self.assertNotIn("2026-06-30 Updated SD CAD", desc)
                new_id = next(
                    cid for cid, desc in criteria.items()
                    if "BISJ-261124-Sheet - A1-201 - 1ST FLOOR PLAN.dwg" in desc
                )
                pkg_id = next(
                    pid for pid, desc in json["questions"]["latest_arch_package"]["criteria"].items()
                    if "2026-11-24 CD" in desc
                )
                return _FakeResponse({
                    "answers": {
                        "latest_arch_package": {"type": "choice", "choice": pkg_id, "confidence": 0.98, "probabilities": {pkg_id: 0.98}},
                        "match_0": {"type": "choice", "choice": new_id, "confidence": 0.96, "probabilities": {new_id: 0.96}},
                        "newer_0": {"type": "noul", "noul": 0.99, "confidence": 0.98},
                        "renamed_0": {"type": "noul", "noul": 0.85, "confidence": 0.85},
                    }
                })

            launch_context = {"source": "workroom", "projectPath": str(project), "discipline": "Electrical"}
            with patch.object(api, "get_user_settings", return_value={"autocadPath": sys.executable, "cleanDwgOptions": {}}), \
                    patch.object(api, "_read_workflow_xref_scan_results", return_value=scan_results), \
                    patch.object(api, "_resolve_panel_schedule_api_key", return_value="fake-key"), \
                    patch.object(api, "_notify_tool_status"), \
                    patch.object(new_backgrounds.requests, "post", side_effect=fake_post):
                preview = api.preview_new_backgrounds(launch_context, "act-fresh")

            row = preview["items"][0]
            self.assertEqual("replace", row["recommendedAction"])
            self.assertTrue(row["checkedByDefault"])
            chosen = next(c for c in preview["candidates"] if c["id"] == row["selectedCandidateId"])
            self.assertEqual("BISJ-261124-Sheet - A1-201 - 1ST FLOOR PLAN.dwg", chosen["fileName"])
            self.assertIn("2026-12-01", " ".join(row["reasons"]))
            self.assertNotIn("2026-06-30", " ".join(row["reasons"]))

            # Also verify heuristic fallback picks the same newer file!
            with patch.object(api, "get_user_settings", return_value={"autocadPath": sys.executable, "cleanDwgOptions": {}}), \
                    patch.object(api, "_read_workflow_xref_scan_results", return_value=scan_results), \
                    patch.object(api, "_resolve_panel_schedule_api_key", return_value=""), \
                    patch.object(api, "_notify_tool_status"):
                fb_preview = api.preview_new_backgrounds(launch_context, "act-fresh-fb")
            fb_row = fb_preview["items"][0]
            fb_chosen = next(c for c in fb_preview["candidates"] if c["id"] == fb_row["selectedCandidateId"])
            self.assertEqual("BISJ-261124-Sheet - A1-201 - 1ST FLOOR PLAN.dwg", fb_chosen["fileName"])

    def test_no_file_recommended_when_all_arch_files_have_older_date_modified(self):
        import datetime as dt

        with tempfile.TemporaryDirectory(prefix="acies-nbg-oldonly-") as temp_dir:
            project = Path(temp_dir) / "260201 OldOnly"
            elec = project / "Electrical"
            xrefs = project / "Xrefs"
            old_pkg = project / "Arch" / "2026-06-30 Updated SD CAD"
            for folder in (elec, xrefs, old_pkg):
                folder.mkdir(parents=True)

            e_dwg = elec / "E1.0.dwg"
            e_dwg.write_text("e", encoding="utf-8")
            existing = xrefs / "A1-201.dwg"
            existing.write_text("existing-newer", encoding="utf-8")
            ts_existing = dt.datetime(2026, 7, 2, 16, 49).timestamp()
            os.utime(existing, (ts_existing, ts_existing))

            old_cand = old_pkg / "A1-201.dwg"
            old_cand.write_text("older-arch", encoding="utf-8")
            ts_old = dt.datetime(2026, 6, 30, 12, 0).timestamp()
            os.utime(old_cand, (ts_old, ts_old))

            api = Api.__new__(Api)
            api.test_mode = False
            scan_results = [
                {"sourceDwg": str(e_dwg), "references": [{"name": "A1-201", "path": r"..\Xrefs\A1-201.dwg", "space": "model"}]}
            ]
            launch_context = {"source": "workroom", "projectPath": str(project), "discipline": "Electrical"}
            with patch.object(api, "get_user_settings", return_value={"autocadPath": sys.executable, "cleanDwgOptions": {}}), \
                    patch.object(api, "_read_workflow_xref_scan_results", return_value=scan_results), \
                    patch.object(api, "_resolve_panel_schedule_api_key", return_value="fake-key"), \
                    patch.object(api, "_notify_tool_status"), \
                    patch.object(new_backgrounds.requests, "post") as post_mock:
                preview = api.preview_new_backgrounds(launch_context, "act-oldonly")

            post_mock.assert_not_called()
            row = preview["items"][0]
            self.assertEqual("skip_not_newer", row["recommendedAction"])
            self.assertFalse(row["checkedByDefault"])
            self.assertEqual("", row["selectedCandidateId"])
            self.assertEqual([], row["newerCandidateIds"])

    def test_sheet_signatures_do_not_collide_or_match_revision_tokens(self):
        a1_201 = new_backgrounds._extract_sheet_signatures("A1-201 1st Floor Plan")
        a3_01 = new_backgrounds._extract_sheet_signatures("A3-01 Exterior Elevations")
        a301 = new_backgrounds._extract_sheet_signatures("A301 Exterior Elevations")
        self.assertFalse(a1_201 & a3_01)
        self.assertFalse(a1_201 & a301)

        a1_101 = new_backgrounds._extract_sheet_signatures("A1-101")
        a2_01 = new_backgrounds._extract_sheet_signatures("A2-01")
        self.assertFalse(a1_101 & a2_01)
        self.assertTrue(a1_201 & new_backgrounds._extract_sheet_signatures("A1201"))

        rev_a = new_backgrounds._extract_sheet_signatures("A01-01 Rev 2")
        rev_m = new_backgrounds._extract_sheet_signatures("M01-01 Rev 2")
        self.assertFalse(rev_a & rev_m)

    def test_parse_date_ignores_dotted_numeric_version_strings(self):
        self.assertEqual((0.0, ""), new_backgrounds.parse_date_from_text("Detail 01.10.20 Plan"))
        self.assertEqual("2026-12-01", new_backgrounds.parse_date_from_text("12-01-26 Permit Set")[1])
        self.assertEqual("2026-12-01", new_backgrounds.parse_date_from_text("12/01/2026 Permit Set")[1])
        self.assertEqual("2026-12-01", new_backgrounds.parse_date_from_text("2026-12-01 CD")[1])

    def test_none_suitable_package_does_not_silently_recommend_first_package(self):
        with tempfile.TemporaryDirectory(prefix="acies-nbg-none-") as temp_dir:
            project = Path(temp_dir) / "260202 NoneSuitable"
            elec = project / "Electrical"
            pkg1 = project / "Arch" / "2026-12-10 FF&E"
            pkg2 = project / "Arch" / "2026-11-10 Survey"
            for folder in (elec, pkg1, pkg2):
                folder.mkdir(parents=True)
            e_dwg = elec / "E1.0.dwg"
            e_dwg.write_text("e", encoding="utf-8")
            (pkg1 / "Furniture.dwg").write_text("f", encoding="utf-8")
            (pkg2 / "Survey.dwg").write_text("s", encoding="utf-8")

            api = Api.__new__(Api)
            api.test_mode = False
            scan_results = [{"sourceDwg": str(e_dwg), "references": [{"name": "A1-01", "path": "A1-01.dwg", "space": "model"}]}]

            def fake_post(url, headers=None, json=None, timeout=None, allow_redirects=None):
                return _FakeResponse({
                    "answers": {
                        "latest_arch_package": {"type": "choice", "choice": "none_suitable", "confidence": 0.92, "probabilities": {"none_suitable": 0.92}},
                        "match_0": {"type": "choice", "choice": "no_replacement_found", "confidence": 0.95, "probabilities": {"no_replacement_found": 0.95}},
                    }
                })

            with patch.object(api, "get_user_settings", return_value={"autocadPath": sys.executable, "cleanDwgOptions": {}}), \
                    patch.object(api, "_read_workflow_xref_scan_results", return_value=scan_results), \
                    patch.object(api, "_resolve_panel_schedule_api_key", return_value="fake-key"), \
                    patch.object(api, "_notify_tool_status"), \
                    patch.object(new_backgrounds.requests, "post", side_effect=fake_post):
                preview = api.preview_new_backgrounds(
                    {"source": "workroom", "projectPath": str(project), "discipline": "Electrical"},
                    "act-none",
                )

            self.assertEqual("", preview["recommendedPackageId"])
            self.assertFalse(any(p["isRecommended"] for p in preview["packages"]))
            self.assertIn("No Arch subfolder clearly matched", " ".join(a["text"] for a in preview["assumptions"]))

    def test_block_space_xref_is_not_auto_skipped_as_paper_space(self):
        xrefs = new_backgrounds.extract_xref_inventory(
            [{"sourceDwg": "E01.00.dwg", "references": [{"name": "A01-01", "path": "A01-01.dwg", "space": "block"}]}],
            "",
        )
        is_non_arch, _reason = new_backgrounds._looks_non_arch_xref(xrefs[0], "E")
        self.assertFalse(is_non_arch)

    def test_missing_zip_entry_is_detected_and_preview_honors_cancel(self):
        with tempfile.TemporaryDirectory(prefix="acies-nbg-cancel-") as temp_dir:
            project = Path(temp_dir) / "260203 CancelZip"
            (project / "Electrical").mkdir(parents=True)
            (project / "Arch").mkdir(parents=True)
            (project / "Electrical" / "E1.0.dwg").write_text("e", encoding="utf-8")
            zip_path = project / "Arch" / "CAD.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("Present.dwg", "ok")

            api = Api.__new__(Api)
            api.test_mode = False
            missing = api._find_missing_dwg_file_sources([
                {"kind": "zipEntry", "zipPath": str(zip_path), "entryName": "Deleted.dwg", "projectRoot": str(project)}
            ])
            self.assertEqual(["CAD.zip::Deleted.dwg"], missing)

            api._ensure_script_worker_state()
            with patch.object(api, "get_user_settings", return_value={"autocadPath": sys.executable}), \
                    patch.object(api, "_is_activity_cancel_requested", return_value=True), \
                    patch.object(api, "_notify_tool_status"):
                cancelled = api.preview_new_backgrounds(
                    {"source": "projects-tab", "projectPath": str(project), "discipline": "Electrical"},
                    "act-cancelled",
                )
            self.assertEqual("cancelled", cancelled["status"])

    def test_zip_entry_mtime_prefers_entry_timestamp_over_copied_zip_mtime(self):
        import datetime as dt

        with tempfile.TemporaryDirectory(prefix="acies-nbg-zipts-") as temp_dir:
            project = Path(temp_dir) / "260204 ZipTs"
            arch = project / "Arch" / "Undated CAD"
            arch.mkdir(parents=True)
            zip_path = arch / "OldSet.zip"
            info = zipfile.ZipInfo("A01-01.dwg", date_time=(2026, 3, 10, 12, 0, 0))
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr(info, "old-dwg")
            future_ts = dt.datetime(2026, 12, 18, 9, 0, 0).timestamp()
            os.utime(zip_path, (future_ts, future_ts))

            api = Api.__new__(Api)
            cands = api._iter_arch_dwg_source_candidates(str(project / "Arch"), str(project), include_zips=True)
            self.assertEqual(1, len(cands))
            expected_ts = dt.datetime(2026, 3, 10, 12, 0, 0).timestamp()
            self.assertAlmostEqual(expected_ts, cands[0]["fileMtime"], delta=2.0)


@unittest.skipUnless(sys.platform == "win32", "removeXREFPaths.ps1 is Windows-only")
class RemoveXrefPathsTargetNameOverrideTests(unittest.TestCase):
    def test_manifest_target_name_archives_exact_existing_xref_and_preserves_filename(self):
        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        if powershell is None:
            self.skipTest("powershell.exe is required")

        with tempfile.TemporaryDirectory(prefix="acies-nbg-target-") as temp_dir:
            project = Path(temp_dir) / "260102 TargetOverride"
            arch_dir = project / "Arch" / "2026-11-28 CD"
            xrefs_dir = project / "Xrefs"
            arch_dir.mkdir(parents=True)
            xrefs_dir.mkdir(parents=True)

            existing = xrefs_dir / "X-ARCH-L1.dwg"
            existing.write_text("old-background", encoding="utf-8")
            incoming = arch_dir / "A2.01_Floor_Plan_Rev3.dwg"
            incoming.write_text("new-background", encoding="utf-8")

            manifest = Path(temp_dir) / "manifest.json"
            manifest.write_text(
                json.dumps([
                    {
                        "kind": "file",
                        "path": str(incoming),
                        "projectRoot": str(project),
                        "displayPath": str(incoming),
                        "targetName": "X-ARCH-L1",
                        "targetDir": str(xrefs_dir),
                    }
                ]),
                encoding="utf-8",
            )

            script = REPO_ROOT / "scripts" / "removeXREFPaths.ps1"
            res = subprocess.run(
                [
                    powershell,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script),
                    "-AcadCore",
                    powershell,
                    "-DisciplineShort",
                    "E",
                    "-SourceManifestPath",
                    str(manifest),
                    "-SkipAcad",
                    "1",
                    "-StripXrefs",
                    "0",
                    "-SetByLayer",
                    "0",
                    "-Purge",
                    "0",
                    "-Audit",
                    "0",
                    "-HatchColor",
                    "0",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            output = (res.stdout or "") + "\n" + (res.stderr or "")
            self.assertEqual(0, res.returncode, output)

            # New content is delivered under the exact existing XREF name!
            self.assertTrue(existing.exists())
            self.assertEqual("new-background", existing.read_text(encoding="utf-8"))
            # Original Arch file is preserved untouched!
            self.assertEqual("new-background", incoming.read_text(encoding="utf-8"))
            # Previous X-ARCH-L1.dwg was archived to Xrefs/Archive/!
            archived = list((xrefs_dir / "Archive").glob("X-ARCH-L1_*.dwg"))
            self.assertEqual(1, len(archived), output)
            self.assertEqual("old-background", archived[0].read_text(encoding="utf-8"))
            # DWG_COMPARE_PAIR emitted for old vs new!
            self.assertIn("PROGRESS: DWG_COMPARE_PAIR:", output)


if __name__ == "__main__":
    unittest.main()
