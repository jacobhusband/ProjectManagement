const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ channel: "msedge" });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    page.on("pageerror", error => console.error(error.message));
    await page.addInitScript(() => {
      document.addEventListener("DOMContentLoaded", () => {
        window.calls = [];
        window.pywebview = { api: new Proxy({
          get_tasks: async () => [],
          get_user_settings: async () => ({ onboardingComplete: true, showSetupHelp: false }),
          suggest_command_tool: async (query, tools) => {
            window.calls.push({ query, tools });
            if (query === "slow request") await new Promise(resolve => window.finish = resolve);
            return tools.map(t => t.startsWith("Publish —") ? 0.96 : 0);
          },
        }, { get: (api, key) => api[key] || (async () => ({ status: "success" })) }) };
        window.dispatchEvent(new Event("pywebviewready"));
      });
    });
    await page.goto(pathToFileURL(process.cwd() + "/index.html").href);
    const input = page.locator("#commandDock .cmd-search");
    const recommended = page.locator('#commandDock .cmd-item.is-active').filter({ hasText: "Recommended" });
    const suggested = page.locator('#commandDock .cmd-item.is-active').filter({ hasText: "Suggested" });
    await input.fill("freeze a layer");
    await recommended.waitFor();
    assert.equal(await recommended.getAttribute("data-command-key"), "tool:toolManageLayers");
    await input.fill("make one pdf from my layouts");
    await recommended.waitFor();
    assert.equal(await recommended.getAttribute("data-command-key"), "tool:toolPublishDwgs");
    await input.fill("bundle sheets for bluebeam review");
    await suggested.waitFor();
    assert.equal(await suggested.getAttribute("data-command-key"), "tool:toolPublishDwgs");
    assert.deepEqual(await page.evaluate(() => {
      const tools = [{ label: "literal", matchScore: 1 }, { label: "semantic", matchScore: Infinity }];
      const pick = scores => pickSuggestedTool(tools, scores)?.label || null;
      return [pick([0.8, 0.9]), pick([0, 0.74]), pick([0.8, 0.98]), pick([0, 1.2])];
    }), ["literal", null, null, null]);
    await input.fill("slow request");
    await page.waitForFunction(() => !!window.finish);
    await input.fill("#project");
    await page.evaluate(() => window.finish());
    await page.waitForTimeout(1500);
    assert.equal(await suggested.count(), 0);
    await input.fill("publish");
    await page.waitForTimeout(1500);
    assert.equal(await page.evaluate(() => calls.length), 2);
    await input.fill("pub");
    await input.press("ArrowDown");
    await page.waitForTimeout(1500);
    assert.equal(await page.evaluate(() => calls.length), 2);
    await input.fill("make one pdf from my layouts");
    await input.press("Escape");
    await page.waitForTimeout(800);
    assert.equal(await page.evaluate(() => calls.length), 2);
    await input.fill("pub");
    await suggested.waitFor();
    await page.locator(".cmd-foot input[type=checkbox]").uncheck();
    await input.fill("make one pdf from my layouts");
    await page.waitForTimeout(800);
    assert.equal(await page.evaluate(() => calls.length), 3);
    console.log("Command tool suggestions passed");
  } finally {
    await browser.close();
  }
})();
