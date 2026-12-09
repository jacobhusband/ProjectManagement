const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const uiSource = fs.readFileSync(path.join(__dirname, '../ai_assistant_ui.js'), 'utf8');

function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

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
    this.dataset = {};
    this.style = { setProperty() {} };
    this.attributes = {};
    this.listeners = new Map();
    this.children = [];
    this.parentNode = null;
    this._textContent = '';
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
    if (this._textContent === '') this.children = [];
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

function walkElements(root, predicate, out = []) {
  if (!root) return out;
  if (predicate(root)) out.push(root);
  for (const child of root.children || []) {
    walkElements(child, predicate, out);
  }
  return out;
}

function createHarness({ projects = [], initialSelection = null, storedContextSources = null, emailAccess = null } = {}) {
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

  const storage = new Map();
  if (storedContextSources !== null) {
    storage.set('acies_ai_assistant_context_sources_v1', JSON.stringify(storedContextSources));
  }

  let selectedContext = initialSelection || { project: null, deliverable: null };
  const startRunCalls = [];

  const api = {
    async ai_agent_detect() {
      return {
        status: 'ok',
        agents: [
          {
            kind: 'codex',
            displayName: 'Codex CLI',
            isInstalled: true,
            executablePath: 'codex',
          },
        ],
      };
    },
    async ai_agent_start_run(payload) {
      startRunCalls.push(payload);
      return { status: 'started', runId: `run_${startRunCalls.length}` };
    },
    async ai_agent_reset_session() {
      return { status: 'ok' };
    },
    async ai_agent_poll_runs() {
      return { status: 'ok', runs: {} };
    },
  };
  if (emailAccess) {
    api.ai_agent_get_email_access = async () => ({ status: 'ok', ...emailAccess });
  }

  const documentObj = {
    readyState: 'complete',
    documentElement: new FakeElement('html'),
    body: new FakeElement('body'),
    getElementById(id) {
      if (elements.has(id)) return elements.get(id);
      for (const el of elements.values()) {
        const found = walkElements(el, (n) => n.id === id);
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
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    addEventListener() {},
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
    requestAnimationFrame: (fn) => {
      fn();
      return 1;
    },
    cancelAnimationFrame() {},
    pywebview: { api },
    getAciesSelectedContext: () => selectedContext,
  };

  const context = {
    console,
    window: windowObj,
    document: documentObj,
    db: projects,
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
  // Seed an installed agent so sendMessage reaches ai_agent_start_run synchronously.
  assistant._state.agents = [
    { kind: 'codex', displayName: 'Codex CLI', isInstalled: true, executablePath: 'codex' },
  ];

  return {
    assistant,
    document: documentObj,
    window: windowObj,
    storage,
    startRunCalls,
    setSelectedContext(next) {
      selectedContext = next;
    },
    getContextChip() {
      const host = documentObj.getElementById('aiContextChips');
      return host.children[0];
    },
    getDeliverableChip() {
      const host = documentObj.getElementById('aiContextChips');
      return host.children.find((c) => c.className.includes('is-deliverable')) || null;
    },
    getAllProjectsChip() {
      const host = documentObj.getElementById('aiContextChips');
      return host.children.find((c) => c.textContent.includes('All projects')) || null;
    },
    openContextMenu() {
      if (!assistant._state.contextMenuOpen) {
        this.getContextChip().click();
      }
      return documentObj.getElementById('aiContextMenuPopover');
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

const SAMPLE_PROJECTS = [
  {
    id: '250421',
    name: 'BofA - Burbank',
    nick: 'BofA Burbank',
    path: 'M:\\Gensler\\BAC\\2025\\250421 BofA',
    deliverables: [
      { id: 'dlv_1', name: '100% CD', status: 'In progress' },
      { id: 'dlv_2', name: 'Submittal Review', status: 'In progress' },
    ],
  },
  {
    id: '250999',
    name: 'Tesla - No Folder Yet',
    nick: 'Tesla',
    path: '',
    deliverables: [{ id: 'dlv_nf', name: 'Site Survey', status: 'In progress' }],
  },
];

test('selecting a project deliverable defaults AI context to only that project folder + emails', async () => {
  const h = createHarness({
    projects: SAMPLE_PROJECTS,
    storedContextSources: {
      deliverables: true,
      emails: false,
      folder: false,
      timesheets: true,
      notes: true,
    },
  });

  // Before selecting a deliverable, the saved general preference applies.
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: true,
    emails: false,
    folder: false,
    timesheets: true,
    notes: true,
  });

  // Select a project deliverable in the app.
  const proj = SAMPLE_PROJECTS[0];
  const dlv = proj.deliverables[0];
  h.setSelectedContext({ project: proj, deliverable: dlv });
  h.assistant.syncFromSelection({ project: proj, deliverable: dlv });

  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: false,
    emails: true,
    folder: true,
    timesheets: false,
    notes: false,
  });

  // Sending a chat message passes ONLY folder + emails and focuses that project + deliverable.
  await h.sendText('Check the latest plan check comments');
  assert.equal(h.startRunCalls.length, 1);
  assert.equal(h.startRunCalls[0].focusProjectId, '250421');
  assert.equal(h.startRunCalls[0].focusDeliverableId, 'dlv_1');
  assert.equal(h.startRunCalls[0].includeProjectFolder, true);
  assert.equal(h.startRunCalls[0].includeWorkspaceContext, true);
  assert.deepEqual(plain(h.startRunCalls[0].contextSources), ['emails', 'folder']);
});

test('clearing deliverable selection restores the general context preference', () => {
  const savedPref = {
    deliverables: true,
    emails: false,
    folder: false,
    timesheets: true,
    notes: false,
  };
  const h = createHarness({
    projects: SAMPLE_PROJECTS,
    storedContextSources: savedPref,
  });

  const proj = SAMPLE_PROJECTS[0];
  const dlv = proj.deliverables[0];
  h.assistant.syncFromSelection({ project: proj, deliverable: dlv });
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: false,
    emails: true,
    folder: true,
    timesheets: false,
    notes: false,
  });

  // Clearing the deliverable chip returns to the non-deliverable preference.
  h.getDeliverableChip().click();
  assert.equal(h.assistant._state.focusProjectId, '250421');
  assert.equal(h.assistant._state.focusDeliverableId, '');
  assert.deepEqual(plain(h.assistant._state.contextSources), savedPref);

  // Re-selecting a deliverable defaults back to folder + emails, and clearing board selection restores again.
  h.assistant.syncFromSelection({ project: proj, deliverable: dlv });
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: false,
    emails: true,
    folder: true,
    timesheets: false,
    notes: false,
  });

  h.assistant.syncFromSelection({ project: null, deliverable: null });
  assert.equal(h.assistant._state.focusProjectId, '');
  assert.deepEqual(plain(h.assistant._state.contextSources), savedPref);
});

