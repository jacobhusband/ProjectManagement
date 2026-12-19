import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML_PATH = REPO_ROOT / "index.html"
SPEC_PATH = REPO_ROOT / "ACIES Scheduler.spec"


class HeaderBrandingUiTests(unittest.TestCase):
    def test_header_and_loader_assets_exist(self):
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")

        self.assertTrue((REPO_ROOT / "assets" / "acies-engineering.png").is_file())
        self.assertEqual(2, html.count('src="assets/acies-engineering.png"'))
        self.assertNotIn("acies-modern-logo.png", html)

    def test_header_logo_has_accessible_name(self):
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")

        header_start = html.index('<div class="header-start">')
        header_end = html.index('<div class="header-center">')
        brand = html[header_start:header_end]

        self.assertIn('class="brand-mark supplied-logo"', brand)
        self.assertIn('aria-label="ACIES Engineering"', brand)
        self.assertIn('src="assets/acies-engineering.png"', brand)

    def test_loader_mark_is_decorative(self):
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")

        loader_start = html.index('id="appLoader"')
        loader_end = html.index('<header class="app-header">')
        loader = html[loader_start:loader_end]

        # The loader already announces itself as "Loading"; the mark inside it
        # must not add a second announcement.
        self.assertIn('class="brand-mark app-loader-mark supplied-logo"', loader)
        self.assertIn('src="assets/acies-engineering.png"', loader)
        self.assertNotIn("acies-modern-logo.png", loader)
        self.assertIn('aria-hidden="true"', loader)
        self.assertNotIn("aria-label=\"ACIES Engineering\"", loader)

    def test_version_in_settings_and_update_action_in_header(self):
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        header = html.split('<header class="app-header">', 1)[1].split('</header>', 1)[0]
        settings = html.split('<dialog id="settingsDlg"', 1)[1].split('</dialog>', 1)[0]
        self.assertIn('id="appUpdateBtn"', header)
        self.assertNotIn('id="versionChip"', header)
        self.assertIn('id="versionChip"', settings)
        self.assertIn('id="appVersionLabel"', settings)

    def test_header_logo_is_bundled(self):
        for path in (SPEC_PATH, REPO_ROOT / "build-config" / "ACIES Scheduler.spec",
                     REPO_ROOT / "build-config" / "build.ps1"):
            self.assertIn("acies-engineering.png", path.read_text(encoding="utf-8"))

    def test_spec_packages_logo_inside_assets_folder(self):
        spec = SPEC_PATH.read_text(encoding="utf-8")

        self.assertIn("('assets\\\\acies.png', 'assets')", spec)

    def test_window_icon_is_packaged_and_passed_to_pywebview(self):
        # main.py hands this icon to webview.start(); the frozen build must ship it.
        self.assertIn("('assets\\\\acies.ico', 'assets')", SPEC_PATH.read_text(encoding="utf-8"))
        main_source = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("APP_ICON_FILE_NAME = 'acies.ico'", main_source)
        self.assertIn("webview.start(icon=", main_source)
        self.assertIn("SetCurrentProcessExplicitAppUserModelID", main_source)

    def test_window_icon_is_square_with_taskbar_sizes(self):
        from PIL import Image

        icon = Image.open(REPO_ROOT / "assets" / "acies.ico")
        sizes = icon.info["sizes"]
        self.assertTrue(all(w == h for w, h in sizes))
        for size in (16, 24, 32, 48, 256):
            self.assertIn((size, size), sizes)


if __name__ == "__main__":
    unittest.main()
