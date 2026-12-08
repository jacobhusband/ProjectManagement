"""Tests for finding intake proposals' project folders on the P: and M: drives."""

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import project_folder_index as pfi
from test_data_file_storage import Api, main_module

TODAY = date(2026, 12, 3)


class ProjectFolderTreeTestCase(unittest.TestCase):
    """Builds a small copy of the P: and M: layout in a temporary folder."""

    P_FOLDERS = (
        r"Gensler\BAC\2025\251297 BofA, 2320 Honolulu Ave., Montrose, CA",
        r"Gensler\BAC\2025\250421 BofA, 3400 W. Magnolia Blvd., Burbank, CA",
        r"Gensler\BAC\2026\261733 BofA, 36900 Newark Boulevard, Newark, CA",
        r"Nelson\BAC\2025\251126 BofA, 9591 Chapman Ave., Garden Grove, CA",
        r"MBH\AAA\251208 AAA, 8225 Laguna Blvd. Ste 120, Elk Grove, CA",
        r"Archive\240001 Old Project",
        r"Deep\A\B\C\250002 Too Deep",
        r"MISC\2026\Survey Photos",
    )
    M_FOLDERS = (
        r"Valerio\Tim Ho Wan\2026\261738 Tim Ho Wan - South Meridian Promenade, Alhambra, CA",
        r"Elcor Electric\2026\261735 Google STLN-2029 Lighting Change, Mountain View, CA",
        r"SGPA\2026\261735 Willows Shopping Center, Concord, CA",
    )

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="acies-project-folders-")
        self.addCleanup(self._temp.cleanup)
        base = Path(self._temp.name)
        self.p_root = str(base / "P")
        self.m_root = str(base / "M")
        for root, folders in ((self.p_root, self.P_FOLDERS), (self.m_root, self.M_FOLDERS)):
            for folder in folders:
                os.makedirs(os.path.join(root, folder))
        self.entries = pfi.scan_project_folders([self.p_root, self.m_root], workers=2)
        self.context = pfi.IndexContext(self.entries)

    def p(self, *parts):
        return pfi.canonical_path(os.path.join(self.p_root, *parts))

    def m(self, *parts):
        return pfi.canonical_path(os.path.join(self.m_root, *parts))

    def lookup(self, **query):
        return pfi.lookup_project_folder(
            query,
            self.context,
            dir_exists=os.path.isdir,
            list_dirs=lambda path: os.listdir(path) if os.path.isdir(path) else [],
            today=TODAY,
        )


class ScanTests(ProjectFolderTreeTestCase):
    def test_scan_lists_project_folders_and_skips_archives_and_deep_folders(self):
        numbers = sorted(e.number for e in self.entries)
        self.assertEqual(
            ["250421", "251126", "251208", "251297", "261733", "261735", "261735", "261738"],
            numbers,
        )
        montrose = self.context.by_number["251297"][0]
        self.assertEqual(["Gensler", "BAC", "2025"], montrose.segments)
        self.assertEqual("BofA, 2320 Honolulu Ave., Montrose, CA", montrose.name)

    def test_cache_round_trip_matches_the_autocad_ribbon_layout(self):
        cache = os.path.join(self._temp.name, "cache.json")
        pfi.write_index_cache(cache, self.entries, [self.p_root, self.m_root], 1.5)
        with open(cache, encoding="utf-8") as handle:
            document = json.load(handle)
        self.assertEqual(1, document["schema"])
        self.assertEqual(len(self.entries), document["count"])
        self.assertEqual(3, len(document["projects"][0]))
        loaded, built = pfi.read_index_cache(cache)
        self.assertGreater(built, 0)
        self.assertEqual([e.path for e in self.entries], [e.path for e in loaded])
        self.assertEqual([e.segments for e in self.entries], [e.segments for e in loaded])


