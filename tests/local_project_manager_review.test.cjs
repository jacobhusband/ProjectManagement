const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'script.js'), 'utf8');
function extract(name) {
  const start = source.indexOf(`function ${name}(`);
  assert.ok(start >= 0, name);
  let paren = source.indexOf('(', start) + 1;
  for (let parens = 1; parens; paren++) {
    if (source[paren] === '(') parens++;
    if (source[paren] === ')') parens--;
  }
  const open = source.indexOf('{', paren);
  let depth = 1;
  let end = open + 1;
  while (depth && end < source.length) {
    if (source[end] === '{') depth++;
    if (source[end] === '}') depth--;
    end++;
  }
  return source.slice(source.slice(start - 6, start) === 'async ' ? start - 6 : start, end);
}
function context(candidateFiles) {
  const scope = vm.createContext({
    copyProjectLocallyDialogState: {
      syncReviewVisible: true,
      localProjectPath: 'C:\\Local Projects\\260243',
      launchContext: null,
      sync: { previewLoaded: true, resolvedServerProjectPath: 'S:\\260243', candidateFiles },
    },
    getLocalProjectManagerServerPathInfo: () => ({ path: 'S:\\260243' }),
    deepCloneJson: (value, fallback) => value ?? fallback,
  });
  for (const name of ['getLocalProjectManagerCopyToServerReviewGroups', 'buildLocalProjectManagerCopyToServerReviewPayload']) {
    vm.runInContext(extract(name), scope);
  }
  return scope;
}

const rows = () => [
  { relativePath: 'Electrical\\E01.dwg', changeType: 'newer', selected: true },
  { relativePath: 'Electrical\\E02.dwg', changeType: 'missing', selected: true },
  { relativePath: 'Electrical\\old.dwg', changeType: 'missing', selected: false, directionLabel: 'Deleted on server' },
  { relativePath: 'Electrical\\gone.dwg', changeType: 'deleted', selected: false, directionLabel: 'Deleted locally' },
];

test('the server review never sends rows that were not preselected', () => {
  const c = context(rows());

  const payload = c.buildLocalProjectManagerCopyToServerReviewPayload();
  const groups = c.getLocalProjectManagerCopyToServerReviewGroups(c.copyProjectLocallyDialogState.sync);

  assert.deepEqual(Array.from(payload.localSelectedRelativePaths), ['Electrical\\E01.dwg', 'Electrical\\E02.dwg']);
  assert.deepEqual(Array.from(groups.skippedFiles, (row) => row.relativePath), ['Electrical\\old.dwg', 'Electrical\\gone.dwg']);
  assert.equal(groups.deleteFiles.length, 0);
});

test('a deletion is only sent once it is explicitly selected, and it is listed as a deletion', () => {
  const candidates = rows();
  candidates[3].selected = true;
  const c = context(candidates);

  const payload = c.buildLocalProjectManagerCopyToServerReviewPayload();
  const groups = c.getLocalProjectManagerCopyToServerReviewGroups(c.copyProjectLocallyDialogState.sync);

  assert.ok(payload.localSelectedRelativePaths.includes('Electrical\\gone.dwg'));
  assert.deepEqual(Array.from(groups.deleteFiles, (row) => row.relativePath), ['Electrical\\gone.dwg']);
  assert.equal(groups.replaceFiles.some((row) => row.changeType === 'deleted'), false);
});

function comparisonContext(result, { localProjectExists = true } = {}) {
  const calls = [];
  const c = context([]);
  Object.assign(c.copyProjectLocallyDialogState, {
    localProjectExists,
    activeTab: 'copy',
    syncReviewVisible: false,
    copyToLocal: { candidateFiles: [] },
  });
  Object.assign(c, {
    copyProjectLocallyDialogSessionId: 0,
    localProjectManagerComparisonRequestId: 0,
    localProjectManagerDirectionRequestIds: { to_local: 0, to_server: 0 },
    window: { pywebview: { api: { compare_project_timestamps: async () => {
      calls.push('compare');
      return result;
    } } } },
    renderCopyProjectLocallyDialog: () => {},
    shouldShowLocalProjectManagerServerPathFallback: () => false,
    normalizeWindowsPath: (value) => value,
    formatCopyProjectLocallySizeLabel: () => '1 MB',
    loadLocalProjectManagerDirectionPreview: async (direction) => {
      calls.push(direction);
      const state = direction === 'to_server'
        ? c.copyProjectLocallyDialogState.sync : c.copyProjectLocallyDialogState.copyToLocal;
      state.previewLoaded = true;
      state.candidateFiles = direction === 'to_server'
        ? [{ relativePath: 'Electrical/E01.dwg', scopeType: 'managed', changeType: 'newer', selected: true }]
        : [];
    },
  });
  for (const name of [
    'normalizeLocalProjectManagerDirectionCandidateFile',
    'applyLocalProjectManagerComparisonDirectionPreviews',
    'buildLocalProjectManagerComparisonBannerMessage',
    'runLocalProjectManagerTimestampComparison',
  ]) vm.runInContext(extract(name), c);
  return { c, calls };
}

