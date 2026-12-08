const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const uiSource = fs.readFileSync(path.join(__dirname, '../intake_proposals_ui.js'), 'utf8');

function createHarness(initialProjects = [], { api = {} } = {}) {
  const db = JSON.parse(JSON.stringify(initialProjects));
  const toasts = [];
  let saveCalls = 0;
  let renderCalls = 0;

  const context = {
    console,
    setInterval: () => 1,
    clearInterval: () => {},
    window: {
      addEventListener() {},
      setInterval: () => 1,
      setTimeout: () => 1,
      clearTimeout() {},
      pywebview: { api },
    },
    document: {
      readyState: 'complete',
      visibilityState: 'visible',
      getElementById: () => null,
      addEventListener() {},
      createElement: () => ({ appendChild() {}, append() {}, addEventListener() {}, setAttribute() {}, classList: { toggle() {} }, dataset: {} }),
    },
    db,
    STATUS_CANON: [
      'In progress',
      'Waiting',
      'On hold',
      'Pending Review',
      'Complete',
      'Completed (by others)',
      'Delivered',
    ],
    toast(msg) { toasts.push(msg); },
    async save() { saveCalls += 1; return true; },
    render() { renderCalls += 1; },
    normalizeEmailRef(seed) {
      return {
        raw: seed.raw || seed.url,
        url: seed.url || seed.raw,
        label: seed.label || 'Email',
        source: seed.source || 'url',
        messageId: seed.messageId || '',
      };
    },
    normalizeDeliverableNoteItem(seed) {
      return {
        text: seed.text || '',
        pinned: !!seed.pinned,
        dueDate: seed.dueDate || '',
        emailRefs: seed.emailRefs || [],
        emailRef: seed.emailRef || null,
      };
    },
    normalizeTask(seed) {
      return typeof seed === 'string'
        ? { text: seed, done: false, pinned: false }
        : { text: seed.text || '', done: !!seed.done, pinned: !!seed.pinned };
    },
    setSingleStatus(dlv, status) {
      dlv.status = status;
      dlv.statuses = [status];
      dlv.statusTags = [status.toLowerCase().replace(/\s+/g, '')];
    },
    createDeliverable(seed) {
      return {
        id: seed.id || 'dlv_created_1',
        name: seed.name || '',
        due: seed.due || '',
        status: seed.status || 'In progress',
        statuses: [seed.status || 'In progress'],
        notes: seed.notes || '',
        noteItems: seed.noteItems || [],
        tasks: (seed.tasks || []).map((t) => (typeof t === 'string' ? { text: t, done: false } : t)),
        emailRefs: seed.emailRefs || [],
        emailRef: seed.emailRef || null,
      };
    },
    normalizeProject(raw) {
      return {
        id: raw.id || '',
        name: raw.name || '',
        nick: raw.nick || '',
        path: raw.path || '',
        deliverables: Array.isArray(raw.deliverables) && raw.deliverables.length
          ? raw.deliverables
          : [{ id: 'dlv_default', name: '', due: '', status: 'In progress', notes: '', noteItems: [], tasks: [] }],
      };
    },
    syncDeliverableAttachmentFields() {},
    syncDeliverableWorkItemFields(dlv) {
      dlv.notes = (dlv.noteItems || []).map((n) => n.text).filter(Boolean).join('\n');
    },
  };

  vm.createContext(context);
  vm.runInContext(uiSource, context);

  return {
    api: context.window.aciesIntakeProposals,
    db,
    toasts,
    getSaveCalls: () => saveCalls,
    getRenderCalls: () => renderCalls,
  };
}

