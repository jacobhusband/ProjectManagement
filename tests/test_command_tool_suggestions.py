import ast
import json
import logging
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests


def load_suggestion_method():
    # Avoid initializing the desktop app and touching live user settings.
    source = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(source.read_text("utf-8-sig"))
    api = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Api")
    method = next(n for n in api.body if getattr(n, "name", "") == "suggest_command_tool")
    scope = dict(
        json=json,
        logging=logging,
        requests=requests,
        ARCH_SET_DECISION_MODEL="gemini-decision-1",
        ARCH_SET_DECISION_URL="https://example.invalid",
    )
    exec(compile(ast.Module([method], type_ignores=[]), str(source), "exec"), scope)
    return scope[method.name]


class ToolSuggestions(unittest.TestCase):
    suggest = staticmethod(load_suggestion_method())

    def setUp(self):
        self.api = Mock(test_mode=False)
        self.api._resolve_panel_schedule_api_key.return_value = "test"
        self.tools = ["Publish", "Archive"]

    @patch("requests.post")
    def test_scores_in_catalog_order(self, post):
        response = post.return_value.__enter__.return_value
        response.json.return_value = {"answers": {
            "tool_1": {"choice": "skip", "confidence": 1},
            "tool_0": {"choice": "match", "confidence": 0.94},
        }}
        self.assertEqual(self.suggest(self.api, "plot layouts", self.tools), [0.94, 0])
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "gemini-decision-1")
        self.assertEqual(len(payload["questions"]), 2)

    @patch("requests.post")
    def test_no_request(self, post):
        for query in ("#project", "123", "ab", "a" * 201):
            self.assertEqual(self.suggest(self.api, query, self.tools), [])
        self.api._resolve_panel_schedule_api_key.return_value = ""
        self.assertEqual(self.suggest(self.api, "plot layouts", self.tools), [])
        post.assert_not_called()

    @patch("requests.post")
    def test_failures_leave_local_results(self, post):
        response = post.return_value.__enter__.return_value
        for answer in ({}, {"choice": "match", "confidence": 1.1},
                       {"choice": "other", "confidence": 1}):
            response.json.return_value = {"answers": {"tool_0": answer}}
            self.assertEqual(self.suggest(self.api, "plot layouts", ["Publish"]), [])
        post.side_effect = requests.Timeout()
        self.assertEqual(self.suggest(self.api, "plot layouts", self.tools), [])
