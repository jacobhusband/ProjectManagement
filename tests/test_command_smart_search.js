const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadSmartSearch() {
  const shellSource = fs.readFileSync(path.join(__dirname, "..", "industry-shell.js"), "utf8");
  const projectsSource = fs.readFileSync(path.join(__dirname, "..", "industry-projects.js"), "utf8");

  const context = vm.createContext({ console });

  const captionsMatch = shellSource.match(/const INDUSTRY_TOOL_CAPTIONS = Object\.freeze\(\{[\s\S]*?\}\);/);
  assert.ok(captionsMatch, "INDUSTRY_TOOL_CAPTIONS");
  vm.runInContext(captionsMatch[0], context);

  const constNames = [
    "COMMAND_DOCK_STOPWORDS",
    "COMMAND_DOCK_LEMMAS",
    "COMMAND_DOCK_INTENTS",
  ];
  for (const name of constNames) {
    const match = projectsSource.match(new RegExp(`^const ${name} = (?:Object\\.freeze\\(\\{[\\s\\S]*?^\\}\\);|new Set\\(\\[[\\s\\S]*?^\\]\\);)`, "m"));
    assert.ok(match, name);
    vm.runInContext(match[0], context);
  }

  const fnNames = [
    "parseCommandDockQuery",
    "isCommandDockTargetItem",
    "commandDockWithinOneEdit",
    "normalizeCommandQueryText",
    "stemCommandToken",
    "tokenizeCommandForSmartSearch",
    "getCommandDockItemDescription",
    "buildCommandDockIntentProfile",
    "buildCommandDockStemDocFreq",
    "smartStemMatchesVocab",
    "smartPhraseMatched",
    "scoreCommandDockTargetMatch",
    "evaluateCommandDockSmartMatch",
    "scoreCommandDockMatch",
    "pickSuggestedTool",
  ];
  for (const name of fnNames) {
    const match = projectsSource.match(new RegExp(`^function ${name}\\([^]*?^}(?!\\))`, "m"));
    assert.ok(match, name);
    vm.runInContext(match[0], context);
  }
  return context;
}

function sampleCatalog() {
  return [
    { key: "status:In progress", label: "In progress", kind: "status", group: "status" },
    { key: "status:Waiting", label: "Waiting", kind: "status", group: "status" },
    { key: "status:Pending Review", label: "Pending Review", kind: "status", group: "status" },
    { key: "status:On hold", label: "On hold", kind: "status", group: "status" },
    { key: "status:Complete", label: "Complete", kind: "status", group: "status" },
    { key: "status:Delivered", label: "Delivered", kind: "status", group: "status" },
    { key: "set-due-date", label: "Set due date", search: "set due date change deadline reschedule shift clear date", group: "deliverable" },
    { key: "add-to-timesheet", label: "Add to Timesheet", search: "add to timesheet log time hours day", group: "deliverable" },
    { key: "add-deliverable", label: "Add Deliverable", search: "add deliverable new create deliverable description deadline", scope: "project", group: "project" },
    { key: "rename-deliverable", label: "Rename deliverable", search: "rename deliverable edit title name", group: "deliverable" },
    { key: "duplicate-deliverable", label: "Duplicate deliverable", search: "duplicate deliverable copy clone", group: "deliverable" },
    { key: "pin", label: "Pin deliverable", group: "deliverable" },
    { key: "notes", label: "Open project notes", scope: "project", group: "project" },
    { key: "ask-ai-assistant", label: "Ask AI Assistant", search: "ask ai assistant claude codex antigravity chat agent", scope: "project", group: "project" },
    { key: "folder", label: "Open project folder", scope: "project", group: "project" },
    { key: "edit-project", label: "Edit project", scope: "project", group: "project" },
    { key: "delete", label: "Delete deliverable", danger: true, group: "deliverable" },
    { key: "quick:openLatestPdf", label: "Open Latest Electrical Set", group: "quick-access" },
    { key: "quick:openLatestArchSet", label: "Open Latest Arch Set", group: "quick-access" },
    { key: "tool:toolOpenCadFiles", label: "Open Sheets", group: "tools-all" },
    { key: "tool:toolTitleblock", label: "Open titleblock", group: "tools-all" },
    { key: "tool:toolOpenServerFolder", label: "Open server project folder", scope: "project", group: "tools-all" },
    { key: "tool:toolStartProject", label: "Start Project", group: "tools-all" },
    { key: "tool:toolCleanDrawings", label: "Clean Drawings", group: "tools-all" },
    { key: "tool:toolPublishDwgs", label: "Publish", group: "tools-all" },
    { key: "tool:toolPublishPartial", label: "Partial Print", search: "partial print publish selected sheets", group: "tools-all" },
    { key: "tool:toolManageLayers", label: "Modify XREFs & Layers", group: "tools-all" },
    { key: "tool:toolCleanXrefs", label: "Prepare New Backgrounds", group: "tools-all" },
    { key: "tool:toolWireSizer", label: "Wire Sizer", group: "tools-all" },
    { key: "tool:toolPanelScheduleStudio", label: "Panel Schedule AI Studio", group: "tools-all" },
    { key: "tool:toolBackupDrawings", label: "Save Backup", group: "tools-all" },
    { key: "tool:toolCopyProjectLocally", label: "Work Locally", group: "tools-all" },
    { key: "tool:toolSubmittal", label: "Submittal", group: "ai-review" },
    { key: "tool:toolRFI", label: "RFI", group: "ai-review" },
    { key: "tool:toolCreateNarrativeTemplate", label: "Narrative", group: "ai-review" },
    { key: "tool:toolCreatePlanCheckTemplate", label: "Plan Check", group: "ai-review" },
  ];
}

