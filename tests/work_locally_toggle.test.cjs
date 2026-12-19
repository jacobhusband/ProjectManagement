const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../script.js'), 'utf8');
const dockSource = fs.readFileSync(require('node:path').join(__dirname, '../industry-projects.js'), 'utf8');
function extract(name, from = source) {
  return from.match(new RegExp(`^(?:async )?function ${name}\\([\\s\\S]*?^}\\r?$`, 'm'))[0];
}
function extractConst(name) {
  return source.match(new RegExp(`^const ${name} =[\\s\\S]*?;\\r?$`, 'm'))[0];
}

const SERVER = 'M:\\Clients\\260243 Sample Clinic';
const LOCAL = 'C:\\Users\\Me\\Documents\\Local Projects\\260243 Sample Clinic';

function loadContext(extra = {}) {
  const toasts = [];
  const context = vm.createContext({
    db: [],
    toast: (message, duration) => toasts.push({ message, duration }),
    getActiveDiscipline: () => 'Electrical',
    getSharedToolLaunchEntry: (id) => ({ id, isReady: true }),
    save: async () => { context.saveCount += 1; },
    saveCount: 0,
    toasts,
    ...extra,
  });
  vm.runInContext(
    [
      extractConst('PROJECT_ROOT_SEGMENT_REGEX'),
      extractConst('WORK_LOCALLY_MISSING_COPY_MESSAGE'),
      ...[
        'convertPath', 'normalizeWindowsPath', 'getWindowsPathLeaf', 'getWindowsPathParent',
        'findProjectRootPath', 'normalizeProjectPath', 'isProjectWorkLocally',
        'getProjectLocalFolderPath', 'getProjectActionFolderPath',
        'buildProjectsTabToolLaunchContext', 'getServerLaunchContext',
        'getLaunchContextProjectRoot', 'getLaunchContextProjectId', 'hasLaunchContextProjectPath',
        'openServerProjectFolder', 'launchSharedToolCard',
        'buildDeliverablePdfLookupProject', 'resolveProjectLocalFolder', 'setProjectWorkLocally',
      ].map((name) => extract(name)),
      ...[
        'buildCommandDockGroups', 'updateCommandDockContext', 'toggleCommandDockWorkLocally',
      ].map((name) => extract(name, dockSource)),
    ].join('\n'),
    context
  );
  return context;
}

function classList() {
  const names = new Set();
  return {
    add: (...list) => list.forEach((name) => names.add(name)),
    remove: (...list) => list.forEach((name) => names.delete(name)),
    toggle: (name, force) => {
      if (force === undefined ? !names.has(name) : force) names.add(name);
      else names.delete(name);
    },
    contains: (name) => names.has(name),
  };
}

function makeDock(overrides = {}) {
  return {
    project: null,
    deliverable: null,
    multi: [],
    pendingKey: null,
    items: [],
    root: { classList: classList() },
    context: { classList: classList(), textContent: '', title: '' },
    scope: { textContent: '' },
    input: { placeholder: '' },
    pending: { textContent: '', hidden: true },
    workLocally: { classList: classList(), title: '' },
    workLocallyInput: { checked: false, disabled: true },
    ...overrides,
  };
}

const project = (overrides = {}) => ({
  id: '260243', name: 'Sample Clinic', path: SERVER, localProjectPath: LOCAL, ...overrides,
});

test('tool launch context points at the server folder until Work locally is on', () => {
  const context = loadContext();
  const server = context.buildProjectsTabToolLaunchContext(project(), { name: 'CD' });
  assert.equal(server.projectPath, SERVER);
  assert.equal(server.rootProjectPath, SERVER);
  assert.equal(server.workLocally, false);

  const local = context.buildProjectsTabToolLaunchContext(project({ workLocally: true }), { name: 'CD' });
  assert.equal(local.projectPath, LOCAL);
  assert.equal(local.rootProjectPath, LOCAL);
  assert.equal(local.serverProjectPath, SERVER);
  assert.equal(local.workLocally, true);
  assert.equal(local.projectId, '260243');
});

test('Work Locally copy tool always starts from the server path', () => {
  const context = loadContext();
  const local = context.buildProjectsTabToolLaunchContext(project({ workLocally: true }), {});
  const forCopy = context.getServerLaunchContext(local);
  assert.equal(forCopy.projectPath, SERVER);
  assert.equal(forCopy.rootProjectPath, SERVER);
  assert.equal(forCopy.workLocally, false);

  const server = context.buildProjectsTabToolLaunchContext(project(), {});
  assert.equal(context.getServerLaunchContext(server), server);
  assert.equal(context.getServerLaunchContext(null), null);
});

test('a tool cannot launch on a missing local copy, but the copy tool still can', () => {
  const context = loadContext();
  const noCopy = project({ workLocally: true, localProjectPath: '' });
  const launchContext = context.buildProjectsTabToolLaunchContext(noCopy, {});
  assert.equal(launchContext.projectPath, '');

  // Would fall through to card.click() on a DOM this test does not have.
  assert.equal(context.launchSharedToolCard('toolPublishDwgs', launchContext), false);
  assert.equal(context.toasts.length, 1);
  assert.match(context.toasts[0].message, /no local copy/i);

  context.runLocalProjectManager = () => Promise.resolve();
  assert.equal(context.launchSharedToolCard('toolCopyProjectLocally', launchContext), true);
});

