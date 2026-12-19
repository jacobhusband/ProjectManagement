const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const root = path.join(__dirname, '..');
const script = fs.readFileSync(path.join(root, 'script.js'), 'utf8');
const dialog = script.match(/^function confirmNewBackgroundsPlan\([\s\S]*?^}\r?$/m)[0];

(async () => {
  const browser = await chromium.launch({
    headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined,
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1100, height: 720 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.addStyleTag({ path: path.join(root, 'styles.css') });
    await page.addScriptTag({ content: dialog });
    for (const mixed of [true, false]) {
      await page.evaluate(mixed => {
        const candidates = ['Floor', 'Roof'].map(name => ({
          id: name, fileName: name + '.dwg', relativePath: 'Permit/' + name + '.dwg',
          package: 'Permit', targetBaseName: name, source: { kind: 'file', path: name + '.dwg' },
        }));
        window.result = confirmNewBackgroundsPlan({
          candidates, existingXrefNames: ['Floor.dwg'], xrefsFolder: 'Xrefs',
          items: mixed ? [{ xrefName: 'Floor', existingExists: true, checkedByDefault: true,
            selectedCandidateId: 'Floor', recommendedAction: 'replace' }] : [],
        });
      }, mixed);
      if (mixed) {
        await page.selectOption('.nbg-bulk', 'clear');
        assert.equal(await page.locator('.nbg-entry').count(), 0);
        await page.selectOption('.nbg-bulk', 'reset');
        await page.getByText('+ Add from Arch').click();
      }
      await page.selectOption('.nbg-availability', 'new');
      assert.equal(await page.locator('.nbg-arch-table tbody tr:visible').count(), 1);
      await page.getByLabel('Add Permit/Roof.dwg').check();
      await page.fill('.nbg-search', 'unrelated');
      const output = page.getByLabel('Save Permit/Roof.dwg as');
      await output.fill('floor');
      await page.click('.nbg-submit-btn');
      assert.match(await page.innerText('.nbg-error'), mixed ? /both save/ : /already exists/);
      await output.fill('Roof (E)');
      await page.click('.nbg-plan .nbg-utility');
      await page.locator('.nbg-panel label').first().click();
      await page.click('.nbg-panel .btn');
      await page.click('.nbg-submit-btn');
      const result = await page.evaluate(() => window.result);
      assert.equal(result.cleanOptions.stripXrefs, false);
      assert.equal(result.sources.length, mixed ? 2 : 1);
      assert.equal(result.sources.at(-1).targetName, 'Roof (E)');
      assert.equal(result.sources.at(-1).addOnly, true);
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
