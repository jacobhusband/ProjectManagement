const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../script.js'), 'utf8');

function extract(name) {
  const match = source.match(new RegExp(String.raw`^function ${name}\([\s\S]*?^}\r?$`, 'm'));
  assert.ok(match, name);
  return match[0];
}

function extractConst(name) {
  const match = source.match(new RegExp(String.raw`^const ${name} = [^;]+;`, 'm'));
  assert.ok(match, name);
  return match[0].replace(/^const /, 'var ');
}

function load(overrides = {}) {
  const context = vm.createContext({
    // Minimal date helpers matching the app: MM/DD/YYYY at local midnight.
    parseDueStr(value) {
      const m = String(value || '').match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/);
      return m ? new Date(Number(m[3]), Number(m[1]) - 1, Number(m[2])) : null;
    },
    getEffectiveDueStr: (deliverable) => String(deliverable?.due || ''),
    isFinished: (deliverable) => ['Complete', 'Delivered'].includes(deliverable?.status),
    formatWeekKey(date) {
      const d = new Date(date);
      d.setDate(d.getDate() - d.getDay());
      return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'), String(d.getDate()).padStart(2, '0')].join('-');
    },
    ...overrides,
  });
  for (const name of ['TIMESHEET_SUGGESTION_LIMIT', 'TIMESHEET_SUGGESTION_POOL', 'TIMESHEET_SUGGESTION_HISTORY_WEEKS']) {
    vm.runInContext(extractConst(name), context);
  }
  for (const name of ['buildTimesheetWorkSuggestions', 'applyTimesheetSuggestionRanking',
    'getOpenTimesheetDeliverables', 'getTimesheetProjectMatchKey', 'getTimesheetEntryMatchKey',
    'formatTimesheetProjectName', 'openAddTimesheetProjectDialog', 'searchTimesheetProjects']) {
    vm.runInContext(extract(name), context);
  }
  return context;
}

const weekStart = new Date(2026, 11, 20); // Sunday 12/20/2026
const project = (id, name, deliverables) => ({ id, name, nick: '', deliverables });
const row = (projectId, hours) => ({ projectId, hours: { mon: hours } });

const projects = [
  project('260001', 'Due This Week', [{ name: 'Permit Set', due: '12/23/2026', status: 'In progress' }]),
  project('260002', 'Due Next Week', [{ name: 'CDs', due: '12/29/2026', status: 'In progress' }]),
  project('260003', 'Busy Last Week', [{ name: 'RFIs', due: '', status: 'In progress' }]),
  project('260004', 'Already On Sheet', [{ name: 'Survey', due: '12/22/2026', status: 'In progress' }]),
  project('260005', 'Finished', [{ name: 'Record Docs', due: '12/22/2026', status: 'Complete' }]),
  project('260006', 'Dormant', [{ name: 'Someday', due: '', status: 'Waiting' }]),
  project('260007', 'Past Due', [{ name: 'Punch List', due: '12/15/2026', status: 'In progress' }]),
];
const weeks = {
  '2026-12-20': { entries: [row('260004', 2)] },
  '2026-12-13': { entries: [row('260003', 6), row('260003', 3.5)] },
  '2026-11-29': { entries: [row('260002', 2)] },
};

test('local suggestions rank due, past-due and recent work, and skip finished, idle or listed projects', () => {
  const { buildTimesheetWorkSuggestions } = load();
  const result = Array.from(buildTimesheetWorkSuggestions(projects, weeks, weekStart));
  const ids = result.map((item) => item.project.id);
  assert.equal(ids[0], '260001');
  assert.deepEqual([...ids].sort(), ['260001', '260002', '260003', '260007']);
  assert.ok(!ids.includes('260004'), 'already on this week');
  assert.ok(!ids.includes('260005'), 'finished deliverables only');
  assert.ok(!ids.includes('260006'), 'no due date or hours');

  const busy = result.find((item) => item.project.id === '260003');
  assert.deepEqual(Array.from(busy.facts.hoursByWeeksAgo), [9.5, 0, 0, 0]);
  assert.match(busy.reasons.join(' '), /9\.5 h last week/);
  const next = result.find((item) => item.project.id === '260002');
  assert.match(next.reasons.join(' '), /Due .*CDs/);
  assert.match(next.reasons.join(' '), /2 h in the last 4 weeks/);
  assert.match(result.find((item) => item.project.id === '260007').reasons[0], /Past due .*Punch List/);
  assert.deepEqual(Object.keys(result[0].facts).sort(),
    ['deliverables', 'hoursByWeeksAgo', 'id', 'key', 'name', 'pinned']);
});