test('quick access searches only the local copy while Work locally is on', () => {
  const context = loadContext();
  const server = context.buildDeliverablePdfLookupProject(project());
  assert.equal(server.path, SERVER);
  assert.equal(server.localProjectPath, LOCAL);

  const local = context.buildDeliverablePdfLookupProject(project({ workLocally: true }));
  assert.equal(local.path, LOCAL);
  assert.equal(local.localProjectPath, LOCAL);
  assert.equal(local.id, '260243');

  const missing = context.buildDeliverablePdfLookupProject(
    project({ workLocally: true, localProjectPath: '' })
  );
  assert.equal(missing.path, '');
  assert.equal(missing.localProjectPath, '');
});

test('turning Work locally on uses the recorded copy and saves', async () => {
  const context = loadContext();
  const target = project();
  assert.equal(await context.setProjectWorkLocally(target, true), true);
  assert.equal(target.workLocally, true);
  assert.equal(target.localProjectPath, LOCAL);
  assert.equal(context.saveCount, 1);

  assert.equal(await context.setProjectWorkLocally(target, false), true);
  assert.equal(target.workLocally, false);
  assert.equal(context.saveCount, 2);
});

test('turning Work locally on adopts an unrecorded copy, and refuses when there is none', async () => {
  const lookups = [];
  const context = loadContext({
    window: {
      pywebview: {
        api: {
          get_local_project_copy_info: async (serverPath) => {
            lookups.push(serverPath);
            return { status: 'success', path: LOCAL, exists: true };
          },
        },
      },
    },
  });
  const unrecorded = project({ localProjectPath: '' });
  assert.equal(await context.setProjectWorkLocally(unrecorded, true), true);
  assert.equal(unrecorded.localProjectPath, LOCAL);
  assert.equal(unrecorded.workLocally, true);
  assert.deepEqual(lookups, [SERVER]);

  const refusing = loadContext({
    window: {
      pywebview: {
        api: {
          get_local_project_copy_info: async () => ({ status: 'success', path: LOCAL, exists: false }),
        },
      },
    },
  });
  const uncopied = project({ localProjectPath: '' });
  assert.equal(await refusing.setProjectWorkLocally(uncopied, true), false);
  assert.ok(!uncopied.workLocally);
  assert.equal(uncopied.localProjectPath, '');
  assert.equal(refusing.saveCount, 0);

  const offline = loadContext({ window: {} });
  assert.equal(await offline.setProjectWorkLocally(project({ localProjectPath: '' }), true), false);
});

test('the flag survives normalizeProject and the project edit modal', () => {
  assert.match(source, /workLocally: project\.workLocally === true,/);
  assert.match(source, /workLocally: existingProject\?\.workLocally === true,/);
  assert.match(source, /localProjectPath: "",\r?\n\s+workLocally: false,/);
});

// ---- Command dock: the project action bar ----------------------------------

function loadDockContext(dock, extra = {}) {
  const calls = [];
  const context = loadContext({
    calls,
    INDUSTRY_STATUS_OPTIONS: [],
    hasStatus: () => false,
    isDeliverablePinned: () => false,
    industryPlural: (count, word) => `${count} ${word}s`,
    getDeliverableToolMenuEntries: () => [],
    getCommandHotkeyEntries: () => [],
    DELIVERABLE_QUICK_ACCESS_ACTIONS: [],
    getDeliverableQuickAccessActionLabel: () => '',
    buildCommandDockTargetGroup: () => null,
    getProjectShortName: (project) => project?.name || '',
    ensureCommandDock: () => dock,
    openProjectDirectory: async (target, kind) => { calls.push(['openProjectDirectory', kind, target.id]); },
    window: {
      pywebview: {
        api: { open_path: async (path) => { calls.push(['open_path', path]); return { status: 'success' }; } },
      },
    },
    ...extra,
  });
  return context;
}

function folderCommand(context, project) {
  const groups = context.buildCommandDockGroups(null, project);
  return groups.find((group) => group.key === 'project').items.find((item) => item.key === 'folder');
}

test('dock folder command opens the server folder until Work locally is on, then the local copy', async () => {
  const context = loadDockContext(makeDock());
  const server = folderCommand(context, project());
  assert.equal(server.label, 'Open project folder');
  assert.equal(server.hidden, false);
  await server.run({ project: project() });
  assert.deepEqual(Array.from(context.calls, (call) => call[0]), ['open_path']);
  assert.equal(context.calls[0][1], SERVER);

  context.calls.length = 0;
  const local = folderCommand(context, project({ workLocally: true }));
  assert.equal(local.label, 'Open local project folder');
  assert.equal(local.hidden, false);
  await local.run({ project: project({ workLocally: true }) });
  assert.deepEqual(Array.from(context.calls, (call) => call.slice(0, 2)), [['openProjectDirectory', 'local']]);
});

test('dock folder command hides when the current mode has no folder to open', () => {
  const context = loadDockContext(makeDock());
  assert.equal(folderCommand(context, project({ path: '', localProjectPath: '' })).hidden, true);
  // Work locally with no local copy: the server folder is not a stand-in.
  assert.equal(folderCommand(context, project({ workLocally: true, localProjectPath: '' })).hidden, true);
  // No project selected yet: the command must stay listed so it can be picked first.
  assert.equal(folderCommand(context, null).hidden, false);
});

