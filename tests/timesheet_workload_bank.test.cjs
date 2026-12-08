const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const scriptSource = fs
  .readFileSync(path.join(__dirname, "..", "script.js"), "utf8")
  .replace(/\r\n/g, "\n");
const indexHtml = fs.readFileSync(
  path.join(__dirname, "..", "index.html"),
  "utf8"
);

function extractFunction(name) {
  const match = scriptSource.match(
    new RegExp(`^(?:async )?function ${name}\\([\\s\\S]*?^}$`, "m")
  );
  assert.ok(match, `Missing function ${name}`);
  return match[0];
}

function createHarness(overrides = {}) {
  let savedCount = 0;
  let renderedCount = 0;
  const toasts = [];
  const context = vm.createContext({
    Date,
    Math,
    Number,
    String,
    Array,
    Boolean,
    Set,
    Map,
    Error,
    console,
    MAX_HOURS_PER_DAY: 24,
    MAX_BANK_ENTRY_HOURS: 999,
    WORKLOAD_BANK_DAY_ORDER: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
    WFH_SUFFIX: " - WFH",
    timesheetDb: { weeks: {}, expenses: {}, bank: { entries: [] }, lastModified: "before" },
    activeTimesheetSubtab: "weekly",
    activeWorkloadBankFilter: "available",
    userSettings: { defaultPmInitials: "JH" },
    getDisciplineFunction: () => "E",
    saveTimesheets: async () => {
      savedCount += 1;
      return true;
    },
    renderTimesheets: () => {
      renderedCount += 1;
    },
    renderWorkloadBank: () => {},
    toast: (msg) => toasts.push(msg),
    ...overrides,
  });

  const functionNames = [
    "getWeekStartDate",
    "formatWeekKey",
    "formatWeekDisplay",
    "formatDateForInputLocal",
    "getDefaultPmInitials",
    "createTimesheetEntryId",
    "getTimesheetEntryDescription",
    "hasWfhSuffix",
    "stripWfhSuffix",
    "appendWfhSuffix",
    "normalizeDeliverableNames",
    "parseDeliverableList",
    "getMissingDeliverables",
    "formatTimesheetProjectName",
    "getTimesheetEntryMatchKey",
    "getWeekEntries",
    "setWeekEntries",
    "normalizeTimesheetHours",
    "calculateRowTotal",
    "createWorkloadBankEntryId",
    "createWorkloadBankRedemptionId",
    "roundBankHours",
    "normalizeBankHours",
    "formatBankHoursInput",
    "formatBankHoursLabel",
    "getDateForWeekDay",
    "getBankEntryCashedOutHours",
    "getBankEntryRemainingHours",
    "normalizeWorkloadBankEntry",
    "ensureWorkloadBankStore",
    "getWorkloadBankEntries",
    "isBankEntryCashedOut",
    "getWorkloadBankSummary",
    "getFilteredWorkloadBankEntries",
    "addWorkloadBankEntry",
    "removeWorkloadBankEntry",
    "getWeekDayTotalHours",
    "cashOutBankEntryToTimesheet",
    "undoWorkloadBankRedemption",
    "bankHoursFromWeeklyEntry",
  ];

  for (const name of functionNames) {
    vm.runInContext(extractFunction(name), context);
  }

  return {
    context,
    get savedCount() {
      return savedCount;
    },
    get renderedCount() {
      return renderedCount;
    },
    toasts,
  };
}

test("index.html exposes Weekly Workload and Workload Bank sub-tabs and dialogs", () => {
  assert.ok(indexHtml.includes('id="timesheetTabWeekly"'));
  assert.ok(indexHtml.includes('id="timesheetTabBank"'));
  assert.ok(indexHtml.includes('id="timesheetWeeklyView"'));
  assert.ok(indexHtml.includes('id="timesheetBankView"'));
  assert.ok(indexHtml.includes('id="cashOutBankDlg"'));
  assert.ok(indexHtml.includes('id="bankFromWeeklyDlg"'));
  assert.ok(indexHtml.includes('id="openCashOutFromWeeklyBtn"'));
});

