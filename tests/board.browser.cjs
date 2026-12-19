const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch({ channel: "msedge" });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 850 } });
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => {
      const rows = Array.from({ length: 24 }, (_, i) => ({
        name: "Sample, 10 Main Street, Newark, CA", id: String(260500 + i),
        localProjectPath: "C:\\Local Projects\\" + (260500 + i),
        path: "C:\\Server\\" + (260500 + i),
        deliverables: [{
          id: "dlv_" + i, name: "Permit drawings " + i,
          due: new Date().toLocaleDateString("en-US"),
          status: i < 6 ? "In progress" : i === 6 ? "Pending Review" : "Complete",
        }],
      }));
      rows[0].deliverables.push({ ...rows[0].deliverables[0], id: "dlv_second", name: "Second" });
      document.addEventListener("DOMContentLoaded", () => {
        window.openedFolders = [];
        window.pywebview = { api: new Proxy({
          open_path: async path => { window.openedFolders.push(path); return { status: "success" }; },
          open_project_directory: async kind => { window.openedFolders.push(kind); return { status: "success" }; },
          get_tasks: async () => rows,
          get_user_settings: async () => ({ onboardingComplete: true, showSetupHelp: false, hideEmptyProjectColumns: true }),
        }, { get: (api, key) => api[key] || (async () => ({ status: "success" })) }) };
        window.dispatchEvent(new Event("pywebviewready"));
      });
    });
    await page.goto(pathToFileURL(process.cwd() + "/index.html").href);
    await page.locator("#tbody .reg-row").first().waitFor();
    await page.click("#viewToggleCard");
    const board = page.locator("#projectsCardView");
    const card = board.locator(".plate-card").first();
    await card.waitFor();
    const byId = id => board.locator(`[data-deliverable-id="${id}"]`);
    const notes = id => byId(id).locator(".plate-notes");
    const sync = id => byId(id).locator(".plate-sync-toggle");
    assert.equal(await page.locator(".cmd-work-locally").isVisible(), false);
    assert.equal(await notes("dlv_0").textContent(), "0");
    await notes("dlv_0").click();
    await page.fill("#projectNotesTextarea", "First line\n\n   \nSecond line\nThird line\n");
    await page.click("#projectNotesSaveBtn");
    for (const id of ["dlv_0", "dlv_second", "dlv_1"]) {
      assert.equal(await notes(id).textContent(), id === "dlv_1" ? "0" : "3");
    }
    await notes("dlv_second").click();
    await page.fill("#projectNotesTextarea", "Unsaved edit");
    await page.click("#projectNotesCancelBtn");
    assert.equal(await notes("dlv_0").textContent(), "3");
    await byId("dlv_0").hover();
    await sync("dlv_0").click();
    for (const id of ["dlv_0", "dlv_second", "dlv_1"]) {
      assert.equal(await sync(id).getAttribute("aria-pressed"), String(id !== "dlv_1"));
    }
    const firstTitle = byId("dlv_0").locator(".plate-title");
    await firstTitle.click();
    await sync("dlv_second").click();
    await firstTitle.press("Enter");
    await firstTitle.click({ button: "right" });
    await page.getByRole("button", { name: "Open server folder", exact: true }).click();
    assert.deepEqual(await page.evaluate(() => window.openedFolders), ["local", "C:\\Server\\260500", "C:\\Server\\260500"]);
    assert.equal(await sync("dlv_0").getAttribute("aria-pressed"), "false");
    const headers = () => board.locator(".kanban-column__header").evaluateAll(
      nodes => nodes.map(node => node.getBoundingClientRect().top));
    const top = await headers();
    assert.equal(top.length, 3);
    await board.evaluate(node => { node.scrollTop = node.scrollHeight; });
    assert.ok(await board.evaluate(node => node.scrollTop > 0));
    assert.deepEqual(await headers(), top);
    await board.evaluate(node => { node.scrollTop = 0; });
    const toggle = board.locator(".kanban-column--complete .board-collapse");
    await toggle.click();
    await page.click("#viewToggleList");
    await page.click("#viewToggleCard");
    assert.equal(await toggle.getAttribute("aria-expanded"), "false");
    await toggle.click();
    let previous = Infinity;
    for (const density of ["comfortable", "compact", "minimal"]) {
      await page.selectOption("#boardDensity", density);
      assert.equal(await notes("dlv_second").evaluate(node => getComputedStyle(node).opacity), "1");
      assert.equal(await notes("dlv_second").textContent(), "3");
      const height = (await card.boundingBox()).height;
      assert.ok(height < previous);
      previous = height;
    }
    await page.selectOption("#boardDensity", "comfortable");
    await card.locator(".plate-title").click({ button: "right" });
    await page.locator(".deliverable-quick-popover").waitFor();
    await page.keyboard.press("Escape");
    await card.locator(".plate-deadline").click();
    await page.locator("#inlineCalendarPicker").waitFor();
    await page.evaluate(() => closeInlineCalendar());
    await card.hover();
    await card.locator(".plate-more").click();
    await page.locator(".deliverable-quick-popover").getByRole("button", { name: "Rename" }).click();
    await card.locator(".reg-code-input").waitFor();
    await page.keyboard.press("Escape");
    const id = await card.getAttribute("data-deliverable-id");
    await card.dblclick({ position: { x: 8, y: 28 } });
    await page.waitForFunction(id => document.activeElement.closest(".deliverable-card.is-expanded")?.dataset.deliverableId === id, id);
    await page.evaluate(() => document.getElementById("editDlg").close());
    await card.dragTo(board.locator(".kanban-column--pending-review .kanban-column__header"));
    await board.locator('.kanban-column--pending-review [data-deliverable-id="' + id + '"]').waitFor();
    await page.evaluate(() => {
      setDeliverablePinnedState(db[0].deliverables[0], true);
      db[1].deliverables[0].due = "";
      render();
    });
    for (const key of ["pinned", "nodate"]) {
      const lane = board.locator('[data-column-key="' + key + '"]');
      await lane.locator(".plate-card").first().scrollIntoViewIfNeeded();
      await lane.locator(".plate-project .reg-stamp").first().waitFor();
      if (key === "nodate") {
        const deadline = lane.locator(".plate-deadline").first();
        assert.equal(await deadline.textContent(), "Set date");
        await deadline.click();
        await page.locator("#inlineCalendarPicker").waitFor();
      }
    }
    assert.deepEqual(errors, []);
    console.log("Board interactions passed");
  } finally {
    await browser.close();
  }
})();