function comparisonResult(localCandidates, serverCandidates = []) {
  return {
    status: 'success', summary: serverCandidates.length ? 'mixed' : 'local-newer',
    localToServerCandidates: localCandidates,
    serverToLocalCandidates: serverCandidates,
    conflictCandidateCount: 0,
  };
}

for (const discipline of ['Electrical', 'Plumbing', 'Mechanical']) {
  test(`Work Locally opens newer ${discipline} and Xrefs replacements first`, async () => {
    const paths = [`${discipline}/sheet.dwg`, 'Xrefs/background.dwg'];
    const result = comparisonResult(paths.map((relativePath) => ({
      relativePath, scopeType: 'managed', changeType: 'newer', selectedByDefault: true,
    })));
    const { c } = comparisonContext(result);
    await c.runLocalProjectManagerTimestampComparison();

    assert.equal(c.copyProjectLocallyDialogState.syncReviewVisible, true);
    assert.equal(c.copyProjectLocallyDialogState.activeTab, 'sync');
    const payload = c.buildLocalProjectManagerCopyToServerReviewPayload();
    assert.deepEqual(Array.from(payload.localSelectedRelativePaths), paths);
    assert.deepEqual(Array.from(payload.serverSelectedRelativePaths), []);
    assert.match(c.copyProjectLocallyDialogState.comparisonBannerMessage, /replace the older server copies/);
  });
}

test('mixed changes review local replacements before server downloads', async () => {
  const { c } = comparisonContext(comparisonResult([
    { relativePath: 'Electrical/local.dwg', scopeType: 'managed', changeType: 'newer', selectedByDefault: true },
  ], [
    { relativePath: 'Xrefs/server.dwg', scopeType: 'managed', changeType: 'newer', selectedByDefault: true },
  ]));
  await c.runLocalProjectManagerTimestampComparison();

  assert.equal(c.copyProjectLocallyDialogState.syncReviewVisible, true);
  assert.equal(c.copyProjectLocallyDialogState.copyToLocal.candidateFiles.length, 1);
  assert.deepEqual(Array.from(c.buildLocalProjectManagerCopyToServerReviewPayload().serverSelectedRelativePaths), []);
  assert.match(c.copyProjectLocallyDialogState.comparisonBannerMessage, /local files first/);
});

for (const [name, localCandidates, serverCandidates] of [
  ['server-only changes', [], [{ relativePath: 'Electrical/server.dwg', scopeType: 'managed', changeType: 'newer' }]],
  ['aligned copies', [], []],
  ['local additions outside managed folders', [{ relativePath: 'Arch/new.dwg', scopeType: 'additive_only', changeType: 'missing' }], []],
  ['unmanaged replacements', [{ relativePath: 'Reports/notes.txt', scopeType: 'additive_only', changeType: 'newer' }], []],
]) {
  test(`${name} keep the server-files view`, async () => {
    const { c } = comparisonContext(comparisonResult(localCandidates, serverCandidates));
    await c.runLocalProjectManagerTimestampComparison();
    assert.equal(c.copyProjectLocallyDialogState.syncReviewVisible, false);
    assert.equal(c.copyProjectLocallyDialogState.activeTab, 'copy');
  });
}

test('conflicts still require resolution before showing the replacement review', async () => {
  const result = comparisonResult([
    { relativePath: 'Electrical/local.dwg', scopeType: 'managed', changeType: 'newer' },
  ]);
  Object.assign(result, { summary: 'conflict', conflictCandidateCount: 1 });
  const { c } = comparisonContext(result);
  await c.runLocalProjectManagerTimestampComparison();
  assert.equal(c.copyProjectLocallyDialogState.syncReviewVisible, false);
});