test('confirming new_deliverable adds deliverable with email ref and replaces blank placeholder', () => {
  const { api, db } = createHarness([
    {
      id: '251406',
      name: 'BofA - Peppertree Plaza',
      deliverables: [
        { id: 'dlv_empty', name: '', due: '', status: 'In progress', notes: '', noteItems: [], tasks: [] },
      ],
    },
  ]);

  const proposal = {
    id: 'prop_1',
    type: 'new_deliverable',
    email: {
      subject: 'RE: 251406 Record Documents',
      sender: 'Joseph Omole',
      receivedAt: '2026-12-03',
      url: 'https://outlook.office.com/mail/id/1',
    },
  };

  const draft = {
    type: 'new_deliverable',
    targetProjectIndex: 0,
    deliverableName: 'Record Documents',
    due: '',
    status: 'Waiting',
    notes: 'Formal request expected mid-next week.',
    tasksText: 'Verify redlines\nExport PDF set',
    attachEmail: true,
  };

  const target = api.applyDraftToDatabase(proposal, draft);
  assert.equal(target.action, 'new_deliverable');
  assert.equal(db[0].deliverables.length, 1);
  assert.equal(db[0].deliverables[0].name, 'Record Documents');
  assert.equal(db[0].deliverables[0].status, 'Waiting');
  assert.equal(db[0].deliverables[0].due, '');
  assert.equal(db[0].deliverables[0].tasks.length, 2);
  assert.equal(db[0].deliverables[0].emailRef.url, 'https://outlook.office.com/mail/id/1');
  assert.match(db[0].deliverables[0].notes, /Formal request expected/);
  assert.match(db[0].deliverables[0].notes, /RE: 251406 Record Documents/);
});

test('new inbox drafts preselect In progress for Waiting or missing status', () => {
  const { api, db } = createHarness([{ id: '251406', name: 'Peppertree Plaza', deliverables: [] }]);
  const cases = [
    ['Record Documents', 'Waiting', 'In progress'],
    ['Site Survey', undefined, 'In progress'],
    ['Plan Review', 'Pending Review', 'Pending Review'],
  ];

  for (const [name, status, expectedStatus] of cases) {
    const proposal = {
      id: name,
      type: 'new_deliverable',
      project: { id: '251406' },
      deliverable: { name, status },
    };
    const draft = api.getOrCreateDraft(proposal);
    assert.equal(draft.status, expectedStatus);
    api.applyDraftToDatabase(proposal, draft);
    assert.equal(db[0].deliverables.at(-1).status, expectedStatus);
  }
});

test('confirming new_project appends to db without shifting existing project indices', () => {
  const { api, db } = createHarness([
    { id: '250001', name: 'Existing Project', deliverables: [] },
  ]);

  const target = api.applyDraftToDatabase(
    { id: 'prop_2', type: 'new_project', email: {} },
    {
      type: 'new_project',
      projectId: '260105',
      projectName: 'BofA - Burbank',
      projectNick: 'Burbank',
      projectPath: 'M:\\Gensler\\BAC\\2026\\260105 BofA Burbank',
      deliverableName: 'Site Survey',
      due: '2026-12-18',
      status: 'In progress',
      notes: 'Survey scheduled.',
      tasksText: '',
      extraDeliverables: [
        { name: 'Site Survey', due: '12/18/2026', status: 'In progress', notes: '', tasks: [] },
        { name: '50% DD', due: '', status: 'Waiting', notes: 'Follows survey', tasks: [] },
      ],
      attachEmail: false,
    }
  );

  assert.equal(target.action, 'new_project');
  assert.equal(db.length, 2);
  assert.equal(db[0].id, '250001', 'existing project stayed at index 0');
  assert.equal(db[1].id, '260105');
  assert.equal(db[1].deliverables.length, 2);
  assert.equal(db[1].deliverables[0].due, '12/18/2026');
  assert.equal(db[1].deliverables[1].name, '50% DD');
  assert.equal(db[1].deliverables[1].status, 'In progress');
});