function rankCommands(ctx, rawQuery, catalog = sampleCatalog()) {
  const { query, tokens } = ctx.parseCommandDockQuery(rawQuery);
  const docFreq = ctx.buildCommandDockStemDocFreq(catalog);
  return catalog
    .map((item) => ({
      item,
      ...ctx.evaluateCommandDockSmartMatch(item, query, tokens, docFreq),
    }))
    .filter((entry) => Number.isFinite(entry.score))
    .sort((a, b) => a.score - b.score);
}

test("infers Modify XREFs & Layers for layer freeze/thaw/hide/delete and XREF repair queries", () => {
  const ctx = loadSmartSearch();
  const queries = [
    "freeze a layer",
    "freeze layer",
    "how do i freeze a layer",
    "i want to freeze a layer on my drawings",
    "freezing ceiling grid layers",
    "thaw a layer",
    "unfreeze layer",
    "turn off a layer",
    "turn off ceiling layer",
    "layers off",
    "hide layers",
    "hide a-grid",
    "delete a layer",
    "remove layer",
    "fix broken xref",
    "repath x-refs",
    "frezze a layr",
  ];
  for (const q of queries) {
    const ranked = rankCommands(ctx, q);
    assert.ok(ranked.length > 0, `expected match for "${q}"`);
    assert.equal(ranked[0].item.key, "tool:toolManageLayers", `top match for "${q}" was ${ranked[0].item.label}`);
    assert.equal(ranked[0].kind, "inferred", `expected inferred kind for "${q}"`);
    assert.ok(ranked[0].reason.toLowerCase().includes("freeze"), `expected helpful description for "${q}"`);
  }
});

test("delete a layer recommends Modify XREFs & Layers and never Delete deliverable", () => {
  const ctx = loadSmartSearch();
  const ranked = rankCommands(ctx, "delete a layer");
  assert.equal(ranked[0]?.item.key, "tool:toolManageLayers");
  assert.equal(ranked.some((r) => r.item.key === "delete"), false);

  const deleteDeliverable = rankCommands(ctx, "delete deliverable");
  assert.equal(deleteDeliverable[0]?.item.key, "delete");
});