test('first-time local copies do not run a comparison', async () => {
  const { c, calls } = comparisonContext(null, { localProjectExists: false });
  await c.runLocalProjectManagerTimestampComparison();
  assert.deepEqual(calls, []);
  assert.equal(c.copyProjectLocallyDialogState.syncReviewVisible, false);
});

test('older comparison responses check local changes before server changes', async () => {
  const { c, calls } = comparisonContext({ status: 'success', summary: 'local-newer' });
  await c.runLocalProjectManagerTimestampComparison();
  assert.deepEqual(calls, ['compare', 'to_server', 'to_local']);
  assert.equal(c.copyProjectLocallyDialogState.syncReviewVisible, true);
});

test('failed comparisons do not offer a replacement', async () => {
  const { c } = comparisonContext({ status: 'error', message: 'Server unavailable' });
  await c.runLocalProjectManagerTimestampComparison();
  assert.equal(c.copyProjectLocallyDialogState.syncReviewVisible, false);
  assert.equal(c.copyProjectLocallyDialogState.comparisonBannerMessage, 'Server unavailable');
  assert.equal(c.copyProjectLocallyDialogState.comparisonLoading, false);
});


function reviewUiContext(candidateFiles) {
  function makeEl(tag, props = {}, children = []) {
    const node = {
      tagName: tag.toUpperCase(),
      props: { ...props },
      className: props.className || '',
      textContent: props.textContent || '',
      checked: props.checked,
      children: [],
      appendChild(child) {
        if (child) this.children.push(child);
        return child;
      },
      append(...items) {
        items.forEach((child) => this.appendChild(child));
      },
      replaceChildren(...items) {
        this.children = items.filter(Boolean);
      },
    };
    (Array.isArray(children) ? children : [children]).forEach((child) => node.appendChild(child));
    return node;
  }

  let renderCount = 0;
  const scope = vm.createContext({
    el: makeEl,
    copyProjectLocallyDialogState: {
      syncReviewVisible: true,
      localProjectPath: 'C:\\Local Projects\\260243',
      launchContext: null,
      sync: { previewLoaded: true, resolvedServerProjectPath: 'S:\\260243', candidateFiles },
    },
    getLocalProjectManagerServerPathInfo: () => ({ path: 'S:\\260243' }),
    deepCloneJson: (value, fallback) => value ?? fallback,
    splitLocalProjectManagerRelativePath: (p) => String(p || '').split(/[\\/]+/).filter(Boolean),
    formatLocalProjectManagerTimestampLabel: (v) => String(v || ''),
    renderLocalProjectManagerEmptyState: (container, msg) => container.appendChild(makeEl('div', { textContent: msg })),
    renderCopyProjectLocallyDialog: () => {
      renderCount++;
    },
    getRenderCount: () => renderCount,
  });

  for (const name of [
    'getLocalProjectManagerCopyToServerReviewGroups',
    'buildLocalProjectManagerCopyToServerReviewPayload',
    'filterLocalProjectManagerReviewItems',
    'createLocalProjectManagerFilterBar',
    'createLocalProjectManagerReviewFileRow',
    'createLocalProjectManagerReviewSection',
    'describeSkippedLocalProjectManagerReviewFile',
    'toggleLocalProjectManagerReviewCandidate',
    'setLocalProjectManagerReviewCandidatesSelected',
    'renderLocalProjectManagerCopyToServerReview',
  ]) {
    vm.runInContext(extract(name), scope);
  }
  return { scope, makeEl };
}

function findNodes(root, predicate, out = []) {
  if (!root) return out;
  if (predicate(root)) out.push(root);
  (root.children || []).forEach((child) => findNodes(child, predicate, out));
  return out;
}