test('confirming update_deliverable appends notes/tasks and updates due date while keeping existing data', () => {
  const { api, db } = createHarness([
    {
      id: '251406',
      name: 'BofA - Peppertree Plaza',
      deliverables: [
        {
          id: 'dlv_cd',
          name: '100% CD',
          due: '12/12/2026',
          status: 'In progress',
          statuses: ['In progress'],
          notes: 'Original note',
          noteItems: [{ text: 'Original note', pinned: false, dueDate: '' }],
          tasks: [],
          emailRefs: [],
        },
      ],
    },
  ]);

  const target = api.applyDraftToDatabase(
    {
      id: 'prop_3',
      type: 'update_deliverable',
      email: { subject: 'Schedule update', url: 'https://outlook.office.com/mail/id/99' },
    },
    {
      type: 'update_deliverable',
      targetProjectIndex: 0,
      targetDeliverableId: 'dlv_cd',
      due: '12/19/2026',
      status: '',
      notes: 'Architect extended deadline by one week.',
      tasksText: 'Confirm updated titleblock date',
      attachEmail: true,
    }
  );

  assert.equal(target.action, 'update_deliverable');
  const dlv = db[0].deliverables[0];
  assert.equal(dlv.due, '12/19/2026');
  assert.equal(dlv.status, 'In progress', 'blank status preserves existing status');
  assert.equal(dlv.tasks.length, 1);
  assert.equal(dlv.noteItems.length, 3);
  assert.equal(dlv.emailRefs.length, 1);
});

test('validateDraft rejects invalid dates and missing target projects', () => {
  const { api } = createHarness([{ id: '251406', name: 'BofA', deliverables: [] }]);
  const badDate = api.validateDraft({}, {
    type: 'new_deliverable',
    targetProjectIndex: 0,
    deliverableName: '100% CD',
    due: 'next tuesday',
  });
  assert.equal(badDate.ok, false);

  const missingProject = api.validateDraft({}, {
    type: 'new_deliverable',
    targetProjectIndex: -1,
    deliverableName: '100% CD',
    due: '',
  });
  assert.equal(missingProject.ok, false);
});

test('buildAiPrompt includes active projects and strict JSON instructions', () => {
  const { api } = createHarness([
    {
      id: '251406',
      name: 'BofA - Peppertree Plaza',
      deliverables: [{ id: 'd1', name: '100% CD' }],
    },
  ]);
  const prompt = api.buildAiPrompt(true);
  assert.match(prompt, /251406 — BofA - Peppertree Plaza/);
  assert.match(prompt, /100% CD/);
  assert.match(prompt, /Use "In progress" for new deliverables/);
  assert.match(prompt, /"proposals"/);
});

test('date helpers keep MM/DD/YYYY and describe the day', () => {
  const { api } = createHarness();
  const { parseDraftDate, formatDateValue, describeRelativeDay } = api.dates;
  assert.equal(formatDateValue(parseDraftDate('2026-12-18')), '12/18/2026');
  assert.equal(formatDateValue(parseDraftDate('1/5/27')), '01/05/2027');
  assert.equal(parseDraftDate('next tuesday'), null);
  assert.equal(parseDraftDate('02/30/2026'), null);
  const now = new Date(2026, 11, 3);
  assert.equal(describeRelativeDay(new Date(2026, 11, 3), now), 'today');
  assert.equal(describeRelativeDay(new Date(2026, 11, 4), now), 'tomorrow');
  assert.equal(describeRelativeDay(new Date(2026, 11, 18), now), 'in 15 days');
  assert.equal(describeRelativeDay(new Date(2026, 11, 31), now), 'in 4 weeks');
  assert.equal(describeRelativeDay(new Date(2026, 10, 30), now), '3 days ago');
});