test('manual context edits on a deliverable stay for that chat without overwriting the general preference', () => {
  const savedPref = {
    deliverables: true,
    emails: false,
    folder: false,
    timesheets: true,
    notes: true,
  };
  const h = createHarness({
    projects: SAMPLE_PROJECTS,
    storedContextSources: savedPref,
  });

  const proj = SAMPLE_PROJECTS[0];
  const dlv = proj.deliverables[0];
  h.setSelectedContext({ project: proj, deliverable: dlv });
  h.assistant.syncFromSelection({ project: proj, deliverable: dlv });

  // Open context menu and also turn on Deliverables & notes.
  const menu = h.openContextMenu();
  const checkboxes = walkElements(menu, (n) => n.tagName === 'INPUT');
  // Order matches CONTEXT_SOURCE_DEFS: deliverables, emails, folder, timesheets, notes.
  assert.equal(checkboxes[0].checked, false);
  assert.equal(checkboxes[1].checked, true);
  assert.equal(checkboxes[2].checked, true);

  checkboxes[0].checked = true;
  checkboxes[0].dispatchEvent('change');

  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: true,
    emails: true,
    folder: true,
    timesheets: false,
    notes: false,
  });
  // General localStorage preference must stay untouched.
  assert.deepEqual(
    JSON.parse(h.storage.get('acies_ai_assistant_context_sources_v1')),
    savedPref
  );
});