test('review rows render checkboxes that exclude unchecked files and allow opting in deletions', () => {
  const candidates = rows();
  const { scope, makeEl } = reviewUiContext(candidates);
  const container = makeEl('div');

  scope.renderLocalProjectManagerCopyToServerReview(container, scope.copyProjectLocallyDialogState.sync);
  const checkboxes = findNodes(container, (n) => n.tagName === 'INPUT' && n.props.type === 'checkbox');
  assert.equal(checkboxes.length, 4);

  // Uncheck Electrical\E01.dwg
  const e01Box = checkboxes.find((box) => box.props['aria-label'] === 'Include E01.dwg');
  assert.equal(e01Box.checked, true);
  e01Box.props.onchange({ target: { checked: false } });
  assert.equal(candidates[0].selected, false);
  assert.equal(scope.getRenderCount(), 1);

  // Opt in Electrical\gone.dwg (deleted locally) from "Not copied"
  const goneBox = checkboxes.find((box) => box.props['aria-label'] === 'Include gone.dwg');
  assert.equal(goneBox.checked, false);
  goneBox.props.onchange({ target: { checked: true } });
  assert.equal(candidates[3].selected, true);

  const payload = scope.buildLocalProjectManagerCopyToServerReviewPayload();
  assert.deepEqual(
    Array.from(payload.localSelectedRelativePaths),
    ['Electrical\\E02.dwg', 'Electrical\\gone.dwg']
  );
  assert.deepEqual(Array.from(payload.localSelectedDeletionRelativePaths), ['Electrical\\gone.dwg']);

  // Re-render and verify "Delete from server" section now appears
  scope.renderLocalProjectManagerCopyToServerReview(container, scope.copyProjectLocallyDialogState.sync);
  const sectionTitles = findNodes(container, (n) => n.className === 'local-project-manager-review-title').map(
    (n) => n.textContent
  );
  assert.ok(sectionTitles.includes('Delete from server (1)'));
  assert.ok(sectionTitles.includes('Not copied (2)'));
});


test('pull from server review renders checkboxes and builds incremental server-to-local payload', () => {
  const pullCandidates = [
    { relativePath: 'Xrefs\\A-FP01.dwg', changeType: 'newer', selected: true, directionLabel: 'Newer than local' },
    { relativePath: 'Xrefs\\A-FP02.dwg', changeType: 'missing', selected: true, directionLabel: 'Missing locally' },
    { relativePath: 'Electrical\\gone.dwg', changeType: 'missing', selected: false, directionLabel: 'Deleted locally' },
  ];
  const { scope, makeEl } = reviewUiContext([]);
  scope.copyProjectLocallyDialogState.localProjectExists = true;
  scope.copyProjectLocallyDialogState.syncReviewVisible = false;
  scope.copyProjectLocallyDialogState.pullReviewVisible = true;
  scope.copyProjectLocallyDialogState.copyToLocal = {
    previewLoaded: true,
    resolvedServerProjectPath: 'S:\\260243',
    candidateFiles: pullCandidates,
  };
  for (const name of [
    'getLocalProjectManagerDirectionState',
    'buildLocalProjectManagerDirectionSelectionPayload',
    'buildLocalProjectManagerCopyToLocalConfirmPayload',
    'buildLocalProjectManagerCombinedConfirmPayload',
    'getLocalProjectManagerPullFromServerReviewGroups',
    'describeSkippedLocalProjectManagerPullFile',
    'renderLocalProjectManagerPullFromServerReview',
  ]) {
    vm.runInContext(extract(name), scope);
  }

  const container = makeEl('div');
  scope.renderLocalProjectManagerPullFromServerReview(container, scope.copyProjectLocallyDialogState.copyToLocal);
  const checkboxes = findNodes(container, (n) => n.tagName === 'INPUT' && n.props.type === 'checkbox');
  assert.equal(checkboxes.length, 3);

  // Uncheck A-FP01.dwg so only A-FP02.dwg is pulled
  const fp01Box = checkboxes.find((b) => b.props['aria-label'] === 'Include A-FP01.dwg');
  fp01Box.props.onchange({ target: { checked: false } });

  const payload = scope.buildLocalProjectManagerCombinedConfirmPayload();
  assert.equal(payload.action, 'sync');
  assert.deepEqual(Array.from(payload.serverSelectedRelativePaths), ['Xrefs\\A-FP02.dwg']);
  assert.deepEqual(Array.from(payload.localSelectedRelativePaths), []);
});

