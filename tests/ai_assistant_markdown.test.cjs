const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const uiSource = fs.readFileSync(path.join(__dirname, '../ai_assistant_ui.js'), 'utf8');

class FakeElement {
  constructor(tagName, id = '') {
    this.tagName = String(tagName || 'div').toUpperCase();
    this.id = id;
    this.className = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.placeholder = '';
    this.title = '';
    this.href = '';
    this.target = '';
    this.rel = '';
    this.dataset = {};
    this.style = { setProperty() {} };
    this.attributes = {};
    this.listeners = new Map();
    this.children = [];
    this.childNodes = this.children;
    this.parentNode = null;
    this._textContent = '';
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
    this.classList = {
      _set: new Set(),
      add: (...cls) => cls.forEach((c) => this.classList._set.add(c)),
      remove: (...cls) => cls.forEach((c) => this.classList._set.delete(c)),
      toggle: (c, force) => {
        const next = typeof force === 'boolean' ? force : !this.classList._set.has(c);
        if (next) this.classList._set.add(c);
        else this.classList._set.delete(c);
        return next;
      },
      contains: (c) => this.classList._set.has(c),
    };
  }

  get textContent() {
    if (this.children.length === 0) return this._textContent;
    return this._textContent + this.children.map((c) => c.textContent).join('');
  }

  set textContent(v) {
    this._textContent = String(v ?? '');
    if (this._textContent === '') {
      this.children.length = 0;
    }
  }

  appendChild(child) {
    if (!child) return child;
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  prepend(child) {
    if (!child) return child;
    child.parentNode = this;
    this.children.unshift(child);
    return child;
  }

  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }

  dispatchEvent(type, event = {}) {
    const evt = {
      target: this,
      stopPropagation() {},
      preventDefault() {},
      ...event,
    };
    for (const fn of this.listeners.get(type) || []) {
      fn(evt);
    }
  }

  click() {
    if (this.disabled) return;
    this.dispatchEvent('click');
  }

  setAttribute(k, v) {
    this.attributes[k] = String(v);
    if (k === 'id') this.id = String(v);
  }

  getAttribute(k) {
    return this.attributes[k] ?? null;
  }

  focus() {}
  closest() {
    return null;
  }
}

function walk(root, predicate, out = []) {
  if (!root) return out;
  if (predicate(root)) out.push(root);
  for (const child of root.children || []) {
    walk(child, predicate, out);
  }
  return out;
}

