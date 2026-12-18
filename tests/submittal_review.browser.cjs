const assert = require("node:assert/strict");
const fs = require("node:fs");
const { chromium } = require("playwright");
const source = fs.readFileSync("script.js", "utf8");
const extract = name => source.match(new RegExp("^function " + name + "\\([\\s\\S]*?^}\\r?$", "m"))[0];

(async () => {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    for (const path of ["styles.css", "industry.css", "modern-workspace.css", "deliverables-workspace.css"]) {
      await page.addStyleTag({ path });
    }
    await page.addScriptTag({ content: [extract("el"), extract("convertPath"),
      source.match(/const ACTIVITY_STATUS = Object.freeze\(\{[\s\S]*?\}\);/)[0],
      ...["renderActivityTray", "getActivityById", "getActivityStatusIcon", "getStoppedActivityLabel",
        "isRunningActivityStatus", "isTerminalActivityStatus", "isQueuedActivityStatus",
        "normalizeActivityTimestamp", "getActivityDisplayTitle", "getToolActivityLabel",
        "clampActivityProgress"].map(extract),
      source.slice(source.indexOf("function beginActivity("), source.indexOf("function acceptActivity(")),
      extract("getSharedToolLaunchEntry"), extract("launchSharedToolCard"), extract("initToolsRunsOnBar"),
      source.slice(source.indexOf("const SHARED_TOOL_LAUNCH_REGISTRY"), source.indexOf("function getSharedToolLaunchEntry(")),
      source.slice(source.indexOf("let submittalReviews ="), source.indexOf("function createDeliverableActionsDropdown("))].join("\n") });
    await page.evaluate(() => {
      window.toast = () => {};
      window.activityTrayState = { items: [] };
      const list = el("div");
      document.body.append(list);
      window.getActivityTrayElements = () => ({ tray: list, counts: {}, empty: {}, list });
      window.sortActivityItems = items => items;
      window.normalizeDwgComparePairs = () => [];
      window.toggleActivityTrayCollapsed = window.initActivityTray = window.syncActivityTimingTimer = () => {};
      window.canRerunActivity = window.canCancelActivity = window.canSavePublishedSetAs = () => false;
      window.formatActivityDateTime = window.formatActivityTimeShort = window.formatActivityTrayDuration = () => "";
      window.describeActivityFailure = message => message;
      window.upsertActivity = item => {
        const old = getActivityById(item.id);
        if (old) Object.assign(old, item);
        else activityTrayState.items.push(item);
        renderActivityTray();
        return item;
      };
      window.updateToolsRunsOnBar = () => {};
      window.getProjectActionFolderPath = () => "";
      window.db = [{ id: "123456", name: "Test", deliverables: [
        { id: "dlv", name: "Equipment", attachments: [{ target: "P:\\test.pdf" }] }
      ] }];
      window.getToolsTabSelectionLaunchContext = () => ({ projectId: "123456", deliverableId: "dlv" });
      document.body.append(el("button", { id: "toolRFI", textContent: "RFI" }));
      initToolsRunsOnBar();
      window.rows = [];
      window.pywebview = { api: {
        list_submittal_reviews: async () => structuredClone(rows),
        suggest_rfi_folder: async () => ({ folders: ["A", "B"], selected: "A", message: "Suggested by gemini-decision-2." }),
        list_rfi_files: async folder => [folder + "/Question.png", folder + "/Plan.pdf"],
        suggest_rfi_question: async ({ folder, confirmed }, name, candidates) => {
          window.checkedFolder = { folder, confirmed };
          return { selected: candidates[0], message: "Suggested from previews." };
        },
        suggest_review_references: async (pdf, root, focus, type, selection) => {
          window.referenceInput = { pdf, type, selection };
          return { message: "Suggested 2 references", files: [
            { kind: "Electrical", path: "E.pdf", label: "E.pdf" },
            { kind: "Survey", path: "Site.docx", label: "Site.docx" }
          ] };
        },
        pick_review_references: async () => ["Manual.pdf", "Manual.pdf"],
        start_submittal_review: async (project, deliverable, pdf, root, focus, agent, reviewType, selection, approved) => {
          window.approved = approved;
          window.selectionSent = selection;
          rows.unshift({ project, deliverable, pdf, root, focus, agent, reviewType, status: "running", id: reviewType, started: Date.now()/1000 });
          return rows[0];
        },
        open_submittal_review: async id => { window.openedReview = id; },
      } };
      window.openActivityHistoryPath = path => { window.openedReference = path; };
      window.showTest = () => launchSharedToolCard("toolSubmittal", getToolsTabSelectionLaunchContext());
      showTest();
    });
    await page.locator(".submittal-review textarea").fill("Check controls");
    await page.getByRole("button", { name: "Find references" }).click();
    await page.getByRole("button", { name: /Electrical · E.pdf/ }).click();
    assert.equal(await page.evaluate(() => window.openedReference), "E.pdf");
    await page.getByLabel("Include Site.docx").uncheck();
    await page.getByRole("button", { name: "Add files..." }).click();
    await page.getByLabel("AI provider").selectOption("claude");
    await page.getByText("Request review").click();
    await page.getByRole("dialog").waitFor({ state: "hidden" });
    await page.getByRole("progressbar", { name: "Submittal review" }).waitFor();
    assert.match(await page.evaluate(() => rows[0].focus), /Equipment.*\nCheck controls/);
    assert.equal(await page.evaluate(() => rows[0].agent), "claude");
    assert.deepEqual(await page.evaluate(() => window.approved), [
      { kind: "Electrical", path: "E.pdf" }, { kind: "Manual", path: "Manual.pdf" }
    ]);
    await page.evaluate(async () => {
      Object.assign(rows[0], { status: "ready", count: 2, missing: ["Prototype"],
        existingReferences: ["ExistingConditions/Survey_01_Site Survey.pdf", "ExistingConditions/AsBuilt_02_E1.pdf"],
        referenceWarnings: ["As-built CAD files found. DWGs were not reviewed."] });
      await refreshSubmittalReviews();
      showTest();
    });
    await page.getByRole("dialog").getByText("Missing references: Prototype").waitFor();
    await page.getByText("Existing condition references supplied (2)").click();
    await page.getByText("AsBuilt_02_E1.pdf").waitFor();
    await page.getByText(/DWGs were not reviewed/).waitFor();
    assert.equal(await page.evaluate(() => window.openedReview), "Submittal");
    await page.evaluate(() => { window.openedReview = null; });
    await page.getByRole("dialog").getByText("Open review · 2 proposed markups").click();
    assert.equal(await page.evaluate(() => window.openedReview), "Submittal");
    await page.getByText("Close", { exact: true }).click();
    await page.locator("#toolRFI").press("Enter");
    await page.getByRole("dialog", { name: "RFI review" }).waitFor();
    await page.getByLabel("Open in ACIES PDF Editor when ready").uncheck();
    const request = page.getByText("Request review");
    const confirm = page.getByLabel("I confirm this is the correct RFI folder");
    await page.getByLabel("RFI question file").selectOption("A/Question.png");
    assert.equal(await request.isDisabled(), true);
    await confirm.check();
    assert.equal(await request.isEnabled(), true);
    assert.equal(await page.evaluate(() => window.checkedFolder), undefined);
    await page.getByRole("combobox", { name: "RFI folder" }).selectOption("B");
    assert.equal(await confirm.isChecked(), false);
    assert.equal(await request.isDisabled(), true);
    await confirm.check();
    await page.getByText("Suggested from previews.").waitFor();
    assert.deepEqual(await page.evaluate(() => window.checkedFolder), { folder: "B", confirmed: true });
    assert.equal(await page.getByLabel("RFI question file").inputValue(), "B/Question.png");
    await page.getByLabel("RFI question file").selectOption("B/Plan.pdf");
    await page.getByLabel("RFI question file").selectOption("B/Question.png");
    await page.getByText("Include additional PDFs or screenshots").click();
    await page.getByLabel("Plan.pdf").check();
    await page.getByRole("button", { name: "Find references" }).click();
    assert.deepEqual(await page.evaluate(() => window.referenceInput.selection.additional), ["B/Plan.pdf"]);
    await page.getByLabel("Include E.pdf").uncheck();
    await page.getByLabel("Include Site.docx").uncheck();
    await page.getByText("Request review").click();
    await page.getByRole("dialog").waitFor({ state: "hidden" });
    await page.getByRole("progressbar", { name: "RFI review" }).waitFor();
    assert.equal(await page.evaluate(() => rows[0].reviewType), "RFI");
    assert.deepEqual(await page.evaluate(() => window.approved), []);
    assert.deepEqual(await page.evaluate(() => window.selectionSent),
      { confirmed: true, folder: "B", additional: ["B/Plan.pdf"] });
    await page.evaluate(async () => {
      Object.assign(rows[0], { status: "ready", count: 1 });
      await refreshSubmittalReviews();
    });
    assert.equal(await page.evaluate(() => window.openedReview), "Submittal");
    await page.locator(".activity-card").filter({ hasText: "RFI review" }).getByText("Open review").click();
    assert.equal(await page.evaluate(() => window.openedReview), "RFI");
    await page.evaluate(async () => {
      rows.unshift({ ...rows[0], id: "recovered", status: "running" });
      await refreshSubmittalReviews();
      rows[0].status = "failed";
      rows[0].message = "Review interrupted";
      await refreshSubmittalReviews();
    });
    await page.getByText("Review interrupted").waitFor();
    assert.equal(await page.getByRole("progressbar").count(), 0);
    await page.addScriptTag({ content: extract("chooseTemplateReferences") });
    for (const kind of ["Narrative", "Plan Check"]) {
      await page.evaluate(kind => {
        window.pywebview.api.draft_template = async (...args) => {
          window.draftInputs = args;
          return { items: [{ sheet: "E1" }] };
        };
        window.pywebview.api.template_references = async (root, type, notes) => ({
          message: [root, type, notes].join(" "),
          files: [{ kind: "Electrical", label: "E1.pdf", path: "Project/E1.pdf" },
            { kind: "Other", label: "skip.pdf", path: "Project/skip.pdf" }]
        });
        window.openActivityHistoryPath = path => { window.viewed = path; };
        window.created = chooseTemplateReferences("Project", kind, "");
      }, kind);
      const panel = page.getByRole("dialog", { name: kind, exact: true });
      await panel.getByLabel("Review scope").fill("Check LP");
      await panel.getByRole("button", { name: "Find references" }).click();
      await panel.getByText("Project " + kind + " Check LP").waitFor();
      await panel.getByText("Electrical - E1.pdf").click();
      assert.equal(await page.evaluate(() => window.viewed), "Project/E1.pdf");
      await panel.getByLabel("Include skip.pdf").uncheck();
      await panel.getByLabel("Drafting provider").selectOption("claude");
      await panel.getByRole("button", { name: "Draft in Word" }).click();
      assert.deepEqual(await page.evaluate(() => window.draftInputs), [kind, "Check LP", "", ["Project/E1.pdf"], "claude"]);
      assert.deepEqual(await page.evaluate(() => window.created), { draft: { items: [{ sheet: "E1" }] } });
    }
    console.log("Review dialog passed");
  } finally {
    await browser.close();
  }
})();