test('dock checkbox follows the selected project and is disabled without one', () => {
  const dock = makeDock();
  const context = loadDockContext(dock);

  context.updateCommandDockContext();
  assert.equal(dock.workLocallyInput.disabled, true);
  assert.equal(dock.workLocallyInput.checked, false);
  assert.match(dock.workLocally.title, /select a project/i);

  dock.project = project();
  context.updateCommandDockContext();
  assert.equal(dock.workLocallyInput.disabled, false);
  assert.equal(dock.workLocallyInput.checked, false);
  assert.equal(dock.workLocally.classList.contains('is-checked'), false);
  assert.doesNotMatch(dock.scope.textContent, /local copy/);

  dock.project = project({ workLocally: true });
  context.updateCommandDockContext();
  assert.equal(dock.workLocallyInput.checked, true);
  assert.equal(dock.workLocally.classList.contains('is-checked'), true);
  assert.match(dock.scope.textContent, /working on the local copy/);

  dock.deliverable = { name: 'CD' };
  context.updateCommandDockContext();
  assert.match(dock.scope.textContent, /Acts on 1 deliverable · working on the local copy/);
});

test('dock checkbox saves the change, and springs back with a hint when there is no local copy', async () => {
  const dock = makeDock({ project: project() });
  const context = loadDockContext(dock, {
    renderCommandDockItems: () => context.calls.push(['render']),
  });

  await context.toggleCommandDockWorkLocally(true);
  assert.equal(dock.project.workLocally, true);
  assert.equal(context.saveCount, 1);
  assert.equal(context.toasts.length, 0);
  assert.equal(dock.workLocallyInput.checked, true);
  assert.equal(dock.workLocallyInput.disabled, false);
  assert.ok(context.calls.some((call) => call[0] === 'render'));

  await context.toggleCommandDockWorkLocally(false);
  assert.equal(dock.project.workLocally, false);
  assert.equal(dock.workLocallyInput.checked, false);

  dock.project = project({ localProjectPath: '' });
  dock.workLocallyInput.checked = true; // what the browser does on click, before the handler runs
  await context.toggleCommandDockWorkLocally(true);
  assert.ok(!dock.project.workLocally);
  assert.equal(dock.workLocallyInput.checked, false);
  assert.equal(context.toasts.length, 1);
  assert.match(context.toasts[0].message, /no local copy/i);
  assert.equal(context.saveCount, 2);

  dock.project = null;
  await context.toggleCommandDockWorkLocally(true);
  assert.equal(context.toasts.length, 1);
});