test("bank entries store weekend hours and cash out partially and fully to future weeks", async () => {
  const { context } = createHarness();
  const project = { id: "250421", name: "BofA Burbank", nick: "BofA" };
  const entry = context.addWorkloadBankEntry(project, {
    workedDate: "2026-12-05",
    serviceDescription: "Lighting QC",
    hours: 6.5,
  });

  assert.equal(entry.projectId, "250421");
  assert.equal(entry.projectName, "BofA Burbank (BofA)");
  assert.equal(entry.hours, 6.5);
  assert.equal(entry.remainingHours, 6.5);

  // Cash out 2.5 hrs onto Friday of a future week (Dec 13-19, 2026)
  const futureWeek = new Date(2026, 11, 16, 12);
  const firstCashOut = await context.cashOutBankEntryToTimesheet({
    bankEntryId: entry.id,
    weekStart: futureWeek,
    day: "fri",
    hours: 2.5,
    mergeExisting: true,
  });

  assert.equal(firstCashOut.hours, 2.5);
  assert.equal(firstCashOut.remainingHours, 4.0);
  assert.equal(context.isBankEntryCashedOut(entry), false);

  const futureKey = context.formatWeekKey(futureWeek);
  let weekEntries = context.getWeekEntries(futureKey);
  assert.equal(weekEntries.length, 1);
  assert.equal(weekEntries[0].projectId, "250421");
  assert.equal(weekEntries[0].serviceDescription, "Lighting QC");
  assert.equal(weekEntries[0].hours.fri, 2.5);

  // Cash out remaining 4.0 hrs onto Thursday of the same future week (merges into existing row)
  const secondCashOut = await context.cashOutBankEntryToTimesheet({
    bankEntryId: entry.id,
    weekStart: futureWeek,
    day: "thu",
    hours: 4.0,
    mergeExisting: true,
  });

  assert.equal(secondCashOut.remainingHours, 0);
  assert.equal(context.isBankEntryCashedOut(entry), true);
  weekEntries = context.getWeekEntries(futureKey);
  assert.equal(weekEntries.length, 1);
  assert.equal(weekEntries[0].hours.thu, 4.0);
  assert.equal(weekEntries[0].hours.fri, 2.5);

  const summary = context.getWorkloadBankSummary();
  assert.equal(summary.availableHours, 0);
  assert.equal(summary.cashedOutHours, 6.5);
  assert.equal(summary.cashedCount, 1);
  assert.equal(summary.availableCount, 0);
});

test("cash-out merges descriptions cleanly while preserving WFH suffix", async () => {
  const { context } = createHarness();
  const targetDate = new Date(2026, 11, 17, 12);
  const weekKey = context.formatWeekKey(targetDate);
  context.setWeekEntries(weekKey, [
    {
      id: "ts_existing",
      projectId: "251406",
      projectName: "BofA - Peppertree Plaza",
      taskNumber: "0.00",
      serviceDescription: "Power Plan - WFH",
      hours: { sun: 0, mon: 2, tue: 0, wed: 0, thu: 0, fri: 0, sat: 0 },
    },
  ]);

  const entry = context.addWorkloadBankEntry(
    { id: "251406", name: "BofA - Peppertree Plaza" },
    { serviceDescription: "Panel Schedule", hours: 3.0 }
  );

  await context.cashOutBankEntryToTimesheet({
    bankEntryId: entry.id,
    weekStart: targetDate,
    day: "mon",
    hours: 3.0,
    mergeExisting: true,
  });

  const rows = context.getWeekEntries(weekKey);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].hours.mon, 5.0);
  assert.equal(rows[0].serviceDescription, "Power Plan, Panel Schedule - WFH");
});

test("cash-out rejects over-budget hours, daily 24h overflow, and rolls back on save failure", async () => {
  const { context } = createHarness();
  const targetDate = new Date(2026, 11, 18, 12);
  const weekKey = context.formatWeekKey(targetDate);
  context.setWeekEntries(weekKey, [
    {
      id: "ts_full",
      projectId: "999999",
      projectName: "Other",
      hours: { fri: 22 },
    },
  ]);

  const entry = context.addWorkloadBankEntry(
    { id: "250421", name: "BofA" },
    { hours: 5.0 }
  );

  await assert.rejects(
    context.cashOutBankEntryToTimesheet({
      bankEntryId: entry.id,
      weekStart: targetDate,
      day: "fri",
      hours: 6.0,
    }),
    /Only 5.0 banked hours/
  );

  await assert.rejects(
    context.cashOutBankEntryToTimesheet({
      bankEntryId: entry.id,
      weekStart: targetDate,
      day: "fri",
      hours: 3.0,
    }),
    /Only 2.0 hours remain for FRI/
  );

  // Verify rollback when saveTimesheets returns false
  const snapshotBefore = JSON.stringify(context.timesheetDb);
  context.saveTimesheets = async () => false;
  await assert.rejects(
    context.cashOutBankEntryToTimesheet({
      bankEntryId: entry.id,
      weekStart: targetDate,
      day: "thu",
      hours: 2.0,
    }),
    /Failed to save/
  );
  assert.equal(JSON.stringify(context.timesheetDb), snapshotBefore);
});