test('AI ranking reorders suggestions and keeps unranked ones in local order', () => {
  const { applyTimesheetSuggestionRanking } = load();
  const items = [{ key: 'a' }, { key: 'b' }, { key: 'c' }, { key: 'd' }];
  const ordered = applyTimesheetSuggestionRanking(items, [{ key: 'c' }, { key: 'a' }]);
  assert.deepEqual(Array.from(ordered, (item) => item.key), ['c', 'a', 'b', 'd']);
  assert.equal(applyTimesheetSuggestionRanking(items, null), items);
});

test('Add Work shows suggestions, applies the AI order, and hides them while searching', async () => {
  const entries = [];
  const makeList = () => ({
    children: [],
    set innerHTML(_) { this.children = []; },
    get firstElementChild() { return this.children[0]; },
    appendChild(child) { this.children.push(child); },
    replaceChildren(...items) { this.children = items; },
  });
  const nodes = {
    timesheetProjectDlg: {},
    timesheetProjectList: makeList(),
    timesheetProjectSearch: { focus() {}, value: '' },
    timesheetProjectResultsStatus: {},
    timesheetProjectMore: {},
    timesheetProjectSuggestions: { hidden: true },
    timesheetProjectSuggestionList: makeList(),
    timesheetProjectSuggestionNote: {},
  };
  let request;
  const context = load({
    db: projects,
    timesheetDb: { weeks },
    currentTimesheetWeek: weekStart,
    getWeekStartDate: (date) => date,
    window: { pywebview: { api: { rank_timesheet_work_suggestions: async (payload) => {
      request = payload;
      return { status: 'success', model: 'gemini-decision-2',
        ranking: [{ key: 'id:260007' }, { key: 'id:260001' }] };
    } } } },
    document: { getElementById: (id) => nodes[id] },
    el: (tag, props) => ({ tag, ...props, children: [], append(...items) { this.children.push(...items); },
      focus() {}, click() { this.onclick(); } }),
    showDialog: (dialog) => (dialog.open = true),
    closeDlg: (id) => { nodes[id].open = false; },
    requestAnimationFrame: (callback) => callback(),
    getWeekEntries: () => entries,
    setWeekEntries() {},
    addTimesheetEntry: (picked) => entries.push(picked),
  });

  context.openAddTimesheetProjectDialog();
  const box = nodes.timesheetProjectSuggestions;
  const list = nodes.timesheetProjectSuggestionList;
  assert.equal(box.hidden, false);
  assert.match(list.children[0].children[0].textContent, /^260001/);
  assert.equal(request.weekStart, '2026-12-20');
  assert.equal(request.candidates.length, 4);

  await new Promise((resolve) => setImmediate(resolve));
  assert.match(list.children[0].children[0].textContent, /^260007/);
  assert.equal(nodes.timesheetProjectSuggestionNote.textContent, 'Ranked by AI');

  nodes.timesheetProjectSearch.value = 'annex';
  nodes.timesheetProjectSearch.oninput();
  assert.equal(box.hidden, true);
  nodes.timesheetProjectSearch.value = '';
  nodes.timesheetProjectSearch.oninput();
  list.children[0].click();
  assert.equal(nodes.timesheetProjectDlg.open, false);
  assert.equal(entries[0].id, '260007');

  // The Workload Bank picker reuses the dialog without suggestions.
  context.openAddTimesheetProjectDialog({ onSelect() {} });
  assert.equal(box.hidden, true);
});
