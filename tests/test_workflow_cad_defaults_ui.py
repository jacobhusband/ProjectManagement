import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class WorkflowHotkeyUiTests(unittest.TestCase):
    def test_tools_tab_no_longer_exposes_workflow_ui(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        script = (ROOT / "script.js").read_text(encoding="utf-8")
        styles = (ROOT / "styles.css").read_text(encoding="utf-8")

        for removed in (
            'id="workflowsSection"',
            'id="workflowsGrid"',
            'id="settings_workflowCad_manageLayersElectricalTopLevel"',
            'id="settings_workflowCad_cleanXrefsElectricalXrefsToNewestArch"',
            'id="settings_workflowCad_cleanXrefsSearchZipArchives"',
            "Workflow CAD Defaults",
            'id="workflowBuilderDlg"',
            'id="workflowPreFlightDlg"',
        ):
            self.assertNotIn(removed, html)

        self.assertNotIn("initWorkflowsUi();", script)

    def test_legacy_workflow_defaults_still_normalize_saved_settings(self):
        script = (ROOT / "script.js").read_text(encoding="utf-8")

        for expected in (
            "const DEFAULT_WORKFLOW_CAD_DEFAULTS = {",
            "function normalizeWorkflowCadDefaults(",
            "userSettings.workflowCadDefaults = normalizeWorkflowCadDefaults(",
        ):
            self.assertIn(expected, script)


if __name__ == "__main__":
    unittest.main()