test('conflict resolution view renders Open buttons, Keep Both, and batch controls for multiple conflicts', () => {
  const { scope, makeEl } = reviewUiContext([]);
  scope.formatCopyProjectLocallySizeLabel = (n) => `${n} B`;
  scope.copyProjectLocallyDialogState.comparisonSummary = {
    conflictCandidateCount: 2,
    conflictCandidates: [
      { relativePath: 'Electrical\\E01.dwg', localPath: 'C:\\L\\E01.dwg', serverPath: 'S:\\E01.dwg', localMtime: 1700000100, serverMtime: 1700000200, localSize: 100, serverSize: 120 },
      { relativePath: 'Electrical\\E02.dwg', localPath: 'C:\\L\\E02.dwg', serverPath: 'S:\\E02.dwg', localMtime: 1700000300, serverMtime: 1700000400, localSize: 200, serverSize: 220 },
    ],
  };
  for (const name of ['renderLocalProjectManagerConflictResolutionView']) {
    vm.runInContext(extract(name), scope);
  }
  const container = makeEl('div');
  scope.renderLocalProjectManagerConflictResolutionView(container);
  const buttonTexts = findNodes(container, (n) => n.tagName === 'BUTTON').map((b) => b.textContent);
  assert.ok(buttonTexts.includes('Keep All Local'));
  assert.ok(buttonTexts.includes('Keep All Server'));
  assert.equal(buttonTexts.filter((t) => t === 'Open').length, 4);
  assert.equal(buttonTexts.filter((t) => t === 'Keep Both').length, 2);
});

test('batch conflict resolution submits one confirmed request for the reviewed files', async () => {
  const { scope } = reviewUiContext([]);
  const conflicts = [{ relativePath: 'Electrical\\E01.dwg' }, { relativePath: 'Electrical\\E02.dwg' }];
  let confirmed = false;
  let refreshes = 0;
  const requests = [];
  Object.assign(scope, {
    confirmAction: async () => confirmed,
    toast: () => {},
    autoCompareTimestampsAndSelectTab: async () => { refreshes++; },
    window: { pywebview: { api: {
      resolve_local_project_manager_conflicts: async (...request) => {
        requests.push(request);
        return { status: 'success', resolvedFiles: conflicts, failedFiles: [] };
      },
    } } },
  });
  vm.runInContext(extract('resolveLocalProjectManagerConflicts'), scope);

  await scope.resolveLocalProjectManagerConflicts(conflicts, 'keep_server');
  assert.equal(requests.length, 0);
  assert.equal(scope.copyProjectLocallyDialogState.conflictResolving, false);

  confirmed = true;
  await scope.resolveLocalProjectManagerConflicts(conflicts, 'keep_server');
  assert.equal(requests.length, 1);
  assert.deepEqual(Array.from(requests[0][2]), conflicts.map((file) => file.relativePath));
  assert.equal(requests[0][3], 'keep_server');
  assert.equal(refreshes, 1);
  assert.equal(scope.copyProjectLocallyDialogState.conflictResolving, false);
});

test('review filter bar filters rows and lockWarning renders lock badge', () => {
  const candidates = [
    { relativePath: 'Electrical\\E01.dwg', changeType: 'newer', selected: true },
    { relativePath: 'Xrefs\\A-FP.dwg', changeType: 'newer', selected: false, lockWarning: 'Drawing is currently open in AutoCAD by alex.' },
  ];
  const { scope, makeEl } = reviewUiContext(candidates);
  const container = makeEl('div');

  scope.renderLocalProjectManagerCopyToServerReview(container, scope.copyProjectLocallyDialogState.sync);
  const lockNodes = findNodes(container, (n) => n.props.className === 'local-project-manager-lock-warning');
  assert.equal(lockNodes.length, 1);
  assert.match(lockNodes[0].props.textContent, /alex/);

  scope.copyProjectLocallyDialogState.reviewFilterQuery = 'xrefs';
  scope.renderLocalProjectManagerCopyToServerReview(container, scope.copyProjectLocallyDialogState.sync);
  const visibleRows = findNodes(container, (n) => String(n.props.className || '').includes('local-project-manager-review-row'));
  assert.equal(visibleRows.length, 1);
});