test("undoing a cash-out restores banked hours and removes newly created zero-hour weekly rows", async () => {
  const { context } = createHarness();
  const entry = context.addWorkloadBankEntry(
    { id: "250421", name: "BofA" },
    { serviceDescription: "Permit Revisions", hours: 4.0 }
  );
  const futureDate = new Date(2026, 11, 22, 12);
  const res = await context.cashOutBankEntryToTimesheet({
    bankEntryId: entry.id,
    weekStart: futureDate,
    day: "tue",
    hours: 4.0,
  });

  assert.equal(entry.remainingHours, 0);
  assert.equal(context.getWeekEntries(res.weekKey).length, 1);

  const undone = await context.undoWorkloadBankRedemption(entry.id, res.redemptionId);
  assert.equal(undone, true);
  assert.equal(entry.remainingHours, 4.0);
  assert.equal(entry.redemptions.length, 0);
  assert.equal(context.getWeekEntries(res.weekKey).length, 0);
});

test("banking weekend hours from a weekly row deducts Sat/Sun and creates dated bank entries", async () => {
  const { context } = createHarness();
  const weekStart = context.getWeekStartDate(new Date(2026, 11, 5, 12)); // Week containing Sat Dec 5, 2026
  const weekKey = context.formatWeekKey(weekStart);

  context.setWeekEntries(weekKey, [
    {
      id: "ts_row1",
      projectId: "250421",
      taskNumber: "0.00",
      projectName: "BofA Burbank",
      function: "E",
      pmInitials: "JH",
      serviceDescription: "Lighting Plans",
      hours: { mon: 8, tue: 0, wed: 0, thu: 0, fri: 0, sat: 4.5, sun: 2.0 },
    },
  ]);

  const result = await context.bankHoursFromWeeklyEntry({
    weekKey,
    entryId: "ts_row1",
    items: [
      { day: "sat", workedDate: "2026-12-05", hours: 4.5 },
      { day: "sun", workedDate: "2026-11-29", hours: 2.0 },
    ],
    deductFromWeekly: true,
  });

  assert.equal(result.count, 2);
  assert.equal(result.totalHours, 6.5);

  const weeklyRow = context.getWeekEntries(weekKey)[0];
  assert.equal(weeklyRow.hours.mon, 8);
  assert.equal(weeklyRow.hours.sat, 0);
  assert.equal(weeklyRow.hours.sun, 0);

  const bankEntries = context.getWorkloadBankEntries();
  assert.equal(bankEntries.length, 2);
  assert.equal(bankEntries[0].projectId, "250421");
  assert.equal(bankEntries[0].workedDate, "2026-12-05");
  assert.equal(bankEntries[0].hours, 4.5);
  assert.equal(bankEntries[1].hours, 2.0);
});

test("sub-tab switching toggles Weekly Workload and Workload Bank panels and flushes pending saves", () => {
  const makeNode = () => {
    const classes = new Set();
    return {
      hidden: false,
      attrs: {},
      classList: {
        toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
        contains: (name) => classes.has(name),
      },
      setAttribute(name, value) {
        this.attrs[name] = value;
      },
    };
  };
  const nodes = {
    timesheetTabWeekly: makeNode(),
    timesheetTabBank: makeNode(),
    timesheetWeeklyView: makeNode(),
    timesheetBankView: makeNode(),
  };
  let flushed = 0;
  let renderedBank = 0;
  const context = vm.createContext({
    activeTimesheetSubtab: "weekly",
    document: { getElementById: (id) => nodes[id] },
    flushPendingTimesheetSave: () => {
      flushed += 1;
    },
    renderWorkloadBank: () => {
      renderedBank += 1;
    },
  });
  vm.runInContext(extractFunction("setActiveTimesheetSubtab"), context);

  context.setActiveTimesheetSubtab("bank");
  assert.equal(flushed, 1);
  assert.equal(renderedBank, 1);
  assert.equal(nodes.timesheetWeeklyView.hidden, true);
  assert.equal(nodes.timesheetBankView.hidden, false);
  assert.equal(nodes.timesheetTabBank.classList.contains("active"), true);
  assert.equal(nodes.timesheetTabBank.attrs["aria-selected"], "true");
  assert.equal(nodes.timesheetTabWeekly.attrs["aria-selected"], "false");

  context.setActiveTimesheetSubtab("weekly");
  assert.equal(flushed, 2);
  assert.equal(nodes.timesheetWeeklyView.hidden, false);
  assert.equal(nodes.timesheetBankView.hidden, true);
  assert.equal(nodes.timesheetTabWeekly.classList.contains("active"), true);
});