test('new chat and Ask AI Assistant inherit folder + emails when a deliverable is selected', () => {
  const proj = SAMPLE_PROJECTS[0];
  const dlv = proj.deliverables[0];
  const h = createHarness({
    projects: SAMPLE_PROJECTS,
    initialSelection: { project: proj, deliverable: dlv },
  });

  // Initial selection picked up on boot.
  assert.equal(h.assistant._state.focusDeliverableId, 'dlv_1');
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: false,
    emails: true,
    folder: true,
    timesheets: false,
    notes: false,
  });

  // Simulate an existing message in the current chat, then click New Chat.
  const firstChat = h.assistant._state.chats.get(h.assistant._state.activeChatId);
  firstChat.messages.push({ role: 'user', text: 'Earlier question' });
  h.document.getElementById('aiNewChatBtn').click();

  assert.equal(h.assistant._state.focusProjectId, '250421');
  assert.equal(h.assistant._state.focusDeliverableId, 'dlv_1');
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: false,
    emails: true,
    folder: true,
    timesheets: false,
    notes: false,
  });

  // Clear to All Projects, then invoke focusProject("250421", { deliverableId, deliverableName }).
  h.getAllProjectsChip().click();
  assert.equal(h.assistant._state.focusProjectId, '');
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: true,
    emails: false,
    folder: false,
    timesheets: true,
    notes: true,
  });

  h.assistant.focusProject('250421', { deliverableId: 'dlv_2', deliverableName: 'Submittal Review' });
  assert.equal(h.assistant._state.focusDeliverableId, 'dlv_2');
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: false,
    emails: true,
    folder: true,
    timesheets: false,
    notes: false,
  });
});

test('deliverable on a project without a folder falls back cleanly to emails only', async () => {
  const proj = SAMPLE_PROJECTS[1];
  const dlv = proj.deliverables[0];
  const h = createHarness({ projects: SAMPLE_PROJECTS });

  h.assistant.syncFromSelection({ project: proj, deliverable: dlv });
  await h.sendText('Any email updates?');

  assert.equal(h.startRunCalls.length, 1);
  assert.equal(h.startRunCalls[0].focusProjectId, '250999');
  assert.equal(h.startRunCalls[0].focusDeliverableId, 'dlv_nf');
  assert.equal(h.startRunCalls[0].includeProjectFolder, false);
  assert.deepEqual(plain(h.startRunCalls[0].contextSources), ['emails']);
});