test('combined confirm payload supports includeBoth and autoDisableWorkLocally', () => {
  const scope = vm.createContext({
    copyProjectLocallyDialogState: {
      localProjectExists: true,
      syncReviewVisible: true,
      autoDisableWorkLocally: true,
      localProjectPath: 'C:\\Local Projects\\260243',
      launchContext: null,
      sync: {
        previewLoaded: true,
        resolvedServerProjectPath: 'S:\\260243',
        candidateFiles: [
          { relativePath: 'Electrical\\E01.dwg', changeType: 'newer', selected: true },
        ],
      },
      copyToLocal: {
        previewLoaded: true,
        resolvedServerProjectPath: 'S:\\260243',
        candidateFiles: [
          { relativePath: 'Xrefs\\A-FP.dwg', changeType: 'newer', selected: true },
        ],
      },
    },
    getLocalProjectManagerServerPathInfo: () => ({ path: 'S:\\260243' }),
    deepCloneJson: (value, fallback) => value ?? fallback,
  });
  for (const name of [
    'getLocalProjectManagerDirectionState',
    'buildLocalProjectManagerDirectionSelectionPayload',
    'getLocalProjectManagerCopyToServerReviewGroups',
    'buildLocalProjectManagerCopyToServerReviewPayload',
    'buildLocalProjectManagerCopyToLocalConfirmPayload',
    'buildLocalProjectManagerCombinedConfirmPayload',
  ]) {
    vm.runInContext(extract(name), scope);
  }

  const combined = scope.buildLocalProjectManagerCombinedConfirmPayload({ includeBoth: true });
  assert.deepEqual(Array.from(combined.localSelectedRelativePaths), ['Electrical\\E01.dwg']);
  assert.deepEqual(Array.from(combined.serverSelectedRelativePaths), ['Xrefs\\A-FP.dwg']);
  assert.equal(combined.autoDisableWorkLocally, true);
});

test('stale comparison response does not overwrite a newer dialog session', async () => {
  let resolveFirst;
  let callCount = 0;
  const { c } = comparisonContext(null);
  c.window.pywebview.api.compare_project_timestamps = () => new Promise((resolve) => {
    callCount += 1;
    if (callCount === 1) {
      resolveFirst = resolve;
    } else {
      resolve(comparisonResult([
        { relativePath: 'Electrical/NEW.dwg', scopeType: 'managed', changeType: 'newer', selectedByDefault: true },
      ]));
    }
  });

  const firstRun = c.runLocalProjectManagerTimestampComparison();
  c.copyProjectLocallyDialogSessionId += 1;
  await c.runLocalProjectManagerTimestampComparison();
  resolveFirst(comparisonResult([
    { relativePath: 'Electrical/STALE.dwg', scopeType: 'managed', changeType: 'newer', selectedByDefault: true },
  ]));
  await firstRun;

  assert.deepEqual(
    Array.from(c.copyProjectLocallyDialogState.sync.candidateFiles, (entry) => entry.relativePath),
    ['Electrical/NEW.dwg']
  );
});

test('resolveLocalProjectManagerConflicts forwards syncScope and converts UNC server paths', async () => {
  const conflicts = [{ relativePath: 'Documents\\spec.pdf' }];
  const syncScope = { includedPaths: ['Electrical', 'Xrefs', 'Documents'], excludedPaths: [], excludeArchiveFolders: true };
  const requests = [];
  const scope = vm.createContext({
    copyProjectLocallyDialogState: {
      localProjectPath: 'C:\\Local\\260243',
      conflictResolving: false,
      syncScope,
    },
    getLocalProjectManagerServerPathInfo: () => ({ path: '\\\\acies.lan\\cachedrive\\projects2\\260243' }),
    convertPath: (value) => value.replace('\\\\acies.lan\\cachedrive\\projects2\\', 'M:\\'),
    renderCopyProjectLocallyDialog: () => {},
    confirmAction: async () => true,
    toast: () => {},
    autoCompareTimestampsAndSelectTab: async () => {},
    window: {
      pywebview: {
        api: {
          resolve_local_project_manager_conflicts: async (...args) => {
            requests.push(args);
            return { status: 'success', resolvedFiles: conflicts, failedFiles: [] };
          },
        },
      },
    },
  });
  vm.runInContext(extract('resolveLocalProjectManagerConflicts'), scope);

  await scope.resolveLocalProjectManagerConflicts(conflicts, 'keep_local');
  assert.equal(requests.length, 1);
  assert.equal(requests[0][1], 'M:\\260243');
  assert.equal(requests[0][4], syncScope);
});
