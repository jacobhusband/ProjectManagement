// Exercise the real command dock against an in-memory project list, without a native bridge.
const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const path = require("node:path");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined,
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.setDefaultTimeout(4000);
    await page.route("https://**/*", route => route.abort());
    await page.addInitScript(() => {
      document.addEventListener("DOMContentLoaded", () => {
        const projects = Array.from({ length: 12 }, (_, i) => ({
          id: String(260500 + i), name: "Sample project " + i, path: "C:/Sample/" + i,
          deliverables: [{ id: "dlv_" + i, name: "Permit drawings " + i, status: "In progress" }],
        }));
        window.pywebview = { api: new Proxy({
          get_tasks: async () => projects,
          get_user_settings: async () => ({ onboardingComplete: true, showSetupHelp: false }),
        }, { get: (api, key) => api[key] || (async () => ({ status: "success" })) }) };
        window.dispatchEvent(new Event("pywebviewready"));
      });
    });
    await page.goto(pathToFileURL(path.resolve(__dirname, "../index.html")).href);
    await page.locator("#tbody .reg-row").first().waitFor();
    const dock = page.locator("#commandDock");
    const input = dock.locator(".cmd-search");
    const toggle = dock.locator(".cmd-expand");
    const browse = dock.locator(".cmd-browse");
    const action = key => dock.locator('[data-command-key="' + key + '"]');
    const visibleGroups = () => dock.locator(".cmd-group:visible .cmd-group-label").allTextContents();
    const colors = new Set();
    for (const theme of ["light", "dark"]) {
      await page.evaluate(t => { document.documentElement.dataset.theme = t; }, theme);
      await toggle.click();
      await page.waitForFunction(() => {
        const bg = s => getComputedStyle(document.querySelector(s)).backgroundColor;
        return bg(".app-header") === bg("#commandDock");
      });
      colors.add(await dock.evaluate(n => getComputedStyle(n).backgroundColor));
      assert.deepEqual(await visibleGroups(), ["Projects", "Project actions", "Tools", "AI review"]);
      assert.equal(await dock.locator(".cmd-item--project:visible").count(), 5);
      assert.equal(await action("tool:toolPublishDwgs").locator(".cmd-key-hint").textContent(), "2");
      await dock.locator(".cmd-group--tools-all .cmd-group-label").click();
      assert.deepEqual(await visibleGroups(), ["Tools"]);
      assert.ok(await action("tool:toolManageLayers").isVisible());
      await browse.click();
      await browse.click();
      assert.ok((await visibleGroups()).includes("Quick access"));
      await input.fill("2");
      assert.equal(await dock.locator(".cmd-item.is-active").getAttribute("data-command-key"), "hotkey:2");
      await input.fill("#260511");
      await input.press("Enter");
      assert.match(await dock.locator(".cmd-context").textContent(), /260511/);
      assert.deepEqual(await visibleGroups(), ["Status", "Deliverable", "Tools", "AI review"]);
      await browse.click();
      await action("add-deliverable").click();
      assert.ok(await dock.locator(".cmd-prompt-view").isVisible());
      assert.equal(await browse.isVisible(), false);
      assert.equal(await dock.locator(".cmd-body").isVisible(), false);
      await input.press("Escape");
      assert.equal(await dock.locator(".cmd-dock-body").isVisible(), false);
      await page.keyboard.press("Control+k");
      assert.equal(await dock.locator(".cmd-item--project:visible").first().getAttribute("data-command-key"), "project:260511");
      for (const width of [2556, 1440, 960, 700, 390, 320]) {
        await page.setViewportSize({ width, height: 850 });
        assert.ok(await dock.locator(".cmd-body, .cmd-foot, .cmd-dock-bar").evaluateAll(
          nodes => nodes.every(n => n.scrollWidth <= n.clientWidth + 1)
        ), "Overflow at " + width);
      }
      await page.setViewportSize({ width: 1440, height: 900 });
      await input.press("Escape");
    }
    assert.equal(colors.size, 2);
    await input.click();
    await dock.locator(".cmd-group--project .cmd-group-label").click();
    await action("add-deliverable").click();
    assert.ok(await dock.locator(".cmd-pending").isVisible());
    await dock.locator(".cmd-item--project:visible").first().click();
    assert.ok(await dock.locator(".cmd-prompt-view").isVisible());
    await input.press("Escape");
    await toggle.click();
    await action("project:260511").click();
    await action("status:Waiting").click();
    await page.waitForFunction(() => getDeliverablePrimaryStatus(db.find(p => p.id === "260511").deliverables[0]) === "Waiting");
    assert.deepEqual(errors, []);
    console.log("PASS: open shelf, both themes, group browsing, shortcuts, project selection and prompts");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
