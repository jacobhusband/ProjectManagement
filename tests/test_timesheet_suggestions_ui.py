import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_JS_PATH = REPO_ROOT / "script.js"


class TimesheetSuggestionsUiTests(unittest.TestCase):
    def test_suggestions_offer_individual_tasks_and_all_missing_work(self):
        text = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn('el("details"', text)
        self.assertIn('rows.find(entry => timesheetTaskKey(entry) === task)', text)
        self.assertIn('addProjectDeliverablesToTimesheet(project, items)', text)
        self.assertIn('textContent: "Add all missing work"', text)
        self.assertIn('if (!pending) card.classList.add("added")', text)

    def test_project_header_controls_visibility_without_filtering_week_totals(self):
        text = SCRIPT_JS_PATH.read_text(encoding="utf-8")
        self.assertIn('toggle.setAttribute("aria-expanded", String(open))', text)
        self.assertIn('row.hidden = !open', text)
        self.assertIn('updateTimesheetTotals(entries)', text)


if __name__ == "__main__":
    unittest.main()