class ExactMatchTests(ProjectFolderTreeTestCase):
    def test_finds_the_project_by_number(self):
        result = self.lookup(number="251297", name="BofA Montrose")
        self.assertEqual("exact", result["status"])
        self.assertEqual("number", result["matchedBy"])
        self.assertEqual(self.p(r"Gensler\BAC\2025\251297 BofA, 2320 Honolulu Ave., Montrose, CA"), result["path"])

    def test_duplicate_numbers_prefer_the_closer_name_and_list_the_other(self):
        result = self.lookup(number="261735", name="Willows Shopping Center, Concord")
        self.assertEqual(self.m(r"SGPA\2026\261735 Willows Shopping Center, Concord, CA"), result["path"])
        self.assertEqual(1, len(result["candidates"]))
        self.assertEqual("261735", result["candidates"][0]["number"])

    def test_finds_the_number_from_the_project_name_when_no_id_is_given(self):
        result = self.lookup(name="251208 AAA Elk Grove")
        self.assertEqual("exact", result["status"])
        self.assertEqual("251208", result["projectNumber"])

    def test_finds_the_project_by_name_and_reports_its_number(self):
        result = self.lookup(name="BofA - Burbank, 3400 W. Magnolia Blvd., Burbank, CA")
        self.assertEqual("exact", result["status"])
        self.assertEqual("name", result["matchedBy"])
        self.assertEqual("250421", result["projectNumber"])

    def test_uses_a_project_number_from_the_email_subject(self):
        result = self.lookup(name="Tim Ho Wan", subject="RE: 261738 Electrical comments")
        self.assertEqual("exact", result["status"])
        self.assertEqual("subject", result["matchedBy"])
        self.assertEqual("261738", result["projectNumber"])

    def test_suggested_path_in_unc_form_matches_the_drive_letter_folder(self):
        unc = r"\\acies.lan\cachedrive\Projects2\Gensler\BAC\2025\251297 BofA"
        self.assertEqual(r"M:\Gensler\BAC\2025\251297 BofA", pfi.canonical_path(unc))
        self.assertEqual(r"P:\Nelson", pfi.canonical_path(r"\\acies.lan\cachedrive\projects\Nelson\\"))

    def test_finds_a_folder_created_after_the_index_was_built(self):
        late = os.path.join(self.p_root, "Gensler", "BAC", "2026", "261800 BofA, 1 Main St., Fresno, CA")
        os.makedirs(late)
        result = self.lookup(number="261800", name="BofA, 1 Main St., Fresno, CA")
        self.assertEqual("exact", result["status"])
        self.assertEqual(pfi.canonical_path(late), result["path"])


class ClosestParentTests(ProjectFolderTreeTestCase):
    def test_walks_up_a_suggested_path_to_the_closest_existing_folder(self):
        suggested = os.path.join(self.p_root, "Gensler", "BAC", "2026", "261900 BofA, 50 Pine St., Napa, CA")
        result = self.lookup(number="261900", name="BofA, 50 Pine St., Napa, CA", path=suggested)
        self.assertEqual("parent", result["status"])
        self.assertEqual("path_hint", result["parentSource"])
        self.assertEqual(self.p(r"Gensler\BAC\2026"), result["path"])

    def test_suggested_path_with_a_missing_year_folder_stops_at_the_client_folder(self):
        suggested = os.path.join(self.p_root, "MBH", "AAA", "2026", "261901 AAA, Chico, CA")
        result = self.lookup(number="261901", name="AAA, Chico, CA", path=suggested)
        self.assertEqual("parent", result["status"])
        self.assertEqual(self.p(r"MBH\AAA"), result["path"])

    def test_infers_the_year_folder_where_similar_projects_live(self):
        result = self.lookup(number="261902", name="BofA, 77 Oak Ave., Fresno, CA")
        self.assertEqual("parent", result["status"])
        self.assertEqual("similar_projects", result["parentSource"])
        self.assertEqual(self.p(r"Gensler\BAC\2026"), result["path"])

    def test_sender_domain_picks_the_architect_and_falls_back_when_the_year_is_missing(self):
        result = self.lookup(
            number="261903",
            name="BofA, 12 Elm St., Irvine, CA",
            sender="Pat Lee <plee@nelsonworldwide.com>",
        )
        self.assertEqual("parent", result["status"])
        # Nelson\BAC has no 2026 folder yet, so its client folder is the closest parent.
        self.assertEqual(self.p(r"Nelson\BAC"), result["path"])

    def test_sender_firm_folder_when_no_similar_project_exists(self):
        result = self.lookup(number="261904", name="Brand New Client HQ", sender="a@sgpa.com")
        self.assertEqual("parent", result["status"])
        self.assertEqual("sender", result["parentSource"])
        # 26xxxx is a 2026 project, and the firm already has a 2026 folder.
        self.assertEqual(self.m(r"SGPA\2026"), result["path"])

    def test_sender_firm_folder_without_the_year_folder(self):
        result = self.lookup(number="251904", name="Brand New Client HQ", sender="a@sgpa.com")
        self.assertEqual(self.m("SGPA"), result["path"])

    def test_new_client_for_the_senders_firm_does_not_go_under_another_architect(self):
        # MBH has never done a BofA project here; the email comes from MBH.
        result = self.lookup(number="261907", name="BofA, 9 Bay St., Napa, CA", sender="x@mbh.com")
        self.assertEqual("sender", result["parentSource"])
        self.assertEqual(self.p("MBH"), result["path"])

    def test_brand_drives_the_parent_not_the_city(self):
        # Many projects share a city; only the client name says where the folder goes.
        result = self.lookup(number="261908", name="Tim Ho Wan - Westfield Valley Fair, Santa Clara, CA")
        self.assertEqual(self.m(r"Valerio\Tim Ho Wan\2026"), result["path"])

    def test_reports_not_found_with_nothing_to_go_on(self):
        result = self.lookup(number="261905", name="Completely Unrelated Venue")
        self.assertEqual("not_found", result["status"])
        self.assertEqual("", result["path"])

    def test_missing_number_lists_similar_existing_projects_as_candidates(self):
        result = self.lookup(number="261906", name="BofA, 2320 Honolulu Ave., Montrose, CA")
        self.assertEqual("parent", result["status"])
        self.assertEqual(["251297"], [c["number"] for c in result["candidates"]])