test('emails cannot be picked for a model that cannot read Outlook, and come back for one that can', async () => {
  const h = createHarness({
    projects: SAMPLE_PROJECTS,
    storedContextSources: { deliverables: true, emails: true, folder: false, timesheets: false, notes: false },
    emailAccess: {
      desktopOutlook: { available: false, message: 'Desktop Outlook did not respond.' },
      agents: {
        codex: { available: true, via: 'codex_connector', message: '' },
        claude: { available: false, via: '', message: 'Desktop Outlook did not respond.' },
        antigravity: { available: false, via: '', message: 'Desktop Outlook did not respond.' },
      },
    },
  });
  h.assistant._state.agents.push({ kind: 'claude', displayName: 'Claude Code', isInstalled: true, executablePath: 'claude' });
  h.assistant._state.chosenAgentKind = 'claude';

  let menu = h.openContextMenu();
  await new Promise((r) => setImmediate(r));
  menu = h.document.getElementById('aiContextMenuPopover');

  const emailsBox = walkElements(menu, (n) => n.tagName === 'INPUT')[1];
  assert.equal(emailsBox.disabled, true);
  assert.equal(emailsBox.checked, false);
  assert.match(menu.textContent, /Claude Code can't read your Outlook here: Desktop Outlook did not respond\. Switch to Codex CLI for emails\./);
  const emailPresets = walkElements(menu, (n) => n.tagName === 'BUTTON' && n.textContent.includes('emails'));
  assert.ok(emailPresets.length >= 2);
  assert.ok(emailPresets.every((b) => b.disabled));

  // The saved choice is kept, but not sent with Claude Code.
  assert.equal(h.assistant._state.contextSources.emails, true);
  await h.sendText('What changed this week?');
  assert.deepEqual(plain(h.startRunCalls[0].contextSources), ['deliverables']);

  // Codex reads Outlook through its connector, so emails attach again.
  h.assistant._state.chosenAgentKind = 'codex';
  h.assistant._state.chats.get(h.assistant._state.activeChatId).busy = false;
  h.assistant._state.busy = false;
  await h.sendText('And with Codex?');
  assert.deepEqual(plain(h.startRunCalls.at(-1).contextSources), ['deliverables', 'emails']);
});

test('email-reading quick actions are disabled for a model that cannot read Outlook', async () => {
  const h = createHarness({
    projects: SAMPLE_PROJECTS,
    emailAccess: {
      desktopOutlook: { available: false, message: 'Desktop Outlook did not respond.' },
      agents: {
        codex: { available: true, via: 'codex_connector', message: '' },
        claude: { available: false, via: '', message: 'Desktop Outlook did not respond.' },
        antigravity: { available: false, via: '', message: 'Desktop Outlook did not respond.' },
      },
    },
  });
  h.assistant._state.agents.push({ kind: 'claude', displayName: 'Claude Code', isInstalled: true, executablePath: 'claude' });
  h.assistant.open();
  await new Promise((r) => setImmediate(r));

  const pills = () => walkElements(h.document.getElementById('aiQuickRecsBar'), (n) => n.tagName === 'BUTTON');
  const cards = () => walkElements(h.document.getElementById('aiSuggestionsList'), (n) => n.tagName === 'BUTTON');
  const named = (list, text) => list.find((b) => b.textContent.includes(text));

  // Codex reads Outlook through its connector: everything enabled.
  assert.equal(named(pills(), 'Check email').disabled, false);
  assert.equal(named(cards(), 'timesheet').disabled, false);

  // Claude Code can't: checking email and filling the timesheet are off; drafting stays on.
  h.assistant._state.chosenAgentKind = 'claude';
  h.assistant.open(); // re-renders the quick actions for the selected agent
  const pillCheck = named(pills(), 'Check email');
  const pillTimesheet = named(pills(), 'timesheet');
  assert.equal(pillCheck.disabled, true);
  assert.equal(pillTimesheet.disabled, true);
  assert.match(pillCheck.getAttribute('title'), /Claude Code can't read your Outlook here/);
  assert.equal(named(pills(), 'Draft me an email').disabled, false);
  const cardCheck = named(cards(), 'Check my email');
  assert.equal(cardCheck.disabled, true);
  assert.match(cardCheck.textContent, /Switch to Codex CLI for emails/);

  // A stale button still can't start the run.
  const before = h.startRunCalls.length;
  cardCheck.disabled = false;
  cardCheck.click();
  await new Promise((r) => setImmediate(r));
  assert.equal(h.startRunCalls.length, before);
});

test('customizing All Projects context does not prevent deliverable selection from defaulting to folder + emails', () => {
  const h = createHarness({ projects: SAMPLE_PROJECTS });

  // While on All Projects, change context to Message only.
  const menu = h.openContextMenu();
  const messageOnlyBtn = walkElements(menu, (n) => n.tagName === 'BUTTON' && n.textContent.includes('Message only'))[0];
  messageOnlyBtn.click();
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: false,
    emails: false,
    folder: false,
    timesheets: false,
    notes: false,
  });

  // Now select a deliverable: it should still default to folder + emails.
  const proj = SAMPLE_PROJECTS[0];
  const dlv = proj.deliverables[0];
  h.assistant.syncFromSelection({ project: proj, deliverable: dlv });
  assert.deepEqual(plain(h.assistant._state.contextSources), {
    deliverables: false,
    emails: true,
    folder: true,
    timesheets: false,
    notes: false,
  });
});
