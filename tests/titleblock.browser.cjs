const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ channel: "msedge" });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    await page.route("https://**", route => route.abort());
    await page.goto(pathToFileURL(process.cwd() + "/index.html").href, { waitUntil: "domcontentloaded" });
    const scope = await page.evaluate(() => {
      // The mocked bridge skips desktop startup, including dismissal of the loader.
      document.getElementById("appLoader").classList.add("hidden");
      window.opened = [];
      window.runTitleblock = (references, incomplete = false) => {
        window.pywebview = { api: {
          list_project_titleblocks: async ({discipline}) => {
            if (window.pauseScan) await new Promise(resolve => window.resumeScan = resolve);
            return { status: "success", folder: "C:/Project/Mechanical", discipline, references, incomplete };
          },
          open_project_cad_files: async (_, files) => {
            if (window.pauseOpen) await new Promise(resolve => window.resumeOpen = resolve);
            if (window.failOpen) return { status: "error", message: "AutoCAD is busy." };
            opened.push(...files);
            return { status: "success", message: "Opened" };
          },
        }};
        return launchSharedToolCard("toolTitleblock", {projectPath: "C:/Project", discipline: "Mechanical"});
      };
      return getCommandHotkeyOptions().find(item => item.label === "Open titleblock")?.scope;
    });
    assert.equal(scope, "project");
    const a = {path: "X-TB.dwg", titleblock: true};
    const b = {path: "Border.dwg", titleblock: true};
    const paper = {path: "Other.dwg", titleblock: false};
    const run = async (refs, incomplete = false) =>
      assert.ok(await page.evaluate(args => runTitleblock(...args), [refs, incomplete]));
    const idle = () => page.waitForFunction(() => !openingProjectCadFiles);
    const tray = page.locator("#activityTray");
    const status = () => page.evaluate(() => sortActivityItems(activityTrayState.items)[0].status);
    await page.evaluate(() => { window.pauseScan = window.pauseOpen = true; });
    await run([paper, a]);
    await tray.getByText(/Scanning a Mechanical sheet/).waitFor();
    assert.equal(await status(), "running");
    await page.evaluate(() => { window.pauseScan = false; resumeScan(); });
    await tray.getByText(/Opening X-TB.dwg in AutoCAD/).waitFor();
    await page.evaluate(() => { window.pauseOpen = false; resumeOpen(); });
    await idle();
    assert.equal(await status(), "success");
    await tray.getByText(/Opened X-TB.dwg/).waitFor();
    assert.deepEqual(await page.evaluate(() => opened), [a.path]);
    const dialog = page.locator("dialog.project-drawings");
    await page.evaluate(() => toggleActivityTrayCollapsed(true));
    await run([a, b, paper]);
    await dialog.waitFor();
    await tray.getByText(/Waiting for titleblock selection/).waitFor();
    assert.match(await dialog.innerText(), /Open titleblock/);
    assert.match(await dialog.innerText(), /Mechanical/);
    assert.equal(await dialog.getByRole("radio").count(), 2);
    await dialog.getByText(b.path, {exact:false}).click();
    await dialog.getByText("Open in AutoCAD").click();
    await idle();
    for (const [refs, partial] of [[[paper], false], [[a], true]]) {
      await run(refs, partial);
      await dialog.getByText("Cancel").click();
      await idle();
      assert.equal(await status(), "cancelled");
    }
    await run([]);
    await idle();
    assert.equal(await status(), "error");
    await tray.getByText(/No referenced titleblock found/).waitFor();
    await page.evaluate(() => window.failOpen = true);
    await run([a]);
    await idle();
    await tray.getByText(/AutoCAD is busy/).waitFor();
    assert.equal(await status(), "error");
    assert.deepEqual(await page.evaluate(() => opened), [a.path, b.path]);
  } finally {
    await browser.close();
  }
})();
