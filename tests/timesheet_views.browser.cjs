// Run with Playwright on NODE_PATH. The desktop bridge is never connected.
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ locale: 'en-US', viewport: { width: 1440, height: 960 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('https://**/*', route => route.abort());
    await page.goto(pathToFileURL(path.resolve(__dirname, '../index.html')).href);
    await page.evaluate(() => {
      document.getElementById('appLoader').remove();
      saveTimesheets = async () => true;
      initEventListeners();
      initTabbedInterfaces();
      document.querySelector('.main-tab-btn[data-tab="timesheets"]').click();
      currentTimesheetWeek = new Date(2026, 11, 13);
      setWeekEntries(formatWeekKey(currentTimesheetWeek), [
        { id: 'a', projectId: '101', taskNumber: '0.CA', hours: { mon: 3, fri: 1 } },
        { id: 'b', projectId: '101', taskNumber: '0.SV', hours: { fri: 2 } },
        { id: 'c', projectId: '102', taskNumber: '0.00', hours: { fri: 3 } },
      ]);
      renderTimesheets();
    });
    const hours = page.locator('#timesheetBody .ts-hour-input:visible');
    const days = page.locator('#tsDayPicker button');
    const groups = page.locator('#timesheetBody .ts-project-header .ts-group-toggle');
    const openMenu = () => page.click('#tsMoreMenu summary');

    // Projects start collapsed to their totals; weekends start hidden.
    assert.equal(await hours.count(), 0);
    assert.equal(await page.innerText('#timesheetBody .ts-project-header [data-total="week"] >> nth=0'), '6.0');
    assert.equal(await groups.nth(0).getAttribute('aria-expanded'), 'false');
    await groups.nth(0).click();
    await groups.nth(1).click();
    assert.equal(await groups.nth(0).getAttribute('aria-expanded'), 'true');
    assert.equal(await hours.count(), 15);
    await openMenu();
    await page.click('#tsToggleWeekendsBtn');
    assert.equal(await hours.count(), 21);

    // Clicking a day name focuses that day; "Whole week" returns.
    await page.click('#timesheetWeeklyView th.ts-day-col[data-day="fri"] button');
    assert.ok(await page.isHidden('#tsMoreMenu .ts-more-panel'));
    assert.equal(await hours.count(), 3);
    assert.equal(await page.innerText('#tsBreakdown strong'), '6.0 h');
    await hours.first().fill('2.5');
    assert.equal(await page.innerText('#tsBreakdown strong'), '7.5 h');
    assert.equal(await page.innerText('.ts-share b'), '4.5 h');
    assert.equal(await page.innerText('#totalWeek'), '10.5');
    await page.click('#timesheetTabWeekly');
    assert.equal(await page.inputValue('[data-entry-id="a"] [data-day="fri"] input'), '2.5');
    await openMenu();
    await page.click('#tsToggleWeekendsBtn');
    await page.keyboard.press('Escape');
    assert.equal(await hours.count(), 15);

    // Sunday starts the stored week, even though the display order starts Monday.
    await page.click('#timesheetWeeklyView th.ts-day-col[data-day="fri"] button');
    await days.nth(6).click();
    assert.equal(await page.innerText('#tsBreakdown h3'), 'Sunday, December 13');
    await hours.first().fill('8');
    await hours.nth(1).fill('20');
    await hours.nth(1).blur();
    assert.equal(await hours.nth(1).inputValue(), '16');
    assert.equal(await page.innerText('#tsBreakdown strong'), '24.0 h');
    await groups.nth(0).click();
    assert.equal(await hours.count(), 1);

    // The Workload Bank replaces the week until "Back to timesheet".
    await openMenu();
    await page.click('#timesheetTabBank');
    assert.ok(await page.isVisible('#timesheetBankView'));
    assert.ok(await page.isHidden('#exportTimesheetBtn'));
    assert.ok(await page.isHidden('#tsPageHeader'));
    await page.click('#tsBankBackBtn');
    assert.ok(await page.isVisible('#tsPageHeader'));
    // Hidden weekends come back once they hold hours; project 101 stays collapsed.
    assert.equal(await hours.count(), 7);
    await groups.nth(0).click();
    assert.equal(await hours.count(), 21);

    await page.click('#tsExpensesBtn');
    await page.click('#addCustomExpenseBtn');
    await page.fill('#custom_expense_project_name', 'Parking');
    await page.fill('#custom_expense_amount', '12.50');
    await page.click('#btnSaveCustomExpense');
    assert.equal(await page.innerText('#tsExpenseAmount'), '$12.50');
    await page.click('#nextWeekBtn');
    assert.equal(await page.innerText('#tsExpenseAmount'), '$0.00');
    assert.equal(await page.innerText('#weeklyTotalHours'), '0.0');
    assert.ok(await page.isVisible('#timesheetEmptyState'));
    await page.click('#tsCustomEntryMenu > summary');
    await page.click('#addManualTimesheetEntryBtn');
    assert.equal(await hours.count(), 5);
    await page.click('#prevWeekBtn');
    assert.equal(await page.inputValue('[data-entry-id="a"] [data-day="sun"] input'), '8');
    assert.equal(await page.innerText('#tsExpenseAmount'), '$12.50');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
