const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ channel: "msedge" });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
    page.setDefaultTimeout(5000);
    await page.route("https://**", route => route.abort());
    await page.goto(pathToFileURL(process.cwd() + "/index.html").href, { waitUntil: "domcontentloaded" });
    await page.evaluate(() => {
      initEventListeners();
      openCopyProjectLocallyDialog({
        status: "success",
        projectName: "Mission Plaza",
        serverProjectPath: "S:\\Projects\\Mission Plaza",
        localProjectPath: "C:\\Local Projects\\Mission Plaza",
        folderOptions: ["Electrical", "Civil", "Xrefs"].map(name => ({
          name, sizeBytes: 1048576, sizeStatus: "available",
        })),
      });
    });
    const dialog = page.locator("#copyProjectLocallyDlg");
    const checkLayout = async () => {
      assert.equal(await dialog.locator("[hidden]:visible").count(), 0);
      for (const part of [dialog, dialog.locator(".modal-body"), dialog.locator(".local-project-manager-list")]) {
        assert.ok(await part.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
      }
    };
    await dialog.waitFor();
    await checkLayout();
    assert.equal(await dialog.locator(".modal-footer button:visible").count(), 2);
    assert.equal(await dialog.locator("#localManagerProject").textContent(), "Mission Plaza");
    const summary = dialog.locator("#localProjectManagerFooterSummary");
    const before = await summary.textContent();
    await dialog.locator(".copy-project-locally-row-main").filter({ hasText: "Civil" }).click();
    assert.notEqual(await summary.textContent(), before);

    await page.setViewportSize({ width: 540, height: 680 });
    await page.evaluate(() => {
      document.documentElement.dataset.theme = "dark";
      const state = copyProjectLocallyDialogState;
      state.projectName = "Mission Plaza ".repeat(10);
      state.serverProjectPath += "\\Project Folder".repeat(10);
      state.localProjectExists = true;
      state.syncReviewVisible = true;
      state.sync.previewLoaded = true;
      state.sync.candidateFiles = [{
        relativePath: "Electrical\\Power Plan.dwg", selected: true, changeType: "newer",
      }];
      renderCopyProjectLocallyDialog();
    });
    await checkLayout();
    assert.match(await dialog.locator("#localManagerStep").textContent(), /to the server/);
    await page.evaluate(() => {
      copyProjectLocallyDialogState.comparisonSummary = {
        conflictCandidateCount: 1,
        conflictCandidates: [{ relativePath: "Electrical\\Power Plan.dwg" }],
      };
      renderCopyProjectLocallyDialog();
    });
    await checkLayout();
    assert.ok(await dialog.locator(".local-project-manager-conflict-card").isVisible());
    assert.ok(await dialog.locator("#localProjectManagerSyncBtn").isDisabled());
    await page.evaluate(() => {
      copyProjectLocallyDialogState.copyLoadErrorMessage = "Project folder unavailable";
      renderCopyProjectLocallyDialog();
    });
    await checkLayout();
    assert.ok(await dialog.locator("#localProjectManagerBrowseServerPathBtn").isVisible());
    assert.deepEqual(await dialog.locator(".modal-footer button:visible").allTextContents(), ["Cancel"]);
    assert.ok(await summary.isHidden());
  } finally {
    await browser.close();
  }
})();