class ProjectFolderIndexTests(ProjectFolderTreeTestCase):
    def test_first_lookup_scans_then_later_lookups_use_the_cache(self):
        cache_dir = os.path.join(self._temp.name, "app-data")
        index = pfi.ProjectFolderIndex(cache_dir, roots=[self.p_root, self.m_root], extra_cache_paths=[])
        first = index.lookup_many([{"key": "prop_1", "number": "261733"}], wait_seconds=30, today=TODAY)
        self.assertEqual("success", first["status"])
        self.assertEqual("exact", first["results"]["prop_1"]["status"])
        self.assertTrue(os.path.isfile(os.path.join(cache_dir, pfi.INDEX_FILENAME)))

        # A fresh index (a restarted app) answers from the cache even with the drives gone.
        offline = pfi.ProjectFolderIndex(cache_dir, roots=[os.path.join(self._temp.name, "gone")], extra_cache_paths=[])
        second = offline.lookup_many([{"key": "prop_1", "number": "261733"}], wait_seconds=0, today=TODAY)
        self.assertEqual("success", second["status"])
        self.assertEqual("app", second["index"]["source"])
        self.assertEqual("exact", second["results"]["prop_1"]["status"])

    def test_reads_the_autocad_ribbon_cache_when_it_is_newer(self):
        ribbon_cache = os.path.join(self._temp.name, "ribbon", "project-index.json")
        pfi.write_index_cache(ribbon_cache, self.entries, [self.p_root], 2.0)
        index = pfi.ProjectFolderIndex(
            os.path.join(self._temp.name, "app-data"),
            roots=[os.path.join(self._temp.name, "gone")],
            extra_cache_paths=[ribbon_cache],
        )
        result = index.lookup_many([{"key": "a", "number": "251126"}], wait_seconds=0, today=TODAY)
        self.assertEqual("autocad", result["index"]["source"])
        self.assertEqual("exact", result["results"]["a"]["status"])

    def test_unreachable_drives_without_a_cache_report_unavailable(self):
        index = pfi.ProjectFolderIndex(
            os.path.join(self._temp.name, "app-data"),
            roots=[os.path.join(self._temp.name, "gone")],
            extra_cache_paths=[],
        )
        result = index.lookup_many([{"key": "a", "number": "251126"}], wait_seconds=10)
        self.assertEqual("unavailable", result["status"])
        self.assertIn("not reachable", result["message"])


class LookupApiTests(ProjectFolderTreeTestCase):
    def test_api_returns_results_keyed_by_proposal(self):
        index = pfi.ProjectFolderIndex(
            os.path.join(self._temp.name, "app-data"),
            roots=[self.p_root, self.m_root],
            extra_cache_paths=[],
        )
        api = Api.__new__(Api)
        with patch.object(main_module.project_folder_index_module, "get_shared_index", return_value=index):
            result = api.lookup_intake_project_folders(
                [{"key": "prop_9", "number": "", "name": "AAA, 8225 Laguna Blvd., Elk Grove, CA"}]
            )
        self.assertEqual("success", result["status"])
        self.assertEqual("251208", result["results"]["prop_9"]["projectNumber"])

    def test_api_reports_errors_instead_of_raising(self):
        api = Api.__new__(Api)
        with patch.object(main_module.project_folder_index_module, "get_shared_index", side_effect=OSError("boom")):
            result = api.lookup_intake_project_folders([{"key": "x"}])
        self.assertEqual("error", result["status"])
        self.assertEqual({}, result["results"])


if __name__ == "__main__":
    unittest.main()
