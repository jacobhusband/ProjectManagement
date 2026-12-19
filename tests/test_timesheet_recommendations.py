import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ["ACIES_NONINTERACTIVE"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import requests

import timesheet_recommendations as tr


def _candidate(key, name, **extra):
    return {
        "key": key, "id": key.split(":")[-1], "name": name,
        "deliverables": [{"name": "Permit Set", "due": "12/23/2026", "status": "In progress",
                          "notes": "SECRET NOTE", "path": "P:\\secret"}],
        "hoursByWeeksAgo": [4, 0, 0, 0],
        "pinned": False,
        "path": "P:\\Projects\\secret",
        **extra,
    }


def _response(probabilities):
    response = MagicMock()
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    response.json.return_value = {"answers": {"next_project": {
        "type": "choice", "choice": max(probabilities, key=probabilities.get),
        "confidence": max(probabilities.values()), "probabilities": probabilities,
    }}}
    return response


class RankWithDecisionTests(unittest.TestCase):
    def setUp(self):
        tr._cache.clear()
        self.candidates = [_candidate("id:251406", "Peppertree"), _candidate("id:260101", "Annex"),
                           _candidate("id:260202", "Clinic")]

    def test_reorders_by_probability_and_sends_only_whitelisted_facts(self):
        with patch.object(tr.requests, "post",
                          return_value=_response({"c00": 0.2, "c01": 0.7, "c02": 0.1})) as post:
            result, reason = tr.rank_with_decision_2(self.candidates, "2026-12-20", "2026-12-21", "key")
        self.assertIsNone(reason)
        self.assertEqual(["id:260101", "id:251406", "id:260202"], [item["key"] for item in result["ranking"]])
        self.assertEqual(0.7, result["ranking"][0]["probability"])
        _, kwargs = post.call_args
        self.assertEqual("key", kwargs["headers"]["x-goog-api-key"])
        self.assertFalse(kwargs["allow_redirects"])
        body = kwargs["json"]
        self.assertEqual("gemini-decision-2", body["model"])
        question = body["questions"]["next_project"]
        self.assertEqual("choice", question["type"])
        self.assertEqual(["c00", "c01", "c02"], sorted(question["criteria"]))
        sent = str(body)
        self.assertNotIn("SECRET", sent)
        self.assertNotIn("secret", sent)
        self.assertIn("Peppertree", sent)

    def test_caches_identical_requests(self):
        with patch.object(tr.requests, "post",
                          return_value=_response({"c00": 0.5, "c01": 0.3, "c02": 0.2})) as post:
            tr.rank_with_decision_2(self.candidates, "2026-12-20", "2026-12-21", "key")
            result, _ = tr.rank_with_decision_2(self.candidates, "2026-12-20", "2026-12-21", "key")
        self.assertEqual(1, post.call_count)
        self.assertTrue(result["cached"])

    def test_skips_without_key_or_enough_candidates(self):
        with patch.object(tr.requests, "post") as post:
            self.assertEqual((None, "no_api_key"),
                             tr.rank_with_decision_2(self.candidates, "2026-12-20", "2026-12-21", ""))
            self.assertEqual((None, "too_few_candidates"),
                             tr.rank_with_decision_2(self.candidates[:1], "2026-12-20", "2026-12-21", "key"))
            self.assertEqual((None, "invalid_request"),
                             tr.rank_with_decision_2(self.candidates, "next week", "2026-12-21", "key"))
        post.assert_not_called()

    def test_rejects_incomplete_probabilities_and_reports_http_errors(self):
        with patch.object(tr.requests, "post", return_value=_response({"c00": 0.6, "c01": 0.4})):
            self.assertEqual((None, "invalid_response"),
                             tr.rank_with_decision_2(self.candidates, "2026-12-20", "2026-12-21", "key"))
        error = requests.exceptions.HTTPError(response=MagicMock(status_code=403))
        failing = MagicMock()
        failing.__enter__.return_value = failing
        failing.raise_for_status.side_effect = error
        with patch.object(tr.requests, "post", return_value=failing):
            self.assertEqual((None, "api_key_rejected"),
                             tr.rank_with_decision_2(self.candidates, "2026-12-20", "2026-12-21", "key"))
        with patch.object(tr.requests, "post", side_effect=requests.exceptions.Timeout()):
            self.assertEqual((None, "timeout"),
                             tr.rank_with_decision_2(self.candidates, "2026-12-20", "2026-12-21", "key"))


if __name__ == "__main__":
    unittest.main()
