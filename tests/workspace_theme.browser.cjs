// Render both desktop pages locally, without the native bridge or real projects.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined,
  });
  try {
    const context = await browser.newContext({ colorScheme: 'dark' });
    const errors = [];
    context.on('weberror', error => errors.push(error.error().message));
    // The pop-out fetches the drawer markup from index.html on the same origin.
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.host !== 'workspace.test' || !/^\/[\w.-]+\.(html|js|css)$/.test(url.pathname)) {
        return route.abort();
      }
      return route.fulfill({ path: path.join(__dirname, '..', url.pathname.slice(1)) });
    });
    await context.addInitScript(() => {
      window.pywebview = { api: {
        ai_agent_get_integrations_status: async () => ({ status: 'ok' }),
        get_intake_proposals: async () => ({ status: 'success', proposals: [], pendingCount: 0 }),
      } };
    });
    const page = await context.newPage();
    page.setDefaultTimeout(4000);
    await page.goto('http://workspace.test/index.html');
    await page.evaluate(() => {
      document.getElementById('appLoader').remove();
      initEventListeners();
      initTabbedInterfaces();
      setProjectsViewMode('list', { persist: false });
      render();
    });
    const background = el => getComputedStyle(el).backgroundColor;
    const ground = await page.locator('#tools-panel > .panel.stack').evaluate(background);
    const panel = page.locator('#projects-panel > .panel.stack');
    assert.equal(await panel.evaluate(background), ground);
    await page.evaluate(() => setProjectsViewMode('card', { persist: false }));
    assert.equal(await panel.evaluate(background), ground);
    await page.evaluate(() => setProjectsViewMode('list', { persist: false }));
    const mismatches = await page.locator('dialog').evaluateAll((dialogs, color) =>
      dialogs.filter(d => getComputedStyle(d).backgroundColor !== color).map(d => d.id), ground);
    assert.deepEqual(mismatches, []);
    for (const [button, dialog] of [
      ['settingsBtn', 'settingsDlg'], ['activityHistoryBtn', 'activityHistoryDlg'],
      ['mainHelpBtn', 'helpDlg'], ['intakeProposalsBtn', 'intakeProposalsDlg'],
    ]) {
      await page.click('#' + button);
      const modal = page.locator('#' + dialog);
      await modal.waitFor({ state: 'visible' });
      assert.equal(await modal.evaluate(background), ground, dialog);
      await modal.evaluate(el => el.close());
    }
    await page.click('#scratchpadBtn');
    assert.equal(await page.locator('#scratchpadPanel').evaluate(background), ground);
    await page.click('#scratchpadBtn');
    await page.click('#aiAssistantBtn');
    const drawer = page.locator('#aiAssistantDrawer');
    assert.equal(await drawer.evaluate(background), ground);
    await page.click('.ai-empty-setup-link');
    await page.locator('#aiIntegrationsHost .ai-int-card').first().waitFor({ state: 'visible' });
    await page.click('#aiIntegrationsBackBtn');
    const popout = await context.newPage();
    await popout.goto('http://workspace.test/ai_assistant_popout.html');
    const detached = popout.locator('#aiAssistantDrawer.is-popout');
    await detached.waitFor({ state: 'visible', timeout: 4000 });
    assert.equal(await detached.evaluate(background), ground);
    await page.evaluate(() => applyTheme('light'));
    assert.equal(await drawer.evaluate(background), 'rgb(245, 245, 246)');
    assert.notEqual(await panel.evaluate(background), ground);
    await page.evaluate(() => applyTheme('dark'));
    assert.equal(await drawer.evaluate(background), ground);
    assert.deepEqual(errors, []);
    console.log('PASS: Projects, dialogs, scratchpad, assistant integrations, pop-out and theme switching');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