function createHarness() {
  const elements = new Map();
  const register = (id, tag = 'div') => {
    const node = new FakeElement(tag, id);
    elements.set(id, node);
    return node;
  };

  for (const id of [
    'aiAssistantDrawer',
    'aiAssistantBtn',
    'aiContextChips',
    'aiComposerArea',
    'aiQuickRecsBar',
    'aiActiveChatsBar',
    'aiEmptyState',
    'aiChatScroll',
    'aiMessagesHost',
    'aiEmptyGreeting',
    'aiEmptySub',
    'aiSuggestionsList',
    'aiNewChatBtn',
    'aiSendBtn',
    'aiProjectPickerPopover',
    'aiProjectPickerList',
    'aiProjectPickerSearch',
    'aiAgentPickerBtn',
    'aiAgentLabel',
    'aiAgentStatusDot',
    'aiAgentMenu',
    'aiMoreBtn',
    'aiMoreMenu',
    'aiLayoutBtn',
    'aiLayoutMenu',
    'aiCloseDrawerBtn',
    'aiDrawerResizer',
  ]) {
    register(id, id.endsWith('Btn') ? 'button' : 'div');
  }
  register('aiChatInput', 'textarea');

  const openedPaths = [];
  const exportedPayloads = [];
  const studioLaunches = [];
  const intervals = [];
  let nextPollResponse = null;

  const api = {
    async open_path(localPath) {
      openedPaths.push(localPath);
      return { status: 'ok' };
    },
    async ai_agent_start_run() {
      return { status: 'started', runId: 'run_stream_1' };
    },
    async ai_agent_poll_runs() {
      return { status: 'ok', runs: nextPollResponse || {} };
    },
    async ai_agent_save_history() {
      return { status: 'ok' };
    },
    async ai_agent_resolve_panel_schedule_target(payload) {
      return {
        status: 'ok',
        outputPath: payload?.outputPath || 'C:\\Users\\JacobH\\Documents\\Local Projects\\260944\\Electrical\\260944 Panels.xlsx',
        fileName: '260944 Panels.xlsx',
        electricalDir: 'C:\\Users\\JacobH\\Documents\\Local Projects\\260944\\Electrical',
        projectFolder: 'C:\\Users\\JacobH\\Documents\\Local Projects\\260944',
        exists: false,
        suggestedMode: 'new',
      };
    },
    async ai_agent_export_panel_schedule(payload) {
      exportedPayloads.push(payload);
      return {
        status: 'success',
        path: payload.outputPath,
        sheets: (payload.panels || []).map((p) => p.panelName),
        backupPath: '',
      };
    },
    async panel_studio_open_path(path, revealInFolder) {
      openedPaths.push(revealInFolder ? `REVEAL:${path}` : path);
      return { status: 'success' };
    },
  };

  const documentObj = {
    readyState: 'complete',
    documentElement: new FakeElement('html'),
    body: new FakeElement('body'),
    getElementById(id) {
      if (elements.has(id)) return elements.get(id);
      for (const el of elements.values()) {
        const found = walk(el, (n) => n.id === id);
        if (found.length) return found[0];
      }
      return null;
    },
    createElement(tag) {
      return new FakeElement(tag);
    },
    createTextNode(text) {
      const node = new FakeElement('#text');
      node.textContent = text;
      return node;
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
  };

  const windowObj = {
    innerWidth: 1400,
    localStorage: {
      getItem: () => null,
      setItem() {},
      removeItem() {},
    },
    addEventListener() {},
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: (fn, ms) => {
      intervals.push({ fn, ms });
      return intervals.length;
    },
    clearInterval() {},
    requestAnimationFrame: (fn) => {
      fn();
      return 1;
    },
    cancelAnimationFrame() {},
    pywebview: { api },
    openPanelScheduleStudio(ctx) {
      studioLaunches.push(ctx);
    },
  };

  const context = {
    console,
    window: windowObj,
    document: documentObj,
    db: [],
    HTMLElement: FakeElement,
    Node: FakeElement,
    setTimeout: windowObj.setTimeout,
    clearTimeout: windowObj.clearTimeout,
    setInterval: windowObj.setInterval,
    clearInterval: windowObj.clearInterval,
  };
  context.globalThis = context;
  windowObj.window = windowObj;
  windowObj.document = documentObj;

  vm.runInNewContext(uiSource, context, { filename: 'ai_assistant_ui.js' });

  const assistant = windowObj.aciesAiAssistant;
  assistant._state.agents = [
    { kind: 'antigravity', displayName: 'Antigravity CLI', isInstalled: true, executablePath: 'agy' },
  ];
  assistant._state.chosenAgentKind = 'antigravity';

  return {
    assistant,
    document: documentObj,
    openedPaths,
    exportedPayloads,
    studioLaunches,
    setPollResponse(runs) {
      nextPollResponse = runs;
    },
    async triggerPoll() {
      // First interval registered by ensureGlobalTimers is pollAllRunningChats (260ms).
      const pollEntry = intervals.find((entry) => entry.ms === 260);
      assert.ok(pollEntry, 'poll timer should be registered');
      pollEntry.fn();
      await new Promise((resolve) => setImmediate(resolve));
    },
    async sendText(text) {
      const input = documentObj.getElementById('aiChatInput');
      input.value = text;
      input.dispatchEvent('input');
      documentObj.getElementById('aiSendBtn').click();
      await Promise.resolve();
      await Promise.resolve();
    },
  };
}

test('streaming preview renders formatted markdown live while the AI writes', async () => {
  const h = createHarness();
  await h.sendText('Review LF-05');

  const streamingChunk = [
    '### Verdict — Project `251476` (AAA, 7935 Blue Diamond Rd., Las Vegas, NV)',
    '',
    '**Neither proposed LF-05 option is acceptable as submitted.**',
    '',
    '> **Heads-up from your inbox/folder:** Package [AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics (ACIES).pdf](file:///M:/MBH/AAA/2025/251476%20AAA,%207935%20Blue%20Diamond%20Rd.,%20Las%20Vegas,%20NV/Submittals/Electrical/2026-12-08/AAA%20Blue%20Diamond%20LF-05%20Quote%20Cutsheets%20and%20Photometrics%20(ACIES).pdf) verified against [Latest Electrical Set.pdf](file:///M:/MBH/AAA/2025/251476%20AAA,%207935%20Blue%20Diamond%20Rd.,%20Las%20Vegas,%20NV/Submittals/Electrical/2026-12-08/Latest%20Electrical%20Set.pdf).',
  ].join('\n');

  h.setPollResponse({
    run_stream_1: {
      status: 'running',
      elapsedSeconds: 4.2,
      streamText: streamingChunk,
      activity: [],
    },
  });
  await h.triggerPoll();

  const host = h.document.getElementById('aiMessagesHost');
  const preview = walk(host, (n) => n.className === 'ai-stream-preview')[0];
  assert.ok(preview, 'live preview container should exist');
  assert.equal(preview.hidden, false);

  const mdRoot = walk(preview, (n) => n.className === 'ai-markdown')[0];
  assert.ok(mdRoot, 'streaming preview must render .ai-markdown DOM instead of raw text');
  assert.equal(walk(mdRoot, (n) => n.tagName === 'H3').length, 1);
  assert.ok(walk(mdRoot, (n) => n.tagName === 'STRONG').some((n) => n.textContent.includes('Neither proposed LF-05')));
  assert.equal(walk(mdRoot, (n) => n.tagName === 'BLOCKQUOTE').length, 1);

  const links = walk(mdRoot, (n) => n.tagName === 'A');
  assert.equal(links.length, 2);
  assert.equal(links[0].textContent, 'AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics (ACIES).pdf');
  assert.equal(links[1].textContent, 'Latest Electrical Set.pdf');
  assert.ok(!mdRoot.textContent.includes('file:///'), 'raw file:/// URL should not leak into visible text');
  assert.ok(!mdRoot.textContent.includes('###'), 'raw heading hashes should not leak into visible text');

  // Clicking the (ACIES).pdf link opens the full path with parentheses intact.
  links[0].click();
  await Promise.resolve();
  assert.equal(
    h.openedPaths[0],
    'M:\\MBH\\AAA\\2025\\251476 AAA, 7935 Blue Diamond Rd., Las Vegas, NV\\Submittals\\Electrical\\2026-12-08\\AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics (ACIES).pdf'
  );

  // Identical chunk on next poll does not wipe/rebuild the DOM node.
  const firstMdNode = preview.children[0];
  await h.triggerPoll();
  assert.equal(preview.children[0], firstMdNode);
});

test('file links with parentheses, spaces, angle brackets, and fragments render cleanly after completion', async () => {
  const h = createHarness();
  await h.sendText('List reference files');

  const finalMarkdown = [
    '**Reference Files:**',
    '- Incoming submittal: [AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics.pdf](file:///M:/MBH/AAA/2025/251476%20AAA,%207935%20Blue%20Diamond%20Rd.,%20Las%20Vegas,%20NV/Submittals/Electrical/2026-12-08/AAA%20Blue%20Diamond%20LF-05%20Quote%20Cutsheets%20and%20Photometrics.pdf)',
    '- Completed ACIES markup: [AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics (ACIES).pdf](file:///M:/MBH/AAA/2025/251476%20AAA,%207935%20Blue%20Diamond%20Rd.,%20Las%20Vegas,%20NV/Submittals/Electrical/2026-12-08/AAA%20Blue%20Diamond%20LF-05%20Quote%20Cutsheets%20and%20Photometrics%20(ACIES).pdf)',
    '- Unencoded spaces & fragment: [`LPX2 (1).pdf`](file:///C:/Users/JacobH/My Folder/lpx2 (1).pdf#L10-L20)',
    '- Angle-bracketed: [Specs.pdf](<file:///M:/Jobs/251476 AAA/Specs (Rev 2).pdf>)',
    '- Unsafe link ignored: [Bad](javascript:alert(1))',
  ].join('\n');

  h.setPollResponse({
    run_stream_1: {
      status: 'completed',
      elapsedSeconds: 5.0,
      finalOutput: finalMarkdown,
      activity: [],
    },
  });
  await h.triggerPoll();

  const host = h.document.getElementById('aiMessagesHost');
  const md = walk(host, (n) => n.className === 'ai-markdown')[0];
  const links = walk(md, (n) => n.tagName === 'A');
  assert.equal(links.length, 4, 'only the 4 safe file links should become <a> elements');

  assert.equal(links[0].textContent, 'AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics.pdf');
  assert.equal(links[1].textContent, 'AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics (ACIES).pdf');
  assert.equal(links[2].textContent, 'LPX2 (1).pdf');
  assert.equal(walk(links[2], (n) => n.tagName === 'CODE').length, 1);
  assert.equal(links[3].textContent, 'Specs.pdf');

  assert.ok(!md.textContent.includes('file:///'), 'no raw file:/// URLs should remain');
  assert.ok(!md.textContent.includes('.pdf)'), 'parenthesized URL should not leave dangling .pdf)');

  for (const link of links) link.click();
  await Promise.resolve();
  assert.deepEqual(h.openedPaths, [
    'M:\\MBH\\AAA\\2025\\251476 AAA, 7935 Blue Diamond Rd., Las Vegas, NV\\Submittals\\Electrical\\2026-12-08\\AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics.pdf',
    'M:\\MBH\\AAA\\2025\\251476 AAA, 7935 Blue Diamond Rd., Las Vegas, NV\\Submittals\\Electrical\\2026-12-08\\AAA Blue Diamond LF-05 Quote Cutsheets and Photometrics (ACIES).pdf',
    'C:\\Users\\JacobH\\My Folder\\lpx2 (1).pdf',
    'M:\\Jobs\\251476 AAA\\Specs (Rev 2).pdf',
  ]);
});

test('nested bold/code/italic, escaped asterisks, and nested lists render cleanly', async () => {
  const h = createHarness();
  await h.sendText('Analyze options');

  const finalMarkdown = [
    '1. **Energy Code (`1000` pre-set):**',
    '   - Specify **`1000` (32 W)** for **19 × `GM`**.',
    '   - **PASS (72.7 W margin)**\\*',
    '2. **Catalog String:**',
    '   `LPX2-B-SP-F` *(confirm 90 CRI wattage for `TGM`)*',
    '',
    '*\\*Note on 90 CRI: based on **80 CRI** and **90 CRI**.*',
  ].join('\n');

  h.setPollResponse({
    run_stream_1: {
      status: 'completed',
      elapsedSeconds: 3.0,
      finalOutput: finalMarkdown,
      activity: [],
    },
  });
  await h.triggerPoll();

  const host = h.document.getElementById('aiMessagesHost');
  const md = walk(host, (n) => n.className === 'ai-markdown')[0];

  // Single <ol> with 2 top-level <li> items, first containing a nested <ul>.
  const ols = walk(md, (n) => n.tagName === 'OL');
  assert.equal(ols.length, 1);
  assert.equal(ols[0].children.length, 2);
  const nestedUls = walk(ols[0].children[0], (n) => n.tagName === 'UL');
  assert.equal(nestedUls.length, 1);
  assert.equal(nestedUls[0].children.length, 2);

  // **`1000` (32 W)** has <code> inside <strong>.
  const strongWithCode = walk(md, (n) => n.tagName === 'STRONG' && walk(n, (c) => c.tagName === 'CODE').length > 0);
  assert.ok(strongWithCode.length >= 2, 'bold spans should render nested inline code');

  // Italic footnote with escaped leading asterisk and nested bold spans.
  const ems = walk(md, (n) => n.tagName === 'EM');
  const footnoteEm = ems.find((n) => n.textContent.includes('Note on 90 CRI'));
  assert.ok(footnoteEm, 'italic footnote with nested bold should render as <em>');
  assert.ok(footnoteEm.textContent.startsWith('*Note on 90 CRI'), 'escaped \\* should unescape to literal *');
  assert.equal(walk(footnoteEm, (n) => n.tagName === 'STRONG').length, 2);
  assert.ok(!md.textContent.includes('\\*'), 'escaped asterisks should not leave backslashes visible');
});

test('bare Windows and UNC paths in angle-bracketed or plain markdown links become clickable file links', async () => {
  const h = createHarness();
  await h.sendText('Check LP-AA');

  const finalMarkdown = [
    'See [Shell electrical sheets E-101 and E-103](<C:/Users/JacobH/Documents/Local Projects/260944 Charles Schwab - Shoppes at College Park, Novi, MI/Arch/2026-07-02 Initial Info/Electrical Pages from 20260507 PERMIT 2321116(scottb@bowersarch.com) Northville, MI Shell Dwgs (Rebuilt for Bluebeam).pdf>)',
    'and the [project\'s Electrical folder](<C:/Users/JacobH/Documents/Local Projects/260944 Charles Schwab - Shoppes at College Park, Novi, MI/Electrical>).',
    'Also [260944 Panels.xlsx](C:/Users/JacobH/Documents/Local Projects/260944/Electrical/260944 Panels.xlsx)',
    'and [UNC Archive](\\\\fileserver\\projects\\260944\\Electrical\\Spec (Rev 1).pdf).',
    'Ignored relative: [Relative](foo/bar.pdf).',
  ].join('\n');

  h.setPollResponse({
    run_stream_1: {
      status: 'completed',
      elapsedSeconds: 2.0,
      finalOutput: finalMarkdown,
      activity: [],
    },
  });
  await h.triggerPoll();

  const host = h.document.getElementById('aiMessagesHost');
  const md = walk(host, (n) => n.className === 'ai-markdown')[0];
  const links = walk(md, (n) => n.tagName === 'A');
  assert.equal(links.length, 4, 'all 4 Windows/UNC links should become clickable <a> elements');
  assert.equal(links[0].textContent, 'Shell electrical sheets E-101 and E-103');
  assert.equal(links[1].textContent, "project's Electrical folder");
  assert.equal(links[2].textContent, '260944 Panels.xlsx');
  assert.equal(links[3].textContent, 'UNC Archive');
  assert.ok(!md.textContent.includes('(<C:/'), 'angle-bracketed Windows path must not leak raw syntax');

  for (const link of links) link.click();
  await Promise.resolve();
  assert.deepEqual(h.openedPaths, [
    'C:\\Users\\JacobH\\Documents\\Local Projects\\260944 Charles Schwab - Shoppes at College Park, Novi, MI\\Arch\\2026-07-02 Initial Info\\Electrical Pages from 20260507 PERMIT 2321116(scottb@bowersarch.com) Northville, MI Shell Dwgs (Rebuilt for Bluebeam).pdf',
    'C:\\Users\\JacobH\\Documents\\Local Projects\\260944 Charles Schwab - Shoppes at College Park, Novi, MI\\Electrical',
    'C:\\Users\\JacobH\\Documents\\Local Projects\\260944\\Electrical\\260944 Panels.xlsx',
    '\\\\fileserver\\projects\\260944\\Electrical\\Spec (Rev 1).pdf',
  ]);
});

test('panelScheduleExport action card saves Excel workbook and launches Panel Schedule Studio', async () => {
  const h = createHarness();
  await h.sendText('Make panel schedule LP-AA');

  h.setPollResponse({
    run_stream_1: {
      status: 'completed',
      elapsedSeconds: 4.0,
      finalOutput: 'Prepared LP-AA (Existing).',
      activity: [],
      actions: {
        panelScheduleExport: {
          projectId: '260944',
          outputPath: 'C:/Users/JacobH/Documents/Local Projects/260944/Electrical/260944 Panels.xlsx',
          mode: 'auto',
          replaceExistingSheets: false,
          panelCount: 1,
          panels: [
            {
              id: 'pnl_lpaa',
              panelName: 'LP-AA',
              condition: 'EXISTING',
              voltage: '480/277V',
              mainRequirement: '100A MLO',
              activeCircuitCount: 7,
              connectedKva: 8.4,
              circuits: [{ circuitNumber: 1, description: 'LIGHTING - FLOOR', breakerAmps: '20', poles: 1, loadType: 'C', phaseKva: [0.25] }],
            },
          ],
        },
      },
    },
  });
  await h.triggerPoll();
  await Promise.resolve();

  const host = h.document.getElementById('aiMessagesHost');
  const cards = walk(host, (n) => n.className === 'ai-reply-action-card');
  assert.equal(cards.length, 1);
  assert.ok(cards[0].textContent.includes('LP-AA'));

  const buttons = walk(cards[0], (n) => n.tagName === 'BUTTON');
  const saveBtn = buttons.find((b) => b.textContent.includes('Save 260944 Panels.xlsx'));
  const studioBtn = buttons.find((b) => b.textContent.includes('Open in Panel Schedule Studio'));
  assert.ok(saveBtn, 'should render primary Save button');
  assert.ok(studioBtn, 'should render Panel Schedule Studio button');

  saveBtn.click();
  await new Promise((r) => setImmediate(r));
  assert.equal(h.exportedPayloads.length, 1);
  assert.equal(h.exportedPayloads[0].projectId, '260944');
  assert.equal(h.exportedPayloads[0].panels[0].panelName, 'LP-AA');
  assert.ok(saveBtn.textContent.includes('Saved'));

  const openExcelBtn = buttons.find((b) => b.textContent === 'Open Excel');
  assert.equal(openExcelBtn.hidden, false, 'Open Excel button should appear after saving');
  openExcelBtn.click();
  await new Promise((r) => setImmediate(r));
  assert.equal(h.openedPaths.length, 1);

  studioBtn.click();
  assert.equal(h.studioLaunches.length, 1);
  assert.equal(h.studioLaunches[0].preloadPanels[0].panelName, 'LP-AA');
});
