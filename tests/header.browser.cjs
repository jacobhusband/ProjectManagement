// Run with Playwright on NODE_PATH. No native bridge or user data is used.
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined,
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.setDefaultTimeout(4000);
    await page.route('https://**/*', route => route.abort());
    await page.goto(pathToFileURL(path.resolve(__dirname, '../index.html')).href);
    await page.evaluate(() => {
      document.getElementById('appLoader').remove();
      document.documentElement.dataset.theme = 'light';
      window.pywebview = { api: {
        save_user_settings: async () => ({ status: 'success' }),
        get_app_update_status: async () => ({
          status: 'success', current_version: '2.5.4', latest_version: '2.5.5', update_available: true,
        }),
      } };
      initEventListeners();
      initTabbedInterfaces();
      updateStickyOffsets();
    });
    const header = page.locator('.app-header');
    assert.equal(await header.locator('img').evaluate(img => img.naturalWidth), 484);
    assert.equal(await header.evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(255, 255, 255)');
    for (const tab of ['tools', 'timesheets', 'projects']) {
      await page.click('.main-tab-btn[data-tab="' + tab + '"]');
      assert.equal(await header.locator('[aria-current="page"]').getAttribute('data-tab'), tab);
      assert.equal(await page.isVisible('#' + tab + '-panel'), true);
    }
    const picker = page.locator('#headerDisciplineBtn');
    await picker.click();
    await page.click('#headerDisciplineMechanical');
    assert.equal(await picker.innerText(), 'Mechanical');
    assert.equal(await page.isVisible('#headerDisciplineSwitcher'), false);
    await picker.press('ArrowDown');
    await page.keyboard.press('End');
    assert.equal(await page.evaluate(() => getActiveDiscipline()), 'Plumbing');
    await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'headerDisciplineBtn');
    await picker.click();
    await page.click('#headerDisciplineElectrical');
    await page.click('#scratchpadBtn');
    assert.equal(await page.isVisible('#scratchpadPanel'), true);
    await page.click('#scratchpadBtn');
    await page.click('#aiAssistantBtn');
    assert.equal(await page.isVisible('#aiAssistantDrawer'), true);
    assert.equal((await header.boundingBox()).width, 1440);
    await page.click('#aiAssistantBtn');
    await page.evaluate(() => refreshAppUpdateStatus());
    assert.equal(await page.isVisible('#appUpdateBtn'), true);
    await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
    await page.click('.main-tab-btn[data-tab="tools"]');
    await page.mouse.move(450, 300);
    await page.waitForFunction(() => {
      const style = selector => getComputedStyle(document.querySelector(selector));
      return style('.app-header').backgroundColor === style('#tools-panel > .panel.stack').backgroundColor
        && style('.main-tab-btn.active').color === style('#tools-panel .tools-runs-on__link').color
        && style('.app-header .icon-btn').color === style('#tools-panel .tools-text-link').color;
    }, null, { timeout: 3000 });
    await page.click('.main-tab-btn[data-tab="projects"]');
    for (const width of [1100, 971, 911, 800, 626, 390, 320]) {
      await page.setViewportSize({ width, height: 800 });
      assert.equal(await header.evaluate(el => el.scrollWidth <= el.clientWidth), true);
      const nav = await header.locator('.main-nav').boundingBox();
      const actions = await header.locator('.header-actions').boundingBox();
      assert.ok(nav.x + nav.width <= actions.x || nav.y >= actions.y + actions.height);
    }
    await page.click('#headerMoreBtn');
    for (const id of ['settingsBtn', 'scratchpadBtn', 'activityHistoryBtn', 'mainHelpBtn', 'appUpdateBtn']) {
      assert.equal(await page.isVisible('#' + id), true);
    }
    await page.click('#settingsBtn');
    await page.waitForSelector('#settingsDlg[open]');
    assert.equal(await page.innerText('#settingsDlg #appVersionLabel'), 'v2.5.4');
    assert.equal(await page.isVisible('#headerUtilityActions'), false);
    assert.deepEqual(errors, []);
    console.log('PASS: header navigation, disciplines, drawers, responsive menus and updates');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