test('the checkbox is part of the dock bar and styled for both themes of the dock', () => {
  const css = fs.readFileSync(require('node:path').join(__dirname, '../industry.css'), 'utf8');
  const modern = fs.readFileSync(require('node:path').join(__dirname, '../modern-workspace.css'), 'utf8');
  assert.match(dockSource, /bar\.append\(context, entry, pending, hint, workLocally, syncSettingsBtn, expand\);/);
  assert.match(dockSource, /workLocallyInput\.addEventListener\("change"/);
  assert.match(css, /\.cmd-work-locally \{/);
  assert.match(css, /\.cmd-work-locally\.is-checked \{/);
  assert.match(css, /\.cmd-work-locally\.is-disabled \{/);
  assert.match(css, /\.plate-sync-notice \{/);
  assert.match(modern, /\.cmd-work-locally/);
});


test('dock checkbox opens Work Locally automatically when toggled on without a local copy', async () => {
  const dock = makeDock({ project: project({ localProjectPath: '' }) });
  const launched = [];
  const context = loadDockContext(dock, {
    renderCommandDockItems: () => {},
    runLocalProjectManager: (ctx) => launched.push(ctx),
  });

  dock.workLocallyInput.checked = true;
  await context.toggleCommandDockWorkLocally(true);

  assert.equal(launched.length, 1);
  assert.equal(launched[0].projectId, '260243');
});


test('command dock shows last synced age when Work locally is on and lastLocalSyncAt is recorded', () => {
  const twoHoursAgo = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString();
  const dock = makeDock({
    project: project({ workLocally: true, lastLocalSyncAt: twoHoursAgo }),
  });
  const context = loadDockContext(dock, {
    formatLocalSyncAgeLabel: vm.runInNewContext(
      `(${extract('formatLocalSyncAgeLabel')})`
    ),
  });

  context.updateCommandDockContext();
  assert.match(dock.scope.textContent, /working on the local copy · synced 2h ago/);
  assert.match(dock.workLocally.title, /last synced 2h ago/);
});

test('a successful first copy records the path and sync time and honors the mode switch', async () => {
  const target = project({ localProjectPath: '' });
  const activityIds = [];
  let result;
  let autoEnableWorkLocally = false;
  const context = loadContext({
    db: [target],
    beginActivity: () => 'copy-activity',
    updateActivity: () => {},
    completeActivity: () => {},
    failActivity: (_, details) => assert.fail(details.message),
    waitForToolTurn: async () => true,
    renderProjectsPreservingExpandedDeliverables: () => {},
    ACTIVITY_STATUS: { SUCCESS: 'success', WARNING: 'warning' },
    openCopyProjectLocallyDialog: async () => ({
      action: 'copy', serverProjectPath: SERVER, autoEnableWorkLocally,
      selectionPayload: { hasSelection: true, selectedFolderNames: ['Electrical'] },
    }),
    window: { pywebview: { api: {
      preview_copy_project_locally: async () => ({ status: 'success' }),
      copy_project_locally: async (_, copyContext) => {
        activityIds.push(copyContext.activityId);
        return result;
      },
    } } },
  });
  vm.runInContext([
    'let localProjectManagerChoosing = false;',
    ...[
      'findProjectByNormalizedPath', 'getLocalProjectManagerLinkedProject',
      'syncLocalProjectManagerProjectPath', 'runLocalProjectManager',
    ].map((name) => extract(name)),
  ].join('\n'), context);
  context.updateCommandDockContext = () => {};

  const launchContext = context.buildProjectsTabToolLaunchContext(target);
  result = { status: 'success', localProjectPath: LOCAL, copiedFileCount: 1, failedFileCount: 0 };
  await context.runLocalProjectManager(launchContext);
  assert.equal(target.localProjectPath, LOCAL);
  assert.ok(Number.isFinite(Date.parse(target.lastLocalSyncAt)));
  assert.ok(!target.workLocally);
  assert.equal(context.saveCount, 1);

  const previousSync = target.lastLocalSyncAt;
  autoEnableWorkLocally = true;
  result = { ...result, failedFileCount: 1 };
  await context.runLocalProjectManager(launchContext);
  assert.equal(target.lastLocalSyncAt, previousSync);
  assert.ok(!target.workLocally);
  assert.equal(context.saveCount, 1);

  result = { ...result, failedFileCount: 0 };
  await context.runLocalProjectManager(launchContext);
  assert.equal(target.workLocally, true);
  assert.equal(context.saveCount, 2);
  assert.deepEqual(activityIds, ['copy-activity', 'copy-activity', 'copy-activity']);
});

function loadSyncScopeContext(extra = {}) {
  const dock = makeDock();
  const context = loadContext({
    ACTIVITY_STATUS: { SUCCESS: 'success', WARNING: 'warning', CANCELLED: 'cancelled', ERROR: 'error' },
    debouncedSave: () => { context.debouncedSaveCount = (context.debouncedSaveCount || 0) + 1; },
    ensureCommandDock: () => dock,
    renderCommandDockItems: () => {},
    renderProjectsPreservingExpandedDeliverables: () => {},
    ...extra,
  });
  vm.runInContext(
    [
      extractConst('DEFAULT_SYNC_ARCHIVE_FOLDER_NAMES'),
      'const projectSyncComparisonCache = new Map();',
      'const activeProjectSyncChecks = new Map();',
      ...[
        'getProjectSyncKey',
        'normalizeSyncScopeRelativePath',
        'isSyncArchiveFolderName',
        'getDefaultProjectSyncScope',
        'normalizeProjectSyncScope',
        'getEffectiveProjectSyncScope',
        'doesSyncScopeIncludePath',
        'getSyncScopeDirState',
        'toggleSyncScopePath',
        'normalizeProjectPendingSyncNotice',
        'formatProjectSyncNoticeBadge',
        'formatProjectSyncRecommendationMessage',
        'buildProjectSyncNoticeFromComparison',
        'getProjectPendingSyncNotice',
        'isProjectSyncChecking',
        'refreshProjectSyncViews',
        'setProjectPendingSyncNotice',
        'dismissProjectSyncNotice',
        'saveProjectSyncNoticeForLater',
        'cancelActiveProjectSyncCheck',
        'runProjectSyncCheckActivity',
        'startInitialProjectSyncDownload',
      ].map((name) => extract(name)),
    ].join('\n'),
    context
  );
  return context;
}

test('default sync scope includes user discipline and Xrefs and excludes Archive at any depth', () => {
  const c = loadSyncScopeContext();
  const scope = c.getDefaultProjectSyncScope();
  assert.deepEqual(Array.from(scope.includedPaths), ['Electrical', 'Xrefs']);
  assert.equal(scope.excludeArchiveFolders, true);
  assert.equal(c.getSyncScopeDirState('Electrical', scope), 'included');
  assert.equal(c.getSyncScopeDirState('Xrefs', scope), 'included');
  assert.equal(c.getSyncScopeDirState('Arch', scope), 'excluded');
  assert.equal(c.getSyncScopeDirState('Electrical\\Archive', scope), 'excluded');
  assert.equal(c.getSyncScopeDirState('Electrical\\Checkset', scope), 'included');

  // Unchecking Electrical\Checkset marks Electrical partial and excludes Checkset.
  const withoutCheckset = c.toggleSyncScopePath(scope, 'Electrical\\Checkset', false);
  assert.equal(c.getSyncScopeDirState('Electrical', withoutCheckset), 'partial');
  assert.equal(c.getSyncScopeDirState('Electrical\\Checkset', withoutCheckset), 'excluded');

  // Explicitly opting into Electrical\Archive includes it; opting into Arch\Permit marks Arch partial.
  const withArchiveAndArchSub = c.toggleSyncScopePath(
    c.toggleSyncScopePath(scope, 'Electrical\\Archive', true),
    'Arch\\2026-12-10 Permit',
    true
  );
  assert.equal(c.getSyncScopeDirState('Electrical\\Archive', withArchiveAndArchSub), 'included');
  assert.equal(c.getSyncScopeDirState('Arch', withArchiveAndArchSub), 'partial');
  assert.equal(c.getSyncScopeDirState('Arch\\2026-12-10 Permit', withArchiveAndArchSub), 'included');
});

test('cancelable sync check attaches deliverable sync notices and supports Deny and Save for later', async () => {
  const activities = [];
  const completed = [];
  const target = project({ workLocally: true });
  const c = loadSyncScopeContext({
    beginActivity: (opts) => { activities.push(opts); return 'sync-check-1'; },
    completeActivity: (id, details) => completed.push({ id, ...details }),
    failActivity: (_, details) => assert.fail(details.message),
    window: {
      pywebview: {
        api: {
          compare_project_timestamps: async () => ({
            status: 'success',
            summary: 'mixed',
            recommendation: 'sync-to-server',
            serverToLocalCandidates: [
              { relativePath: 'Xrefs\\bg.dwg', selectedByDefault: true },
              { relativePath: 'Electrical\\E01.dwg', selectedByDefault: true },
            ],
            localToServerCandidates: [
              { relativePath: 'Electrical\\E02.dwg', selectedByDefault: true },
            ],
            conflictCandidateCount: 0,
          }),
        },
      },
    },
  });

  await c.runProjectSyncCheckActivity(target, { trigger: 'enable_local' });
  assert.equal(activities.length, 1);
  assert.equal(activities[0].toolId, 'toolProjectSyncCheck');
  assert.equal(activities[0].canCancel, true);
  assert.equal(target.pendingSyncNotice.downloadCount, 2);
  assert.equal(target.pendingSyncNotice.uploadCount, 1);
  assert.equal(c.formatProjectSyncNoticeBadge(target.pendingSyncNotice), '↓ 2 download · ↑ 1 upload');
  assert.equal(completed[0].status, 'warning');
  assert.ok(completed[0].syncRecommendation);

  // Save for later keeps the notice persisted on the project for its deliverables.
  await c.saveProjectSyncNoticeForLater(target);
  assert.ok(target.pendingSyncNotice);
  assert.equal(c.saveCount, 1);

  // Deny / dismiss clears the notice.
  await c.dismissProjectSyncNotice(target);
  assert.equal(target.pendingSyncNotice, null);
  assert.equal(c.saveCount, 2);
});

test('toggling Sync OFF only warns about unuploaded local edits, and cancellation leaves no notice', async () => {
  const completed = [];
  const target = project({ workLocally: false });
  const c = loadSyncScopeContext({
    beginActivity: () => 'sync-check-2',
    completeActivity: (id, details) => completed.push({ id, ...details }),
    failActivity: (_, details) => assert.fail(details.message),
    window: {
      pywebview: {
        api: {
          compare_project_timestamps: async () => ({
            status: 'success',
            summary: 'server-newer',
            serverToLocalCandidates: [{ relativePath: 'Xrefs\\bg.dwg', selectedByDefault: true }],
            localToServerCandidates: [],
            conflictCandidateCount: 0,
          }),
        },
      },
    },
  });

  await c.runProjectSyncCheckActivity(target, { trigger: 'disable_local' });
  assert.equal(target.pendingSyncNotice, null);
  assert.equal(completed[0].status, 'success');

  // Cancelled check produces cancelled activity and no notice.
  c.window.pywebview.api.compare_project_timestamps = async () => ({ status: 'cancelled', message: 'Sync check cancelled.' });
  await c.runProjectSyncCheckActivity(target, { trigger: 'enable_local' });
  assert.equal(completed[1].status, 'cancelled');
  assert.equal(target.pendingSyncNotice, null);
});

test('toggling Sync ON without a local copy downloads default folders immediately via cancelable activity', async () => {
  const dock = makeDock({ project: project({ localProjectPath: '' }) });
  const downloaded = [];
  const context = loadDockContext(dock, {
    renderCommandDockItems: () => {},
    startInitialProjectSyncDownload: async (proj) => {
      downloaded.push(proj.id);
      proj.workLocally = true;
      proj.localProjectPath = LOCAL;
      return true;
    },
  });

  dock.workLocallyInput.checked = true;
  await context.toggleCommandDockWorkLocally(true);
  assert.deepEqual(downloaded, ['260243']);
  assert.equal(dock.project.workLocally, true);
});

test('Work Locally is no longer listed in the deliverable tool menu', () => {
  assert.doesNotMatch(source, /"toolBackupDrawings",\s*"toolCopyProjectLocally"/);
  assert.match(source, /id:\s*"toolCopyProjectLocally"[\s\S]*?includeInDeliverableMenu:\s*false/);
});

test('expanding synced folders on an existing local copy downloads missing files and empty folders automatically', async () => {
  const completed = [];
  const copiedRequests = [];
  const ensuredDirs = [];
  const target = project({
    workLocally: true,
    syncScope: {
      includedPaths: ['Electrical', 'Xrefs', 'Mechanical', 'Plumbing'],
      excludedPaths: [],
      excludeArchiveFolders: true,
    },
  });
  const c = loadSyncScopeContext({
    beginActivity: () => 'sync-download-1',
    updateActivity: () => {},
    completeActivity: (id, details) => completed.push({ id, ...details }),
    failActivity: (_, details) => assert.fail(details.message),
    window: {
      pywebview: {
        api: {
          compare_project_timestamps: async () => ({
            status: 'success',
            summary: 'server-additions',
            recommendation: 'copy-to-local',
            serverToLocalCandidates: [
              { relativePath: 'Mechanical\\M01.dwg', changeType: 'missing', selectedByDefault: true },
              { relativePath: 'Electrical\\deleted-local.dwg', changeType: 'missing', selectedByDefault: false },
              { relativePath: 'Electrical\\E01.dwg', changeType: 'newer', selectedByDefault: true },
            ],
            localToServerCandidates: [],
            conflictCandidateCount: 0,
            missingLocalDirectories: ['Mechanical', 'Plumbing'],
          }),
          apply_local_project_manager_copy_to_local: async (localPath, serverPath, relPaths) => {
            copiedRequests.push({ localPath, serverPath, relPaths });
            return {
              status: 'success',
              copiedFiles: relPaths.map((relativePath) => ({ relativePath })),
              copiedFileCount: relPaths.length,
              failedFileCount: 0,
              blockedEntryCount: 0,
            };
          },
          ensure_sync_scope_local_directories: async (localPath, serverPath, dirs) => {
            ensuredDirs.push({ localPath, serverPath, dirs });
            return {
              status: 'success',
              createdDirectories: ['Plumbing'],
              createdDirectoryCount: 1,
            };
          },
        },
      },
    },
  });

  const outcome = await c.runProjectSyncCheckActivity(target, {
    trigger: 'scope_change',
    syncScope: target.syncScope,
    downloadMissing: true,
  });

  // Only missing files selected by default are downloaded automatically; locally deleted and
  // newer-on-server files are NOT overwritten or resurrected.
  assert.equal(copiedRequests.length, 1);
  assert.deepEqual(Array.from(copiedRequests[0].relPaths), ['Mechanical\\M01.dwg']);
  assert.equal(ensuredDirs.length, 1);
  assert.deepEqual(Array.from(ensuredDirs[0].dirs), ['Mechanical', 'Plumbing']);
  assert.equal(outcome.copiedCount, 1);
  assert.equal(outcome.createdDirCount, 1);
  // The existing Electrical\E01.dwg update remains as a review notice.
  assert.equal(target.pendingSyncNotice.downloadCount, 1);
  assert.equal(completed[0].status, 'warning');
  assert.match(completed[0].message, /Downloaded 1 file locally/i);
  assert.ok(Number.isFinite(Date.parse(target.lastLocalSyncAt)));
});

test('saving synced folders with only newly added folders downloads everything and clears pending notice', async () => {
  const completed = [];
  const target = project({
    workLocally: true,
    pendingSyncNotice: {
      summary: 'server-additions',
      recommendation: 'copy-to-local',
      downloadCount: 2,
      uploadCount: 0,
      conflictCount: 0,
      trigger: 'scope_change',
      message: 'Sync recommended: download 2 files from server.',
    },
    syncScope: {
      includedPaths: ['Electrical', 'Xrefs', 'Mechanical', 'Plumbing'],
      excludedPaths: [],
      excludeArchiveFolders: true,
    },
  });
  const c = loadSyncScopeContext({
    beginActivity: () => 'sync-download-2',
    updateActivity: () => {},
    completeActivity: (id, details) => completed.push({ id, ...details }),
    failActivity: (_, details) => assert.fail(details.message),
    window: {
      pywebview: {
        api: {
          compare_project_timestamps: async () => ({
            status: 'success',
            summary: 'server-additions',
            recommendation: 'copy-to-local',
            serverToLocalCandidates: [
              { relativePath: 'Mechanical\\M01.dwg', changeType: 'missing', selectedByDefault: true },
              { relativePath: 'Plumbing\\P01.dwg', changeType: 'missing', selectedByDefault: true },
            ],
            localToServerCandidates: [],
            conflictCandidateCount: 0,
            missingLocalDirectories: ['Mechanical', 'Plumbing'],
          }),
          apply_local_project_manager_copy_to_local: async (_local, _server, relPaths) => ({
            status: 'success',
            copiedFiles: relPaths.map((relativePath) => ({ relativePath })),
            copiedFileCount: relPaths.length,
            failedFileCount: 0,
            blockedEntryCount: 0,
          }),
          ensure_sync_scope_local_directories: async () => ({
            status: 'success',
            createdDirectories: [],
            createdDirectoryCount: 0,
          }),
        },
      },
    },
  });

  await c.runProjectSyncCheckActivity(target, {
    trigger: 'scope_change',
    syncScope: target.syncScope,
    downloadMissing: true,
  });

  assert.equal(target.pendingSyncNotice, null);
  assert.equal(completed[0].status, 'success');
  assert.match(completed[0].message, /2 files downloaded/i);
  assert.equal(completed[0].openFolderPath, LOCAL);
});

test('stale localProjectPath is rejected when missing on disk and triggers initial download', async () => {
  const calls = [];
  const downloaded = [];
  const compareCalls = [];
  const target = project({ workLocally: false, localProjectPath: LOCAL });
  const dock = makeDock({ project: target });
  const context = loadDockContext(dock, {
    renderCommandDockItems: () => {},
    startInitialProjectSyncDownload: async (proj) => {
      downloaded.push(proj.id);
      return true;
    },
    window: {
      pywebview: {
        api: {
          get_local_project_copy_info: async (serverPath, localPath) => {
            calls.push({ serverPath, localPath });
            return { status: 'success', path: LOCAL, exists: false };
          },
          compare_project_timestamps: async () => {
            compareCalls.push('compare');
            return { status: 'error', message: 'Local project path does not exist.' };
          },
        },
      },
    },
  });

  assert.equal(await context.resolveProjectLocalFolder(target), '');
  assert.deepEqual(calls, [{ serverPath: SERVER, localPath: LOCAL }]);
  assert.equal(await context.setProjectWorkLocally(target, true), false);
  assert.equal(target.workLocally, false);
  assert.equal(context.saveCount, 0);

  dock.workLocallyInput.checked = true;
  await context.toggleCommandDockWorkLocally(true);
  assert.deepEqual(downloaded, ['260243']);
  assert.equal(compareCalls.length, 0);

  // Sync check with downloadMissing falls back to initial download when local path is stale.
  const syncDownloaded = [];
  const syncCompareCalls = [];
  const c = loadSyncScopeContext({
    window: {
      pywebview: {
        api: {
          get_local_project_copy_info: async () => ({ status: 'success', path: LOCAL, exists: false }),
          compare_project_timestamps: async () => {
            syncCompareCalls.push('compare');
            return { status: 'error', message: 'Local project path does not exist.' };
          },
        },
      },
    },
  });
  c.startInitialProjectSyncDownload = async (proj) => {
    syncDownloaded.push(proj.id);
    return true;
  };
  assert.equal(
    await c.runProjectSyncCheckActivity(target, { trigger: 'enable_local', downloadMissing: false }),
    null
  );
  assert.equal(syncDownloaded.length, 0);
  assert.equal(
    await c.runProjectSyncCheckActivity(target, { trigger: 'scope_change', downloadMissing: true }),
    null
  );
  assert.deepEqual(syncDownloaded, ['260243']);
  assert.equal(syncCompareCalls.length, 0);
});

test('default sync scope includes all configured disciplines plus Xrefs', () => {
  const c = loadSyncScopeContext({
    userSettings: { discipline: ['Electrical', 'Mechanical'], activeDiscipline: 'Electrical' },
    normalizeDisciplineList: (value) => (Array.isArray(value) ? value : [value]).filter(Boolean),
    getActiveDiscipline: () => 'Electrical',
  });
  const scope = c.getDefaultProjectSyncScope();
  assert.deepEqual(Array.from(scope.includedPaths), ['Electrical', 'Mechanical', 'Xrefs']);
  assert.equal(scope.excludeArchiveFolders, true);
});

test('superseded sync check ignores stale success result and does not overwrite notice', async () => {
  let resolveFirst;
  let markFirstStarted;
  const firstStarted = new Promise((resolve) => { markFirstStarted = resolve; });
  let callCount = 0;
  let nextActivityId = 0;
  const target = project({ workLocally: true, localProjectPath: LOCAL });
  const c = loadSyncScopeContext({
    beginActivity: () => `sync-act-${++nextActivityId}`,
    completeActivity: () => {},
    failActivity: (_, details) => assert.fail(details.message),
    window: {
      pywebview: {
        api: {
          get_local_project_copy_info: async () => ({ status: 'success', path: LOCAL, exists: true }),
          compare_project_timestamps: () => new Promise((resolve) => {
            callCount += 1;
            if (callCount === 1) {
              resolveFirst = resolve;
              markFirstStarted();
            } else {
              resolve({
                status: 'success',
                summary: 'equal',
                recommendation: 'none',
                serverToLocalCandidates: [],
                localToServerCandidates: [],
                conflictCandidateCount: 0,
              });
            }
          }),
          cancel_activity: async () => ({ status: 'success' }),
        },
      },
    },
  });

  const firstRun = c.runProjectSyncCheckActivity(target, { trigger: 'enable_local' });
  await firstStarted;
  await c.runProjectSyncCheckActivity(target, { trigger: 'manual' });
  resolveFirst({
    status: 'success',
    summary: 'server-newer',
    recommendation: 'copy-to-local',
    serverToLocalCandidates: [{ relativePath: 'Electrical\\STALE.dwg', changeType: 'newer', selectedByDefault: true }],
    localToServerCandidates: [],
    conflictCandidateCount: 0,
  });
  const firstOutcome = await firstRun;

  assert.equal(firstOutcome.status, 'cancelled');
  assert.equal(target.pendingSyncNotice, null);
});

test('partial sync keeps remaining unsynced changes in pendingSyncNotice', async () => {
  const target = project({
    workLocally: true,
    localProjectPath: LOCAL,
    pendingSyncNotice: {
      summary: 'mixed',
      recommendation: 'sync-to-server',
      downloadCount: 1,
      uploadCount: 1,
      conflictCount: 0,
      trigger: 'manual',
      checkedAt: new Date().toISOString(),
      message: 'Sync recommended.',
    },
  });
  const context = loadContext({
    db: [target],
    beginActivity: () => 'sync-partial',
    updateActivity: () => {},
    completeActivity: () => {},
    failActivity: (_, details) => assert.fail(details.message),
    waitForToolTurn: async () => true,
    renderProjectsPreservingExpandedDeliverables: () => {},
    ACTIVITY_STATUS: { SUCCESS: 'success', WARNING: 'warning' },
    openCopyProjectLocallyDialog: async () => ({
      action: 'sync',
      serverProjectPath: SERVER,
      localProjectPath: LOCAL,
      serverSelectedRelativePaths: ['Xrefs\\A-FP.dwg'],
      localSelectedRelativePaths: [],
      remainingComparison: {
        summary: 'mixed',
        recommendation: 'sync-to-server',
        conflictCandidateCount: 0,
        serverToLocalCandidates: [{ relativePath: 'Xrefs\\A-FP.dwg', selectedByDefault: true }],
        localToServerCandidates: [{ relativePath: 'Electrical\\E01.dwg', selectedByDefault: true }],
      },
    }),
    window: {
      pywebview: {
        api: {
          preview_copy_project_locally: async () => ({ status: 'success', localProjectExists: true, localProjectPath: LOCAL }),
          apply_local_project_manager_copy_to_local: async () => ({
            status: 'success',
            localProjectPath: LOCAL,
            copiedFiles: [{ relativePath: 'Xrefs\\A-FP.dwg' }],
            copiedFileCount: 1,
            failedFileCount: 0,
            blockedEntries: [],
          }),
        },
      },
    },
  });
  vm.runInContext([
    'let localProjectManagerChoosing = false;',
    'const projectSyncComparisonCache = new Map();',
    ...[
      'findProjectByNormalizedPath', 'getLocalProjectManagerLinkedProject',
      'syncLocalProjectManagerProjectPath', 'getProjectSyncKey',
      'normalizeProjectPendingSyncNotice', 'formatProjectSyncRecommendationMessage',
      'buildProjectSyncNoticeFromComparison', 'setProjectPendingSyncNotice',
      'refreshProjectSyncViews', 'runLocalProjectManager',
    ].map((name) => extract(name)),
  ].join('\n'), context);
  context.updateCommandDockContext = () => {};

  await context.runLocalProjectManager(context.buildProjectsTabToolLaunchContext(target));
  assert.ok(target.pendingSyncNotice);
  assert.equal(target.pendingSyncNotice.downloadCount, 0);
  assert.equal(target.pendingSyncNotice.uploadCount, 1);
});

test('Open server project folder tool is registered in the deliverable tool menu', () => {
  const context = vm.createContext({
    getActiveDisciplineCategoryKey: () => 'electrical',
  });
  vm.runInContext(
    [
      extractConst('SHARED_TOOL_LAUNCH_REGISTRY'),
      extract('getReadySharedToolLaunchEntries'),
      extract('getDeliverableToolMenuEntries'),
    ].join('\n'),
    context
  );
  const entry = context.getDeliverableToolMenuEntries().find((item) => item.id === 'toolOpenServerFolder');
  assert.ok(entry, 'toolOpenServerFolder should be in getDeliverableToolMenuEntries()');
  assert.equal(entry.label, 'Open server project folder');
  assert.equal(entry.menuLabel, 'Open server project folder');
  assert.equal(entry.scope, 'project');
  assert.equal(entry.category, 'general');
});

test('Open server project folder tool always opens the server path even while Work locally is on', async () => {
  const calls = [];
  const context = loadContext({
    openProjectDirectory: async (target, kind) => {
      calls.push({ target, kind });
    },
  });

  const serverLaunch = context.buildProjectsTabToolLaunchContext(project(), { name: 'CD' });
  assert.equal(context.launchSharedToolCard('toolOpenServerFolder', serverLaunch), true);

  const localLaunch = context.buildProjectsTabToolLaunchContext(project({ workLocally: true }), { name: 'CD' });
  assert.equal(context.launchSharedToolCard('toolOpenServerFolder', localLaunch), true);

  const missingLocalLaunch = context.buildProjectsTabToolLaunchContext(
    project({ workLocally: true, localProjectPath: '' }),
    { name: 'CD' }
  );
  assert.equal(context.launchSharedToolCard('toolOpenServerFolder', missingLocalLaunch), true);

  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(calls.length, 3);
  for (const call of calls) {
    assert.equal(call.kind, 'server');
    assert.equal(call.target.path, SERVER);
  }
  assert.equal(context.toasts.length, 0);
});

test('Open server project folder tool shows a toast and never opens a local path when server path is empty', async () => {
  const calls = [];
  const context = loadContext({
    openProjectDirectory: async (target, kind) => {
      calls.push({ target, kind });
    },
  });

  const localOnlyLaunch = context.buildProjectsTabToolLaunchContext(
    project({ path: '', workLocally: true, localProjectPath: LOCAL }),
    { name: 'CD' }
  );
  const result = await context.openServerProjectFolder(localOnlyLaunch);
  assert.equal(result, false);
  assert.equal(calls.length, 0);
  assert.equal(context.toasts.length, 1);
  assert.match(context.toasts[0].message, /no server project path/i);

  const emptyResult = await context.openServerProjectFolder(null);
  assert.equal(emptyResult, false);
  assert.equal(calls.length, 0);
  assert.equal(context.toasts.length, 2);
  assert.match(context.toasts[1].message, /select a project first/i);
});