test('drive lookup fills a blank project number and path, but never a path the user chose', () => {
  const { api } = createHarness();
  const { applyFolderLookupToDraft, applyFolderCandidate } = api.folderLookup;

  const draft = { projectId: '', projectName: 'BofA Burbank', projectPath: '', projectPathEdited: false };
  applyFolderLookupToDraft(draft, {
    status: 'exact',
    projectNumber: '250421',
    projectName: 'BofA, 3400 W. Magnolia Blvd., Burbank, CA',
    path: 'M:\\Gensler\\BAC\\2025\\250421 BofA, 3400 W. Magnolia Blvd., Burbank, CA',
  });
  assert.equal(draft.projectId, '250421');
  assert.equal(draft.projectName, 'BofA Burbank', 'a name the AI gave is kept');
  assert.match(draft.projectPath, /250421 BofA/);

  const fresh = { projectId: '261900', projectName: 'BofA Napa', projectPath: 'M:\\Guess\\Wrong', projectPathEdited: false };
  applyFolderLookupToDraft(fresh, { status: 'parent', path: 'M:\\Gensler\\BAC\\2026', projectNumber: '' });
  assert.equal(fresh.projectPath, 'M:\\Gensler\\BAC\\2026', 'the closest parent replaces a guessed path');
  assert.equal(fresh.projectId, '261900');

  const edited = { projectId: '261900', projectName: 'X', projectPath: 'P:\\Mine', projectPathEdited: true };
  applyFolderLookupToDraft(edited, { status: 'exact', projectNumber: '261900', path: 'M:\\Other\\261900 X' });
  assert.equal(edited.projectPath, 'P:\\Mine');

  applyFolderCandidate(edited, { number: '251297', name: 'BofA Montrose', path: 'M:\\Gensler\\BAC\\2025\\251297 BofA Montrose' });
  assert.equal(edited.projectId, '251297');
  assert.equal(edited.projectPath, 'M:\\Gensler\\BAC\\2025\\251297 BofA Montrose');
  assert.equal(edited.projectPathEdited, true);
});

test('drive lookups batch new and unmatched projects only, and fill drafts opened later', async () => {
  const calls = [];
  const lookupApi = {
    async lookup_intake_project_folders(queries, force) {
      calls.push({ queries, force });
      const results = {};
      queries.forEach((q) => {
        results[q.key] = q.key === 'prop_new'
          ? { status: 'parent', path: 'M:\\Gensler\\BAC\\2026', candidates: [] }
          : { status: 'exact', projectNumber: '251208', projectName: 'AAA Elk Grove', path: 'M:\\MBH\\AAA\\251208 AAA Elk Grove', candidates: [] };
      });
      return { status: 'success', results, index: { count: 3 } };
    },
  };
  const { api } = createHarness([{ id: '251406', name: 'BofA - Peppertree Plaza', deliverables: [] }], { api: lookupApi });
  const state = api.getState();
  state.proposals = [
    { id: 'prop_new', status: 'pending', type: 'new_project', project: { id: '261900', name: 'BofA, 50 Pine St., Napa, CA', path: '' }, deliverable: {}, email: { sender: 'a@gensler.com' } },
    { id: 'prop_unmatched', status: 'pending', type: 'new_deliverable', project: { id: '', name: 'AAA Elk Grove' }, deliverable: { name: 'Plans' }, email: {} },
    { id: 'prop_known', status: 'pending', type: 'new_deliverable', project: { id: '251406', name: 'BofA - Peppertree Plaza' }, deliverable: { name: 'Record Documents' }, email: {} },
    { id: 'prop_done', status: 'approved', type: 'new_project', project: { id: '260001', name: 'Old' }, deliverable: {}, email: {} },
  ];

  await api.folderLookup.ensureFolderLookups();
  assert.equal(calls.length, 1);
  assert.deepEqual(Array.from(calls[0].queries, (q) => q.key).sort(), ['prop_new', 'prop_unmatched']);
  assert.equal(calls[0].queries.find((q) => q.key === 'prop_new').sender, 'a@gensler.com');

  const newDraft = api.getOrCreateDraft(state.proposals[0]);
  assert.equal(newDraft.projectPath, 'M:\\Gensler\\BAC\\2026');
  const unmatchedDraft = api.getOrCreateDraft(state.proposals[1]);
  assert.equal(unmatchedDraft.projectId, '251208');
  assert.equal(unmatchedDraft.projectPath, 'M:\\MBH\\AAA\\251208 AAA Elk Grove');

  // Settled lookups are not repeated.
  await api.folderLookup.ensureFolderLookups();
  assert.equal(calls.length, 1);
});