test("infers the right CAD, review, and project commands from natural-language phrasing", () => {
  const ctx = loadSmartSearch();
  const cases = [
    ["make one pdf from my layouts", "tool:toolPublishDwgs"],
    ["plot drawings to pdf", "tool:toolPublishDwgs"],
    ["print selected sheets", "tool:toolPublishPartial"],
    ["print one sheet", "tool:toolPublishPartial"],
    ["clean cad for release", "tool:toolCleanDrawings"],
    ["update architectural backgrounds", "tool:toolCleanXrefs"],
    ["open dwgs in autocad", "tool:toolOpenCadFiles"],
    ["open titleblock", "tool:toolTitleblock"],
    ["update title block date", "tool:toolTitleblock"],
    ["open server project folder", "tool:toolOpenServerFolder"],
    ["open server folder", "tool:toolOpenServerFolder"],
    ["server directory", "tool:toolOpenServerFolder"],
    ["network folder", "tool:toolOpenServerFolder"],
    ["set up new project templates", "tool:toolStartProject"],
    ["new project", "tool:toolStartProject"],
    ["sync local copy", "tool:toolCopyProjectLocally"],
    ["archive drawings before changes", "tool:toolBackupDrawings"],
    ["calculate voltage drop", "tool:toolWireSizer"],
    ["vd", "tool:toolWireSizer"],
    ["conduit fill", "tool:toolWireSizer"],
    ["extract panel schedule from photo", "tool:toolPanelScheduleStudio"],
    ["review lighting cut sheets", "tool:toolSubmittal"],
    ["answer contractor question", "tool:toolRFI"],
    ["draft revision narrative", "tool:toolCreateNarrativeTemplate"],
    ["respond to permit comments", "tool:toolCreatePlanCheckTemplate"],
    ["pcc", "tool:toolCreatePlanCheckTemplate"],
    ["open latest arch pdf", "quick:openLatestArchSet"],
    ["push back deadline", "set-due-date"],
    ["log hours", "add-to-timesheet"],
    ["show in file explorer", "folder"],
    ["open scratchpad", "notes"],
    ["put on hold", "status:On hold"],
    ["mark as done", "status:Complete"],
    ["sent to client", "status:Delivered"],
  ];
  for (const [query, expectedKey] of cases) {
    const ranked = rankCommands(ctx, query);
    assert.ok(ranked.length > 0, `expected match for "${query}"`);
    assert.equal(
      ranked[0].item.key,
      expectedKey,
      `for "${query}", expected ${expectedKey} but got ${ranked[0].item.key} (${ranked[0].item.label})`
    );
  }
});

test("direct label matches outrank inferred matches and avoid false positives on gibberish", () => {
  const ctx = loadSmartSearch();
  const pub = rankCommands(ctx, "publish");
  assert.equal(pub[0].item.key, "tool:toolPublishDwgs");
  assert.equal(pub[0].score, 0);
  assert.equal(pub[0].kind, "direct");

  const prefix = rankCommands(ctx, "pub");
  assert.equal(prefix[0].item.key, "tool:toolPublishDwgs");
  assert.equal(prefix[0].kind, "direct");

  const addWithArg = rankCommands(ctx, "add deliverable CD90");
  assert.equal(addWithArg[0].item.key, "add-deliverable");

  for (const noise of ["slow request", "xyzzy foobar", "banana smoothie"]) {
    const ranked = rankCommands(ctx, noise);
    assert.equal(ranked.length, 0, `expected no local match for "${noise}", got ${ranked[0]?.item.label}`);
  }
});

test("target items (# search) stay literal + 1-edit without semantic expansion", () => {
  const ctx = loadSmartSearch();
  const projects = [
    { key: "project:250421", kind: "project", label: "BofA Burbank", search: "250421 BofA Burbank Gensler" },
    { key: "project:251406", kind: "project", label: "BofA Peppertree Plaza", search: "251406 BofA Peppertree Plaza" },
    { key: "project:260101", kind: "project", label: "Maggie's", search: "260101 Maggie's" },
    { key: "project:260102", kind: "project", label: "Chick-fil-A", search: "260102 Chick-fil-A" },
  ];
  const { query, tokens } = ctx.parseCommandDockQuery("#250421");
  const hit = ctx.evaluateCommandDockSmartMatch(projects[0], query, tokens);
  const miss = ctx.evaluateCommandDockSmartMatch(projects[1], query, tokens);
  assert.ok(Number.isFinite(hit.score));
  assert.equal(miss.score, Infinity);

  const maggiesParsed = ctx.parseCommandDockQuery("#Maggies");
  const maggieHit = ctx.evaluateCommandDockSmartMatch(projects[2], maggiesParsed.query, maggiesParsed.tokens);
  assert.equal(maggieHit.score, 0);

  const cfaParsed = ctx.parseCommandDockQuery("#chickfila");
  const cfaHit = ctx.evaluateCommandDockSmartMatch(projects[3], cfaParsed.query, cfaParsed.tokens);
  assert.equal(cfaHit.score, 0);
});
