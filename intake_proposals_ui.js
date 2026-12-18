(() => {
  "use strict";

  // AI Intake Proposals — Review & Confirmation UI
  //
  // Reads staged proposals from `<app_data_dir>/intake_proposals.json` (and
  // auto-ingested drop files from `<app_data_dir>/intake_queue/`), lets the user
  // inspect email evidence, edit/reassign every field, check for duplicates, and
  // confirm each addition before writing it into the live `db` (`tasks.json`).

  const POLL_INTERVAL_MS = 15000;
  const TYPE_LABELS = {
    new_deliverable: "New Deliverable",
    new_project: "New Project",
    update_deliverable: "Update Deliverable",
  };
  const FALLBACK_STATUSES = [
    "In progress",
    "Waiting",
    "On hold",
    "Pending Review",
    "Complete",
    "Completed (by others)",
    "Delivered",
  ];

  const state = {
    proposals: [],
    pendingCount: 0,
    queueDir: "",
    storePath: "",
    activeTab: "pending", // "pending" | "approved" | "dismissed"
    importDrawerOpen: false,
    loading: false,
    hasLoaded: false, // the first check of the queue has finished
    awaitingFirstLoad: false, // the dialog is open and showing its "checking" state
    busy: false,
    statusMessage: "",
    statusIsError: false,
    drafts: new Map(), // proposalId -> editable draft state
    pollTimer: null,
    initialized: false,
    proposalsSignature: "",
    // proposalId -> { key, status: "loading"|"indexing"|"done"|"unavailable"|"error", result, message }
    folderLookups: new Map(),
    folderLookupInFlight: false,
    folderLookupQueued: false,
    folderLookupForce: false,
    folderLookupTimer: null,
    folderIndexInfo: null,
  };

  const FOLDER_LOOKUP_RETRY_MS = 5000;
  const DAY_MS = 86400000;
  let activeCalendarAnchor = null;
  // Where the card list was scrolled when the calendar opened; scrolling well away closes it.
  let calendarScrollOrigin = null;

  const byId = (id) => document.getElementById(id);

  function api() {
    return window.pywebview?.api || null;
  }

  function getStatusOptions() {
    if (typeof STATUS_CANON !== "undefined" && Array.isArray(STATUS_CANON) && STATUS_CANON.length) {
      return STATUS_CANON;
    }
    return FALLBACK_STATUSES;
  }

  function getProjectsDb() {
    if (typeof db !== "undefined" && Array.isArray(db)) return db;
    if (Array.isArray(window.__intakeTestDb)) return window.__intakeTestDb;
    return [];
  }

  function notify(message, duration = 4000) {
    if (typeof toast === "function") {
      toast(message, duration);
      return;
    }
    if (typeof window.toast === "function") {
      window.toast(message, duration);
      return;
    }
    console.info(`[intake-proposals] ${message}`);
  }

  function formatDateInput(raw) {
    const text = String(raw || "").trim();
    if (!text) return "";
    const isoMatch = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
    if (isoMatch) {
      const y = Number(isoMatch[1]);
      const m = Number(isoMatch[2]);
      const d = Number(isoMatch[3]);
      const dt = new Date(y, m - 1, d);
      if (dt.getFullYear() === y && dt.getMonth() === m - 1 && dt.getDate() === d) {
        return `${String(m).padStart(2, "0")}/${String(d).padStart(2, "0")}/${y}`;
      }
      return "";
    }
    const usMatch = text.match(/^(\d{1,2})\/(\d{1,2})\/(\d{2,4})$/);
    if (usMatch) {
      const m = Number(usMatch[1]);
      const d = Number(usMatch[2]);
      let y = Number(usMatch[3]);
      if (y < 100) y += 2000;
      const dt = new Date(y, m - 1, d);
      if (dt.getFullYear() === y && dt.getMonth() === m - 1 && dt.getDate() === d) {
        return `${String(m).padStart(2, "0")}/${String(d).padStart(2, "0")}/${y}`;
      }
      return "";
    }
    return "";
  }

  function parseDraftDate(value) {
    const normalized = formatDateInput(value);
    if (!normalized) return null;
    const [m, d, y] = normalized.split("/").map(Number);
    return new Date(y, m - 1, d);
  }

  function formatDateValue(date) {
    if (!(date instanceof Date) || Number.isNaN(date.getTime())) return "";
    const m = String(date.getMonth() + 1).padStart(2, "0");
    const d = String(date.getDate()).padStart(2, "0");
    return `${m}/${d}/${date.getFullYear()}`;
  }

  function describeRelativeDay(date, now = new Date()) {
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const target = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    const days = Math.round((target - start) / DAY_MS);
    if (days === 0) return "today";
    if (days === 1) return "tomorrow";
    if (days === -1) return "yesterday";
    const weeks = Math.round(Math.abs(days) / 7);
    // Exact days for the next three weeks, where deadlines are usually counted.
    if (days > 0) return days < 21 ? `in ${days} days` : `in ${weeks} weeks`;
    return -days < 21 ? `${-days} days ago` : `${weeks} weeks ago`;
  }

  function sameFolderPath(a, b) {
    const clean = (value) =>
      String(value || "")
        .trim()
        .replace(/\//g, "\\")
        .replace(/\\+$/, "")
        .toLowerCase();
    return Boolean(clean(a)) && clean(a) === clean(b);
  }

  function normalizeTextKey(value) {
    return String(value || "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, " ")
      .trim();
  }

  function formatProjectOptionLabel(project) {
    if (!project) return "";
    const id = String(project.id || "").trim();
    const name = String(project.name || "").trim();
    const nick = String(project.nick || "").trim();
    const base = id && name ? `${id} — ${name}` : name || id || "(Untitled project)";
    return nick ? `${base} (${nick})` : base;
  }

  function getProjectDeliverablesList(project) {
    if (!project) return [];
    if (typeof getProjectDeliverables === "function") {
      return getProjectDeliverables(project);
    }
    return Array.isArray(project.deliverables) ? project.deliverables : [];
  }

  function matchProjectIndex(projectDraft) {
    const projects = getProjectsDb();
    if (!projects.length || !projectDraft) return -1;

    if (typeof findBestProjectMatch === "function") {
      const best = findBestProjectMatch({
        id: projectDraft.id || "",
        name: projectDraft.name || "",
        nick: projectDraft.nick || "",
        path: projectDraft.path || "",
      });
      if (best && Number.isInteger(best.index) && best.index >= 0 && best.index < projects.length) {
        return best.index;
      }
    }

    const wantId = String(projectDraft.id || "").trim().toLowerCase();
    const wantName = normalizeTextKey(projectDraft.name || "");
    if (wantId) {
      const idx = projects.findIndex(
        (p) => String(p?.id || "").trim().toLowerCase() === wantId
      );
      if (idx >= 0) return idx;
    }
    if (wantName) {
      const exactIdx = projects.findIndex(
        (p) =>
          normalizeTextKey(p?.name) === wantName ||
          normalizeTextKey(p?.nick) === wantName
      );
      if (exactIdx >= 0) return exactIdx;
      const containsIdx = projects.findIndex((p) => {
        const pn = normalizeTextKey(p?.name);
        return pn && (pn.includes(wantName) || wantName.includes(pn));
      });
      if (containsIdx >= 0) return containsIdx;
    }
    return -1;
  }

  function findMatchingDeliverable(project, targetId, targetName) {
    const deliverables = getProjectDeliverablesList(project);
    if (!deliverables.length) return null;
    const cleanId = String(targetId || "").trim();
    if (cleanId) {
      const byIdMatch = deliverables.find((d) => String(d?.id || "").trim() === cleanId);
      if (byIdMatch) return byIdMatch;
    }
    const wantName = normalizeTextKey(targetName);
    if (!wantName) return null;
    const exact = deliverables.find((d) => normalizeTextKey(d?.name) === wantName);
    if (exact) return exact;
    const partial = deliverables.find((d) => {
      const dn = normalizeTextKey(d?.name);
      return dn && (dn.includes(wantName) || wantName.includes(dn));
    });
    return partial || null;
  }

  function newDeliverableStatus(status) {
    const value = String(status || "").trim();
    return !value || value.toLowerCase() === "waiting" ? "In progress" : value;
  }

  function buildInitialDraft(proposal) {
    const proj = proposal.project || {};
    const dlv = proposal.deliverable || {};
    const email = proposal.email || {};
    const matchedProjectIndex = matchProjectIndex(proj);
    const matchedProject = matchedProjectIndex >= 0 ? getProjectsDb()[matchedProjectIndex] : null;
    const matchedDlv = matchedProject
      ? findMatchingDeliverable(
          matchedProject,
          proposal.targetDeliverableId,
          proposal.targetDeliverableName || dlv.name
        )
      : null;

    const tasksText = Array.isArray(dlv.tasks) ? dlv.tasks.join("\n") : "";
    const hasEmailRef = Boolean(email.url || email.subject);

    return {
      type: proposal.type || "new_deliverable",
      targetProjectIndex: matchedProjectIndex,
      targetDeliverableId: matchedDlv?.id || proposal.targetDeliverableId || "",
      projectId: proj.id || "",
      projectName: proj.name || "",
      projectNick: proj.nick || "",
      projectPath: proj.path || "",
      // Set once the user types, browses, or picks a folder, so drive lookups stop overwriting it.
      projectPathEdited: false,
      deliverableName: dlv.name || proposal.targetDeliverableName || "",
      due: formatDateInput(dlv.due) || "",
      status:
        proposal.type === "update_deliverable"
          ? dlv.status || ""
          : newDeliverableStatus(dlv.status),
      notes: dlv.notes || "",
      tasksText,
      extraDeliverables: Array.isArray(proposal.deliverables) ? proposal.deliverables : [],
      attachEmail: hasEmailRef,
    };
  }

  function getOrCreateDraft(proposal) {
    if (!state.drafts.has(proposal.id)) {
      const draft = buildInitialDraft(proposal);
      state.drafts.set(proposal.id, draft);
      // A background drive lookup may have finished before the card was first shown.
      const lookup = state.folderLookups.get(proposal.id);
      if (lookup?.status === "done" && lookup.key === folderQueryKey(buildFolderQuery(proposal, draft))) {
        adoptFolderLookup(proposal, draft, lookup);
      }
    }
    return state.drafts.get(proposal.id);
  }

  function syncDraftsWithProposals(proposals) {
    const validPendingIds = new Set(
      proposals.filter((p) => p.status === "pending").map((p) => p.id)
    );
    for (const id of Array.from(state.drafts.keys())) {
      if (!validPendingIds.has(id)) {
        state.drafts.delete(id);
      }
    }
    for (const id of Array.from(state.folderLookups.keys())) {
      if (!validPendingIds.has(id)) {
        state.folderLookups.delete(id);
      }
    }
  }

  function buildProposalsSignature(proposals) {
    return JSON.stringify(
      (proposals || []).map((p) => [p.id, p.status, p.reviewedAt || "", p.appliedTarget?.label || ""])
    );
  }

  // ---------------------------------------------------------------- P:/M: drive folder lookup

  function folderLookupAvailable() {
    return typeof api()?.lookup_intake_project_folders === "function";
  }

  function buildFolderQuery(proposal, draft) {
    const email = proposal?.email || {};
    return {
      key: proposal.id,
      number: String(draft?.projectId || "").trim(),
      name: String(draft?.projectName || "").trim(),
      nick: String(draft?.projectNick || "").trim(),
      path: String(proposal?.project?.path || "").trim(),
      subject: String(email.subject || "").trim(),
      sender: String(email.sender || "").trim(),
    };
  }

  function folderQueryKey(query) {
    return JSON.stringify([query.number, query.name, query.nick, query.path, query.subject, query.sender]);
  }

  function folderQueryHasTerms(query) {
    return Boolean(query.number || query.name || query.path);
  }

  // New projects need a folder; unmatched cards get one ready in case they switch to New Project.
  function needsFolderLookup(proposal, draft) {
    if (!proposal || proposal.status !== "pending" || !draft) return false;
    return draft.type === "new_project" || !(Number(draft.targetProjectIndex) >= 0);
  }

  function getCurrentFolderLookup(proposal, draft) {
    const entry = state.folderLookups.get(proposal.id);
    if (!entry) return null;
    return entry.key === folderQueryKey(buildFolderQuery(proposal, draft)) ? entry : null;
  }

  function applyFolderLookupToDraft(draft, result) {
    if (!draft || !result) return;
    if (result.status === "exact") {
      if (!String(draft.projectId || "").trim() && result.projectNumber) {
        draft.projectId = result.projectNumber;
      }
      if (!String(draft.projectName || "").trim() && result.projectName) {
        draft.projectName = result.projectName;
      }
    }
    if ((result.status === "exact" || result.status === "parent") && result.path && !draft.projectPathEdited) {
      draft.projectPath = result.path;
    }
  }

  // Fills the draft from a finished lookup. The number or name it fills in changes the
  // query, but the answer still stands, so it is kept under the new key instead of searching again.
  function adoptFolderLookup(proposal, draft, entry) {
    if (!draft || !entry) return;
    applyFolderLookupToDraft(draft, entry.result);
    entry.key = folderQueryKey(buildFolderQuery(proposal, draft));
  }

  function applyFolderCandidate(draft, candidate) {
    if (!draft || !candidate?.path) return;
    if (candidate.number) draft.projectId = candidate.number;
    if (!String(draft.projectName || "").trim() && candidate.name) {
      draft.projectName = candidate.name;
    }
    draft.projectPath = candidate.path;
    draft.projectPathEdited = true;
  }

  function scheduleFolderLookups(delay = 0, { force = false } = {}) {
    if (!folderLookupAvailable()) return;
    if (force) state.folderLookupForce = true;
    if (state.folderLookupTimer) window.clearTimeout(state.folderLookupTimer);
    state.folderLookupTimer = window.setTimeout(() => {
      state.folderLookupTimer = null;
      void ensureFolderLookups();
    }, delay);
  }

  async function ensureFolderLookups() {
    if (!folderLookupAvailable()) return;
    if (state.folderLookupInFlight) {
      state.folderLookupQueued = true;
      return;
    }
    const force = state.folderLookupForce;
    state.folderLookupForce = false;

    const batch = [];
    state.proposals.forEach((proposal) => {
      if (proposal.status !== "pending") return;
      // Before a card is shown, search with the proposal as the AI wrote it. Drafts are only
      // built once the dialog opens, after the project list has loaded.
      const draft = state.drafts.get(proposal.id) || {
        type: proposal.type,
        projectId: proposal.project?.id || "",
        projectName: proposal.project?.name || "",
        projectNick: proposal.project?.nick || "",
        targetProjectIndex: matchProjectIndex(proposal.project),
      };
      if (!needsFolderLookup(proposal, draft)) return;
      const query = buildFolderQuery(proposal, draft);
      if (!folderQueryHasTerms(query)) return;
      const key = folderQueryKey(query);
      const existing = state.folderLookups.get(proposal.id);
      const settled = existing && existing.key === key && existing.status !== "indexing" && existing.status !== "loading";
      if (settled && !force) return;
      state.folderLookups.set(proposal.id, { key, status: "loading", result: null, message: "" });
      batch.push({ query, key, proposal });
    });
    if (!batch.length) return;

    state.folderLookupInFlight = true;
    let retryIndexing = false;
    try {
      const res = await api().lookup_intake_project_folders(
        batch.map((item) => item.query),
        force
      );
      state.folderIndexInfo = res?.index || state.folderIndexInfo;
      batch.forEach(({ key, proposal }) => {
        const entry = { key, status: "error", result: null, message: res?.message || "" };
        if (res?.status === "success") {
          entry.status = "done";
          entry.result = res.results?.[proposal.id] || null;
          const draft = state.drafts.get(proposal.id);
          // Only fill the draft if the user did not change the search while it ran.
          if (draft && folderQueryKey(buildFolderQuery(proposal, draft)) === key) {
            adoptFolderLookup(proposal, draft, entry);
          }
        } else if (res?.status === "indexing") {
          entry.status = "indexing";
          retryIndexing = true;
        } else if (res?.status === "unavailable") {
          entry.status = "unavailable";
        }
        state.folderLookups.set(proposal.id, entry);
      });
    } catch (err) {
      batch.forEach(({ key, proposal }) => {
        state.folderLookups.set(proposal.id, {
          key,
          status: "error",
          result: null,
          message: `Could not search the project drives: ${err?.message || err}`,
        });
      });
    } finally {
      state.folderLookupInFlight = false;
      if (byId("intakeProposalsDlg")?.open) {
        renderDialog();
      }
      if (state.folderLookupQueued) {
        state.folderLookupQueued = false;
        scheduleFolderLookups(0);
      } else if (retryIndexing) {
        scheduleFolderLookups(FOLDER_LOOKUP_RETRY_MS);
      }
    }
  }

  function buildEmailRefFromProposal(proposal) {
    const email = proposal?.email || {};
    const url = String(email.url || "").trim();
    if (!url) return null;
    const subject = String(email.subject || "").trim();
    const label = subject || "Outlook Email";
    const seed = {
      raw: url,
      url,
      label,
      source: "url",
      messageId: String(email.messageId || "").trim(),
    };
    if (typeof normalizeEmailRef === "function") {
      return normalizeEmailRef(seed);
    }
    return seed;
  }

  function formatEmailContextLine(email) {
    if (!email) return "";
    const parts = [];
    if (email.subject) parts.push(`Email: "${email.subject}"`);
    if (email.sender) parts.push(`from ${email.sender}`);
    if (email.receivedAt) parts.push(`(${email.receivedAt})`);
    return parts.join(" ");
  }

  function parseTasksFromText(tasksText) {
    return String(tasksText || "")
      .split(/\r?\n/)
      .map((line) => line.trim().replace(/^[-*•]\s*/, "").trim())
      .filter(Boolean);
  }

  function validateDraft(proposal, draft) {
    const projects = getProjectsDb();
    const dueRaw = String(draft.due || "").trim();
    if (dueRaw && !formatDateInput(dueRaw)) {
      return { ok: false, error: "Due date must be MM/DD/YYYY (or leave blank)." };
    }

    if (draft.type === "new_project") {
      if (!String(draft.projectId || "").trim() && !String(draft.projectName || "").trim()) {
        return { ok: false, error: "Enter a Project ID or Project Name." };
      }
      return { ok: true, error: "" };
    }

    const projIdx = Number(draft.targetProjectIndex);
    if (!Number.isInteger(projIdx) || projIdx < 0 || projIdx >= projects.length) {
      return {
        ok: false,
        error: "Select an existing project, or switch this card to New Project.",
      };
    }

    if (draft.type === "new_deliverable") {
      if (!String(draft.deliverableName || "").trim()) {
        return { ok: false, error: "Enter a Deliverable name." };
      }
      return { ok: true, error: "" };
    }

    if (draft.type === "update_deliverable") {
      const targetProj = projects[projIdx];
      const deliverables = getProjectDeliverablesList(targetProj);
      const targetDlv = deliverables.find((d) => d.id === draft.targetDeliverableId);
      if (!targetDlv) {
        return { ok: false, error: "Select an existing deliverable to update." };
      }
      const hasChange = Boolean(
        dueRaw ||
          String(draft.status || "").trim() ||
          String(draft.notes || "").trim() ||
          parseTasksFromText(draft.tasksText).length ||
          (draft.attachEmail && proposal?.email?.url)
      );
      if (!hasChange) {
        return { ok: false, error: "Add a note, task, due date, or status change to apply." };
      }
      return { ok: true, error: "" };
    }

    return { ok: false, error: "Unsupported proposal type." };
  }

  function buildDeliverableFromDraft(proposal, draft, seedOverride = null) {
    const emailRef = draft.attachEmail ? buildEmailRefFromProposal(proposal) : null;
    const rawNote = seedOverride ? String(seedOverride.notes || "").trim() : String(draft.notes || "").trim();
    const emailLine =
      draft.attachEmail && proposal?.email && !rawNote.includes(proposal.email.subject || "\0")
        ? formatEmailContextLine(proposal.email)
        : "";
    const combinedNote = [rawNote, emailLine].filter(Boolean).join("\n").trim();

    const noteItems = [];
    if (combinedNote) {
      const itemSeed = {
        text: combinedNote,
        pinned: false,
        dueDate: "",
        ...(emailRef ? { emailRefs: [emailRef], emailRef } : {}),
      };
      noteItems.push(
        typeof normalizeDeliverableNoteItem === "function"
          ? normalizeDeliverableNoteItem(itemSeed)
          : itemSeed
      );
    }

    const taskTexts = seedOverride
      ? Array.isArray(seedOverride.tasks)
        ? seedOverride.tasks
        : []
      : parseTasksFromText(draft.tasksText);

    const statusValue = seedOverride
      ? newDeliverableStatus(seedOverride.status)
      : String(draft.status || "In progress").trim() || "In progress";

    const dueNormalized = formatDateInput(seedOverride ? seedOverride.due : draft.due);
    const nameValue = String(seedOverride ? seedOverride.name : draft.deliverableName).trim();

    const seed = {
      name: nameValue,
      due: dueNormalized,
      status: statusValue,
      notes: combinedNote,
      noteItems,
      tasks: taskTexts,
      ...(emailRef ? { emailRefs: [emailRef], emailRef } : {}),
    };

    if (typeof createDeliverable === "function") {
      const created = createDeliverable(seed);
      if (typeof setSingleStatus === "function" && statusValue) {
        setSingleStatus(created, statusValue);
      }
      return created;
    }

    return {
      id: `dlv_${Math.random().toString(36).slice(2, 10)}`,
      ...seed,
      statuses: [statusValue],
    };
  }

  function applyDraftToDatabase(proposal, draft) {
    const validation = validateDraft(proposal, draft);
    if (!validation.ok) {
      throw new Error(validation.error);
    }

    const projects = getProjectsDb();

    if (draft.type === "new_project") {
      const deliverables = [];
      const primaryName = String(draft.deliverableName || "").trim();
      const primaryNotes = String(draft.notes || "").trim();
      const primaryTasks = parseTasksFromText(draft.tasksText);

      if (primaryName || primaryNotes || primaryTasks.length) {
        deliverables.push(buildDeliverableFromDraft(proposal, draft));
      }

      const seenNames = new Set(
        deliverables.map((d) => normalizeTextKey(d.name)).filter(Boolean)
      );
      (draft.extraDeliverables || []).forEach((extra) => {
        const key = normalizeTextKey(extra?.name);
        if (!key || seenNames.has(key)) return;
        seenNames.add(key);
        deliverables.push(buildDeliverableFromDraft(proposal, draft, extra));
      });

      const rawProject = {
        id: String(draft.projectId || "").trim(),
        name: String(draft.projectName || "").trim(),
        nick: String(draft.projectNick || "").trim(),
        path: String(draft.projectPath || "").trim(),
        deliverables,
      };
      const normalized =
        typeof normalizeProject === "function" ? normalizeProject(rawProject) : rawProject;
      projects.push(normalized);

      return {
        action: "new_project",
        projectId: normalized.id,
        projectName: normalized.name,
        deliverableCount: normalized.deliverables?.length || 0,
        label: `Created project ${formatProjectOptionLabel(normalized)}`,
      };
    }

    const targetProject = projects[Number(draft.targetProjectIndex)];
    if (!targetProject) {
      throw new Error("Target project no longer exists.");
    }

    if (draft.type === "new_deliverable") {
      const newDeliverable = buildDeliverableFromDraft(proposal, draft);
      if (!Array.isArray(targetProject.deliverables)) {
        targetProject.deliverables = [];
      }
      // Replace a single blank placeholder deliverable if the project had one.
      if (
        targetProject.deliverables.length === 1 &&
        !String(targetProject.deliverables[0]?.name || "").trim() &&
        !String(targetProject.deliverables[0]?.notes || "").trim() &&
        !String(targetProject.deliverables[0]?.due || "").trim()
      ) {
        targetProject.deliverables[0] = newDeliverable;
      } else {
        targetProject.deliverables.push(newDeliverable);
      }

      return {
        action: "new_deliverable",
        projectId: targetProject.id || "",
        projectName: targetProject.name || "",
        deliverableId: newDeliverable.id || "",
        deliverableName: newDeliverable.name || "",
        label: `Added "${newDeliverable.name}" to ${formatProjectOptionLabel(targetProject)}`,
      };
    }

    // update_deliverable
    const deliverables = getProjectDeliverablesList(targetProject);
    const targetDlv = deliverables.find((d) => d.id === draft.targetDeliverableId);
    if (!targetDlv) {
      throw new Error("Selected deliverable was not found on this project.");
    }

    const emailRef = draft.attachEmail ? buildEmailRefFromProposal(proposal) : null;
    const nextDue = formatDateInput(draft.due);
    if (nextDue) {
      targetDlv.due = nextDue;
    }

    const nextStatus = String(draft.status || "").trim();
    if (nextStatus) {
      if (typeof setSingleStatus === "function") {
        setSingleStatus(targetDlv, nextStatus);
      } else {
        targetDlv.status = nextStatus;
        targetDlv.statuses = [nextStatus];
      }
    }

    const rawNote = String(draft.notes || "").trim();
    const emailLine =
      draft.attachEmail && proposal?.email && !rawNote.includes(proposal.email.subject || "\0")
        ? formatEmailContextLine(proposal.email)
        : "";
    const combinedNote = [rawNote, emailLine].filter(Boolean).join("\n").trim();

    if (combinedNote) {
      if (!Array.isArray(targetDlv.noteItems)) {
        targetDlv.noteItems = [];
      }
      const noteSeed = {
        text: combinedNote,
        pinned: false,
        dueDate: "",
        ...(emailRef ? { emailRefs: [emailRef], emailRef } : {}),
      };
      targetDlv.noteItems.push(
        typeof normalizeDeliverableNoteItem === "function"
          ? normalizeDeliverableNoteItem(noteSeed)
          : noteSeed
      );
    }

    const taskTexts = parseTasksFromText(draft.tasksText);
    if (taskTexts.length) {
      if (!Array.isArray(targetDlv.tasks)) {
        targetDlv.tasks = [];
      }
      if (!Array.isArray(targetDlv.noteItems)) {
        targetDlv.noteItems = [];
      }
      const existingNotesSet = new Set(
        targetDlv.noteItems.map((n) => String(n?.text || "").trim())
      );
      taskTexts.forEach((text) => {
        const taskObj =
          typeof normalizeTask === "function" ? normalizeTask({ text }) : { text, done: false };
        targetDlv.tasks.push(taskObj);
        if (!existingNotesSet.has(text)) {
          const noteSeed = { text, pinned: false, dueDate: "" };
          targetDlv.noteItems.push(
            typeof normalizeDeliverableNoteItem === "function"
              ? normalizeDeliverableNoteItem(noteSeed)
              : noteSeed
          );
          existingNotesSet.add(text);
        }
      });
    }

    if (emailRef) {
      const existingRefs = Array.isArray(targetDlv.emailRefs) ? [...targetDlv.emailRefs] : [];
      const alreadyLinked = existingRefs.some(
        (ref) => String(ref?.url || ref?.raw || "").trim() === String(emailRef.url || emailRef.raw || "").trim()
      );
      if (!alreadyLinked) {
        existingRefs.push(emailRef);
        targetDlv.emailRefs = existingRefs;
        targetDlv.emailRef = existingRefs[0] || null;
      }
    }

    if (typeof syncDeliverableAttachmentFields === "function") {
      syncDeliverableAttachmentFields(targetDlv);
    }
    if (typeof syncDeliverableWorkItemFields === "function") {
      syncDeliverableWorkItemFields(targetDlv);
    }

    return {
      action: "update_deliverable",
      projectId: targetProject.id || "",
      projectName: targetProject.name || "",
      deliverableId: targetDlv.id || "",
      deliverableName: targetDlv.name || "",
      label: `Updated "${targetDlv.name}" on ${formatProjectOptionLabel(targetProject)}`,
    };
  }

  async function persistDatabase() {
    if (typeof save === "function") {
      const ok = await save();
      if (ok === false) {
        throw new Error("Could not save tasks.json. Proposal kept pending.");
      }
      if (typeof render === "function") {
        render();
      }
      return true;
    }
    return true;
  }

  function setStatusBanner(message = "", isError = false) {
    state.statusMessage = String(message || "").trim();
    state.statusIsError = Boolean(isError);
    const banner = byId("intakeStatusBanner");
    if (!banner) return;
    banner.textContent = state.statusMessage;
    banner.classList.toggle("is-error", state.statusIsError);
    banner.hidden = !state.statusMessage;
  }

  function updateHeaderBadge() {
    const btn = byId("intakeProposalsBtn");
    const badge = byId("intakeProposalsBadge");
    const pill = byId("intakePendingPill");
    const count = Number(state.pendingCount || 0);

    if (badge) {
      badge.textContent = count > 99 ? "99+" : String(count);
      badge.hidden = count <= 0;
    }
    if (btn) {
      btn.classList.toggle("has-pending", count > 0);
      btn.title =
        count > 0
          ? `AI Intake Proposals — ${count} pending confirmation`
          : "AI Intake Proposals — review proposed deliverables & projects before saving";
    }
    if (pill) {
      pill.textContent = `${count} pending`;
      pill.classList.toggle("is-empty", count <= 0);
    }
  }

  function setImportDrawerOpen(isOpen) {
    state.importDrawerOpen = Boolean(isOpen);
    const drawer = byId("intakeImportDrawer");
    const toggleBtn = byId("intakeToggleImportBtn");
    if (drawer) drawer.hidden = !state.importDrawerOpen;
    if (toggleBtn) toggleBtn.setAttribute("aria-expanded", String(state.importDrawerOpen));
    if (state.importDrawerOpen) {
      byId("intakeJsonInput")?.focus();
    }
  }

  function buildAiPrompt(includeActiveProjects = true) {
    const lines = [
      "Review my recent Outlook emails and propose any new projects, new deliverables, or updates/notes to existing deliverables.",
      "",
      "Rules:",
      "- Do NOT invent scope or delivery deadlines. Leave `due` as an empty string \"\" unless the email states an actual deadline.",
      "- Use `MM/DD/YYYY` for `due` dates.",
      "- Use \"In progress\" for new deliverables, including initial deliverables on new projects. On `update_deliverable`, omit `status` or leave it as \"\" unless the email changes the status. Allowed values are \"In progress\", \"Waiting\", \"Pending Review\", \"On hold\", \"Complete\", \"Completed (by others)\", and \"Delivered\".",
      "- Always include the source email's subject, sender, receivedAt, url (Outlook web link if available), and a brief excerpt.",
      "- Return ONLY valid JSON matching the schema below:",
      "",
      "```json",
      JSON.stringify(
        {
          proposals: [
            {
              type: "new_deliverable",
              confidence: "high",
              summary: "Why this email requires a new deliverable",
              project: { id: "251406", name: "BofA - Peppertree Plaza", nick: "", path: "" },
              deliverable: {
                name: "Record Documents",
                due: "",
                status: "In progress",
                notes: "Short engineering context from the email.",
                tasks: ["Optional follow-up task"],
              },
              email: {
                subject: "RE: 251406 Record Documents",
                sender: "Sender Name <sender@example.com>",
                receivedAt: "2026-12-03",
                url: "https://outlook.office.com/mail/id/...",
                excerpt: "Relevant quote from email",
              },
            },
            {
              type: "new_project",
              confidence: "medium",
              summary: "New project kickoff email not in active list",
              project: { id: "260101", name: "New Project Name, City, CA", nick: "", path: "" },
              deliverable: {
                name: "Site Survey",
                due: "12/15/2026",
                status: "In progress",
                notes: "Kickoff notes.",
                tasks: [],
              },
              email: { subject: "...", sender: "...", receivedAt: "...", url: "", excerpt: "..." },
            },
            {
              type: "update_deliverable",
              confidence: "high",
              summary: "Deadline moved or client sent follow-up note",
              project: { id: "251406", name: "BofA - Peppertree Plaza" },
              targetDeliverableName: "100% CD",
              deliverable: {
                due: "12/18/2026",
                status: "",
                notes: "Architect pushed 100% CD due date to 12/18/2026.",
                tasks: [],
              },
              email: { subject: "...", sender: "...", receivedAt: "...", url: "", excerpt: "..." },
            },
          ],
        },
        null,
        2
      ),
      "```",
    ];

    if (includeActiveProjects) {
      const projects = getProjectsDb();
      if (projects.length) {
        lines.push("", "Active projects in my database (use exact project id/name when matching):");
        projects.slice(0, 120).forEach((p) => {
          const dlvNames = getProjectDeliverablesList(p)
            .map((d) => String(d?.name || "").trim())
            .filter(Boolean)
            .slice(0, 8);
          const dlvSummary = dlvNames.length ? ` | Deliverables: ${dlvNames.join(", ")}` : "";
          lines.push(`- ${formatProjectOptionLabel(p)}${dlvSummary}`);
        });
      }
    }

    return lines.join("\n");
  }

  async function copyToClipboard(text, successMsg) {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      notify(successMsg);
    } catch (err) {
      setStatusBanner(`Could not copy to clipboard: ${err?.message || err}`, true);
    }
  }

  function createEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function buildMatchAssessment(proposal, draft) {
    const projects = getProjectsDb();
    if (draft.type === "new_project") {
      const existingIdx = matchProjectIndex({
        id: draft.projectId,
        name: draft.projectName,
        nick: draft.projectNick,
        path: draft.projectPath,
      });
      if (existingIdx >= 0) {
        return {
          level: "warn",
          text: `Possible duplicate project: "${formatProjectOptionLabel(projects[existingIdx])}" already exists in your database.`,
        };
      }
      return {
        level: "ok",
        text: "Ready to create a new project in your database.",
      };
    }

    const projIdx = Number(draft.targetProjectIndex);
    if (!Number.isInteger(projIdx) || projIdx < 0 || projIdx >= projects.length) {
      return {
        level: "warn",
        text: "No existing project matched automatically. Choose a project below or switch to New Project.",
      };
    }

    const targetProj = projects[projIdx];
    if (draft.type === "new_deliverable") {
      const dup = findMatchingDeliverable(targetProj, "", draft.deliverableName);
      if (dup) {
        return {
          level: "warn",
          text: `Possible duplicate: "${dup.name}" already exists on ${formatProjectOptionLabel(targetProj)}. Rename it or switch to Update Deliverable.`,
          duplicateDeliverableId: dup.id,
        };
      }
      return {
        level: "ok",
        text: `Will add deliverable to ${formatProjectOptionLabel(targetProj)}.`,
      };
    }

    // update_deliverable
    const deliverables = getProjectDeliverablesList(targetProj);
    const targetDlv = deliverables.find((d) => d.id === draft.targetDeliverableId);
    if (!targetDlv) {
      return {
        level: "warn",
        text: `Matched ${formatProjectOptionLabel(targetProj)}, but no matching deliverable was found. Select one below or switch to New Deliverable.`,
      };
    }
    const currentInfo = [
      targetDlv.due ? `Due: ${targetDlv.due}` : "No due date",
      targetDlv.status ? `Status: ${targetDlv.status}` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    return {
      level: "ok",
      text: `Will update "${targetDlv.name}" (${currentInfo}) on ${formatProjectOptionLabel(targetProj)}.`,
    };
  }

  function renderEmailEvidenceBox(proposal) {
    const email = proposal?.email || {};
    if (!email.subject && !email.sender && !email.url && !email.excerpt) return null;

    const box = createEl("div", "intake-email-box");
    const top = createEl("div", "intake-email-top");
    const icon = createEl("span", "intake-email-icon");
    icon.appendChild(createIcon("mail"));
    const subjectWrap = createEl("div", "intake-email-heading");
    subjectWrap.appendChild(
      createEl("div", "intake-email-subject", email.subject || "(No subject)")
    );
    const sender = splitEmailSender(email.sender);
    const received = formatEmailReceived(email.receivedAt);
    if (sender.name || sender.address || received.text) {
      const meta = createEl("div", "intake-email-meta");
      if (sender.name) meta.appendChild(createEl("span", "intake-email-sender", sender.name));
      if (sender.address) {
        meta.appendChild(createEl("span", "intake-email-address", sender.address));
      }
      if (received.text) {
        const time = createEl("time", "intake-email-date", received.text);
        if (received.iso) time.dateTime = received.iso;
        if (received.text !== String(email.receivedAt).trim()) {
          time.title = `Received ${email.receivedAt}`;
        }
        meta.appendChild(time);
      }
      subjectWrap.appendChild(meta);
    }
    top.append(icon, subjectWrap);

    if (email.url) {
      const openBtn = createEl("button", "btn ghost tiny intake-email-open", "Open in Outlook");
      openBtn.type = "button";
      openBtn.addEventListener("click", () => {
        if (typeof openExternalUrl === "function") {
          openExternalUrl(email.url);
        } else if (api()?.open_url) {
          void api().open_url(email.url);
        } else {
          window.open(email.url, "_blank", "noopener,noreferrer");
        }
      });
      top.appendChild(openBtn);
    }

    box.appendChild(top);
    if (email.excerpt) {
      box.appendChild(createEl("blockquote", "intake-email-excerpt", email.excerpt));
    }
    return box;
  }

  // "Jane Doe <jane@x.com>" -> { name: "Jane Doe", address: "jane@x.com" }
  function splitEmailSender(raw) {
    const text = String(raw || "").trim();
    if (!text) return { name: "", address: "" };
    const match = text.match(/^(.*?)\s*<([^<>]+)>\s*$/);
    if (match) {
      const name = match[1].replace(/^["']|["']$/g, "").trim();
      return name ? { name, address: match[2].trim() } : { name: match[2].trim(), address: "" };
    }
    return { name: text, address: "" };
  }

  // Shows "Mon, Dec 7, 2026" (plus the time when one was given); anything unrecognised stays as written.
  function formatEmailReceived(raw) {
    const text = String(raw || "").trim();
    if (!text) return { text: "", iso: "" };
    const dateOnly = text.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    const parsed = dateOnly
      ? new Date(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]))
      : /^\d{4}-\d{2}-\d{2}T/.test(text)
        ? new Date(text)
        : null;
    if (!parsed || Number.isNaN(parsed.getTime())) return { text, iso: "" };
    const opts = { weekday: "short", month: "short", day: "numeric", year: "numeric" };
    if (!dateOnly) {
      opts.hour = "numeric";
      opts.minute = "2-digit";
    }
    try {
      return { text: parsed.toLocaleString(undefined, opts), iso: text };
    } catch {
      return { text, iso: "" };
    }
  }

  function createIcon(kind) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "15");
    svg.setAttribute("height", "15");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const shapes = {
      calendar: ["M8 2v4", "M16 2v4", "M3 10h18", "M5 4h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z"],
      check: ["M20 6 9 17l-5-5"],
      folder: ["M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2z"],
      alert: ["M12 9v4", "M12 17h.01", "M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"],
      mail: ["M4 5h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z", "m22 7-10 6L2 7"],
    };
    (shapes[kind] || []).forEach((d) => {
      const path = document.createElementNS(ns, "path");
      path.setAttribute("d", d);
      svg.appendChild(path);
    });
    return svg;
  }

  function closeDueDateCalendar(restoreFocus = false) {
    activeCalendarAnchor = null;
    calendarScrollOrigin = null;
    if (typeof closeInlineCalendar === "function") {
      closeInlineCalendar({ restoreFocus });
    } else {
      document.getElementById("inlineCalendarPicker")?.remove();
    }
  }

  function openDueDateCalendar(anchor, draft, onChange, { isUpdate = false } = {}) {
    const current = parseDraftDate(draft.due);
    const commit = (date) => {
      draft.due = date ? formatDateValue(date) : "";
      onChange();
    };

    // A second click on the same field closes its calendar.
    if (activeCalendarAnchor === anchor && document.getElementById("inlineCalendarPicker")) {
      closeDueDateCalendar(true);
      return;
    }

    if (typeof renderInlineCalendar === "function" && typeof mountInlineCalendarPopup === "function") {
      const start = current || new Date();
      const container = createEl("div", "inline-calendar-picker intake-calendar-popup");
      container.id = "inlineCalendarPicker";
      container.setAttribute("role", "dialog");
      container.setAttribute("aria-label", isUpdate ? "Choose a new due date" : "Choose a due date");
      const calendar = renderInlineCalendar(
        start.getFullYear(),
        start.getMonth(),
        (date) => {
          commit(date);
          closeDueDateCalendar(true);
        },
        () => closeDueDateCalendar(true),
        { selectedDate: current }
      );
      if (current) {
        const clearBtn = createEl("button", "btn ghost", isUpdate ? "Keep current" : "No due date");
        clearBtn.type = "button";
        clearBtn.title = isUpdate ? "Leave the deliverable's due date unchanged" : "Remove the due date";
        clearBtn.addEventListener("click", () => {
          commit(null);
          closeDueDateCalendar(true);
        });
        calendar.querySelector(".calendar-footer")?.prepend(clearBtn);
      }
      container.appendChild(calendar);
      mountInlineCalendarPopup(anchor, container);
      activeCalendarAnchor = anchor;
      calendarScrollOrigin = anchor.closest(".intake-dialog-body")?.scrollTop ?? null;
      return;
    }

    // Without the app's calendar (tests, partial loads), fall back to the browser's date picker.
    const picker = anchor.parentElement;
    let native = picker?.querySelector("input.intake-native-date");
    if (!native && picker) {
      native = createEl("input", "intake-native-date");
      native.type = "date";
      native.tabIndex = -1;
      native.setAttribute("aria-hidden", "true");
      native.addEventListener("change", () => {
        const match = String(native.value || "").match(/^(\d{4})-(\d{2})-(\d{2})$/);
        commit(match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : null);
      });
      picker.appendChild(native);
    }
    if (!native) return;
    native.value = current
      ? `${current.getFullYear()}-${String(current.getMonth() + 1).padStart(2, "0")}-${String(current.getDate()).padStart(2, "0")}`
      : "";
    try {
      native.showPicker();
    } catch {
      native.click();
    }
  }

  function renderDueDateField(proposal, draft, { spanClass, currentDue = "" }) {
    const isUpdate = draft.type === "update_deliverable";
    const field = createEl("div", `intake-field ${spanClass}`);
    const label = createEl("label", "", isUpdate ? "New Due Date" : "Due Date");
    label.id = `intakeDueLabel_${proposal.id}`;
    field.appendChild(label);

    const picker = createEl("div", "intake-date-picker");
    const trigger = createEl("button", "intake-date-trigger");
    trigger.type = "button";
    trigger.dataset.field = "due";
    trigger.setAttribute("aria-haspopup", "dialog");
    trigger.setAttribute("aria-describedby", label.id);
    const icon = createEl("span", "intake-date-icon");
    icon.appendChild(createIcon("calendar"));
    const text = createEl("span", "intake-date-text");
    const valueEl = createEl("span", "intake-date-value");
    const metaEl = createEl("span", "intake-date-meta");
    text.append(valueEl, metaEl);
    trigger.append(icon, text);

    const clearBtn = createEl("button", "intake-date-clear", "×");
    clearBtn.type = "button";
    clearBtn.dataset.field = "due-clear";
    clearBtn.title = isUpdate ? "Keep the current due date" : "Remove the due date";
    clearBtn.setAttribute("aria-label", clearBtn.title);

    const sync = () => {
      const date = parseDraftDate(draft.due);
      picker.classList.toggle("has-value", Boolean(date));
      clearBtn.hidden = !date;
      if (date) {
        const weekday = date.toLocaleDateString("en-US", { weekday: "short" });
        valueEl.textContent = formatDateValue(date);
        metaEl.textContent = `${weekday} · ${describeRelativeDay(date)}`;
        const spoken = date.toLocaleDateString("en-US", {
          weekday: "long",
          month: "long",
          day: "numeric",
          year: "numeric",
        });
        trigger.setAttribute("aria-label", `${isUpdate ? "New due date" : "Due date"} ${spoken}. Choose a date`);
      } else {
        valueEl.textContent = isUpdate ? "Keep current" : "No due date";
        metaEl.textContent = isUpdate ? (currentDue ? `Now ${currentDue}` : "None set now") : "Pick a date";
        trigger.setAttribute(
          "aria-label",
          isUpdate
            ? `Keep the current due date${currentDue ? ` ${currentDue}` : ""}. Choose a new date`
            : "No due date. Choose a date"
        );
      }
      trigger.title = valueEl.textContent + (metaEl.textContent ? ` (${metaEl.textContent})` : "");
    };
    sync();

    trigger.addEventListener("click", (event) => {
      event.preventDefault();
      openDueDateCalendar(trigger, draft, sync, { isUpdate });
    });
    trigger.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" && event.altKey) {
        event.preventDefault();
        openDueDateCalendar(trigger, draft, sync, { isUpdate });
      } else if ((event.key === "Delete" || event.key === "Backspace") && draft.due) {
        event.preventDefault();
        draft.due = "";
        sync();
      }
    });
    clearBtn.addEventListener("click", () => {
      draft.due = "";
      sync();
      trigger.focus();
    });

    picker.append(trigger, clearBtn);
    field.appendChild(picker);
    return field;
  }

  function describeFolderLookupWait(entry) {
    if (entry?.status === "indexing") {
      return "Listing every project folder on P: and M:. The first search can take a couple of minutes; later ones are instant.";
    }
    return "Searching the P: and M: drives…";
  }

  function renderFolderLookupStatus(proposal, draft) {
    if (!folderLookupAvailable()) return null;
    const query = buildFolderQuery(proposal, draft);
    const box = createEl("div", "intake-folder-status");
    box.setAttribute("role", "status");

    if (!folderQueryHasTerms(query)) {
      box.classList.add("is-idle");
      box.appendChild(createEl("span", "intake-folder-text", "Enter a project number or name to search the P: and M: drives."));
      return box;
    }

    const entry = getCurrentFolderLookup(proposal, draft);
    if (!entry || entry.status === "loading" || entry.status === "indexing") {
      box.classList.add("is-loading");
      box.appendChild(createEl("span", "intake-spinner"));
      box.appendChild(createEl("span", "intake-folder-text", describeFolderLookupWait(entry)));
      return box;
    }

    const actions = createEl("div", "intake-folder-actions");
    const searchAgain = createEl("button", "btn ghost tiny", "Search again");
    searchAgain.type = "button";
    searchAgain.title = "Rescan the P: and M: drives for this project";
    searchAgain.addEventListener("click", () => {
      state.folderLookups.delete(proposal.id);
      renderDialog();
      scheduleFolderLookups(0, { force: true });
    });

    if (entry.status !== "done" || !entry.result) {
      box.classList.add("is-error");
      const icon = createEl("span", "intake-folder-icon");
      icon.appendChild(createIcon("alert"));
      box.appendChild(icon);
      box.appendChild(
        createEl(
          "span",
          "intake-folder-text",
          entry.message ||
            "Could not reach the P: and M: drives. Connect to the office network or VPN, then search again."
        )
      );
      actions.appendChild(searchAgain);
      box.appendChild(actions);
      return box;
    }

    const result = entry.result;
    const usesResult = sameFolderPath(draft.projectPath, result.path);
    const icon = createEl("span", "intake-folder-icon");
    const textWrap = createEl("div", "intake-folder-text");

    if (result.status === "exact") {
      box.classList.add("is-exact");
      icon.appendChild(createIcon("check"));
      textWrap.appendChild(createEl("strong", "", `Project folder found: ${result.folderName || result.projectNumber}`));
      textWrap.appendChild(createEl("span", "intake-folder-detail", result.message || ""));
    } else if (result.status === "parent") {
      box.classList.add("is-parent");
      icon.appendChild(createIcon("folder"));
      textWrap.appendChild(createEl("strong", "", "No project folder yet. Using the closest parent folder."));
      textWrap.appendChild(createEl("span", "intake-folder-detail", result.message || ""));
    } else {
      box.classList.add("is-missing");
      icon.appendChild(createIcon("alert"));
      textWrap.appendChild(createEl("strong", "", "No project or parent folder found on P: or M:."));
      textWrap.appendChild(
        createEl("span", "intake-folder-detail", "Browse to the folder, or check the project number and name.")
      );
    }

    if (result.path && !usesResult) {
      const useBtn = createEl(
        "button",
        "btn tiny",
        result.status === "exact" ? "Use found folder" : "Use parent folder"
      );
      useBtn.type = "button";
      useBtn.title = result.path;
      useBtn.addEventListener("click", () => {
        draft.projectPath = result.path;
        draft.projectPathEdited = false;
        if (result.status === "exact" && result.projectNumber && !String(draft.projectId || "").trim()) {
          draft.projectId = result.projectNumber;
        }
        renderDialog();
      });
      actions.appendChild(useBtn);
    }
    actions.appendChild(searchAgain);

    box.append(icon, textWrap, actions);

    const candidates = Array.isArray(result.candidates) ? result.candidates : [];
    if (candidates.length) {
      const list = createEl("div", "intake-folder-candidates");
      list.appendChild(
        createEl("span", "intake-folder-candidates-label", result.status === "exact" ? "Also on the drives:" : "Possible matches:")
      );
      candidates.forEach((candidate) => {
        const chip = createEl("button", "intake-folder-chip");
        chip.type = "button";
        chip.title = `Use ${candidate.path}`;
        chip.classList.toggle("is-selected", sameFolderPath(draft.projectPath, candidate.path));
        chip.appendChild(createEl("span", "intake-folder-chip-number", candidate.number || "—"));
        chip.appendChild(createEl("span", "intake-folder-chip-name", candidate.name || candidate.folderName || candidate.path));
        chip.addEventListener("click", () => {
          applyFolderCandidate(draft, candidate);
          renderDialog();
        });
        list.appendChild(chip);
      });
      box.appendChild(list);
    }
    return box;
  }

  function renderProjectFolderField(proposal, draft) {
    const field = createEl("div", "intake-field span-12 intake-folder-field");
    const inputId = `intakeProjectPath_${proposal.id}`;
    const label = createEl("label", "", "Project Folder");
    label.htmlFor = inputId;
    field.appendChild(label);

    const pathRow = createEl("div", "intake-path-input-row");
    const pathInput = createEl("input", "intake-path-input");
    pathInput.type = "text";
    pathInput.id = inputId;
    pathInput.dataset.field = "projectPath";
    pathInput.value = draft.projectPath;
    pathInput.placeholder = "Found automatically on P: or M:, or browse to it";
    pathInput.spellcheck = false;
    pathInput.addEventListener("input", () => {
      draft.projectPath = pathInput.value;
      draft.projectPathEdited = Boolean(pathInput.value.trim());
    });
    pathInput.addEventListener("change", () => {
      window.setTimeout(renderDialog, 0);
    });
    pathRow.appendChild(pathInput);

    const browseBtn = createEl("button", "btn ghost tiny", "Browse…");
    browseBtn.type = "button";
    browseBtn.dataset.field = "projectPath-browse";
    browseBtn.addEventListener("click", async () => {
      if (!api()?.select_folder) return;
      const selected = await api().select_folder(draft.projectPath || null);
      const selectedPath =
        typeof selected === "string"
          ? selected
          : selected?.status === "success" && selected.path
            ? selected.path
            : "";
      if (selectedPath) {
        draft.projectPath = selectedPath;
        draft.projectPathEdited = true;
        renderDialog();
      }
    });
    pathRow.appendChild(browseBtn);

    const openBtn = createEl("button", "btn ghost tiny", "Open");
    openBtn.type = "button";
    openBtn.dataset.field = "projectPath-open";
    openBtn.disabled = !String(draft.projectPath || "").trim();
    openBtn.title = "Open this folder in File Explorer";
    openBtn.addEventListener("click", async () => {
      const target = String(draft.projectPath || "").trim();
      if (!target || !api()?.open_path) return;
      const res = await api().open_path(target);
      if (res?.status === "error") {
        setStatusBanner(res.message || "Could not open that folder.", true);
      }
    });
    pathRow.appendChild(openBtn);
    field.appendChild(pathRow);

    const status = renderFolderLookupStatus(proposal, draft);
    if (status) field.appendChild(status);
    return field;
  }

  function renderPendingCard(proposal) {
    const draft = getOrCreateDraft(proposal);
    const projects = getProjectsDb();
    const matchInfo = buildMatchAssessment(proposal, draft);
    const card = createEl("article", `intake-card${matchInfo.level === "warn" ? " is-warning" : ""}`);
    card.dataset.proposalId = proposal.id;

    // Header
    const head = createEl("div", "intake-card-head");
    const badges = createEl("div", "intake-card-badges");
    badges.appendChild(
      createEl("span", `intake-type-badge type-${draft.type}`, TYPE_LABELS[draft.type] || draft.type)
    );
    if (proposal.confidence) {
      badges.appendChild(
        createEl(
          "span",
          `intake-chip confidence-${proposal.confidence}`,
          `${proposal.confidence} confidence`
        )
      );
    }
    if (proposal.sourceLabel) {
      badges.appendChild(createEl("span", "intake-chip", proposal.sourceLabel));
    }

    const headRight = createEl("div", "intake-card-head-right");
    const typeSelect = createEl("select");
    typeSelect.dataset.field = "type";
    typeSelect.setAttribute("aria-label", "Change proposal action type");
    Object.entries(TYPE_LABELS).forEach(([value, label]) => {
      const opt = createEl("option", "", label);
      opt.value = value;
      if (draft.type === value) opt.selected = true;
      typeSelect.appendChild(opt);
    });
    typeSelect.addEventListener("change", () => {
      const wasUpdate = draft.type === "update_deliverable";
      draft.type = typeSelect.value;
      if (draft.type === "update_deliverable") {
        draft.status = proposal.type === "update_deliverable" ? proposal.deliverable?.status || "" : "";
      } else if (wasUpdate) {
        draft.status = newDeliverableStatus(draft.status);
      }
      if (draft.type === "update_deliverable" && draft.targetProjectIndex >= 0) {
        const proj = projects[draft.targetProjectIndex];
        const found = findMatchingDeliverable(proj, draft.targetDeliverableId, draft.deliverableName);
        if (found) draft.targetDeliverableId = found.id;
      }
      renderDialog();
    });
    headRight.appendChild(typeSelect);
    head.append(badges, headRight);
    card.appendChild(head);

    if (proposal.summary) {
      card.appendChild(createEl("p", "intake-card-summary", proposal.summary));
    }

    const emailBox = renderEmailEvidenceBox(proposal);
    if (emailBox) card.appendChild(emailBox);

    // Match / duplicate notice
    const notice = createEl("div", `intake-match-notice is-${matchInfo.level}`);
    notice.appendChild(createEl("span", "", matchInfo.text));
    if (matchInfo.duplicateDeliverableId && draft.type === "new_deliverable") {
      const switchBtn = createEl("button", "btn ghost tiny", "Switch to Update Existing");
      switchBtn.type = "button";
      switchBtn.addEventListener("click", () => {
        draft.type = "update_deliverable";
        draft.targetDeliverableId = matchInfo.duplicateDeliverableId;
        draft.status = "";
        renderDialog();
      });
      notice.appendChild(switchBtn);
    } else if (draft.type !== "new_project" && draft.targetProjectIndex < 0) {
      const serverMatch = getCurrentFolderLookup(proposal, draft)?.result;
      if (serverMatch?.status === "exact") {
        notice.appendChild(
          createEl(
            "span",
            "intake-match-server",
            `Found on the server: ${serverMatch.path}`
          )
        );
      }
      const createProjBtn = createEl("button", "btn ghost tiny", "Switch to New Project");
      createProjBtn.type = "button";
      createProjBtn.addEventListener("click", () => {
        if (draft.type === "update_deliverable") {
          draft.status = newDeliverableStatus(draft.status);
        }
        draft.type = "new_project";
        renderDialog();
      });
      notice.appendChild(createProjBtn);
    }
    card.appendChild(notice);

    // Editable fields grid
    const grid = createEl("div", "intake-fields-grid");

    if (draft.type === "new_project") {
      // Editing the number or name searches the drives again once the field is left.
      const textField = (spanClass, labelText, key, placeholder, { searches = false } = {}) => {
        const field = createEl("div", `intake-field ${spanClass}`);
        const inputId = `intake_${key}_${proposal.id}`;
        const label = createEl("label", "", labelText);
        label.htmlFor = inputId;
        const input = createEl("input");
        input.type = "text";
        input.id = inputId;
        input.dataset.field = key;
        input.value = draft[key];
        input.placeholder = placeholder;
        input.addEventListener("input", () => {
          draft[key] = input.value;
        });
        if (searches) {
          input.addEventListener("change", () => {
            window.setTimeout(renderDialog, 0);
          });
        }
        field.append(label, input);
        return field;
      };

      grid.append(
        textField("span-3", "Project Number", "projectId", "e.g. 260105", { searches: true }),
        textField("span-6", "Project Name", "projectName", "Client - Project Name, City, ST", { searches: true }),
        textField("span-3", "Nickname (optional)", "projectNick", "Short label"),
        renderProjectFolderField(proposal, draft)
      );
    } else {
      const projField = createEl("div", `intake-field ${draft.type === "update_deliverable" ? "span-6" : "span-12"}`);
      projField.appendChild(createEl("label", "", "Target Project"));
      const projSelect = createEl("select");
      projSelect.dataset.field = "targetProject";
      projSelect.setAttribute("aria-label", "Target project");
      const emptyOpt = createEl("option", "", "— Select an existing project —");
      emptyOpt.value = "-1";
      if (draft.targetProjectIndex < 0) emptyOpt.selected = true;
      projSelect.appendChild(emptyOpt);
      projects.forEach((p, idx) => {
        const opt = createEl("option", "", formatProjectOptionLabel(p));
        opt.value = String(idx);
        if (idx === draft.targetProjectIndex) opt.selected = true;
        projSelect.appendChild(opt);
      });
      projSelect.addEventListener("change", () => {
        draft.targetProjectIndex = Number(projSelect.value);
        if (draft.type === "update_deliverable" && draft.targetProjectIndex >= 0) {
          const nextProj = projects[draft.targetProjectIndex];
          const found = findMatchingDeliverable(nextProj, "", draft.deliverableName);
          draft.targetDeliverableId = found?.id || getProjectDeliverablesList(nextProj)[0]?.id || "";
        }
        renderDialog();
      });
      projField.appendChild(projSelect);
      grid.appendChild(projField);

      if (draft.type === "update_deliverable") {
        const dlvSelectField = createEl("div", "intake-field span-6");
        dlvSelectField.appendChild(createEl("label", "", "Target Deliverable"));
        const dlvSelect = createEl("select");
        dlvSelect.dataset.field = "targetDeliverable";
        dlvSelect.setAttribute("aria-label", "Target deliverable");
        const targetProj = draft.targetProjectIndex >= 0 ? projects[draft.targetProjectIndex] : null;
        const projDlvs = targetProj ? getProjectDeliverablesList(targetProj) : [];
        const blankDlvOpt = createEl("option", "", "— Select deliverable —");
        blankDlvOpt.value = "";
        dlvSelect.appendChild(blankDlvOpt);
        projDlvs.forEach((d) => {
          const dueTag = d.due ? ` (Due ${d.due})` : "";
          const opt = createEl("option", "", `${d.name || "(Untitled)"}${dueTag}`);
          opt.value = d.id;
          if (d.id === draft.targetDeliverableId) opt.selected = true;
          dlvSelect.appendChild(opt);
        });
        dlvSelect.addEventListener("change", () => {
          draft.targetDeliverableId = dlvSelect.value;
          renderDialog();
        });
        dlvSelectField.appendChild(dlvSelect);
        grid.appendChild(dlvSelectField);
      }
    }

    // Deliverable Name / Due / Status
    if (draft.type !== "update_deliverable") {
      const dlvNameField = createEl("div", "intake-field span-5");
      dlvNameField.appendChild(
        createEl(
          "label",
          "",
          draft.type === "new_project" ? "Initial Deliverable (optional)" : "Deliverable Name"
        )
      );
      const dlvNameInput = createEl("input");
      dlvNameInput.type = "text";
      dlvNameInput.id = `intake_deliverableName_${proposal.id}`;
      dlvNameField.querySelector("label").htmlFor = dlvNameInput.id;
      dlvNameInput.dataset.field = "deliverableName";
      dlvNameInput.value = draft.deliverableName;
      dlvNameInput.placeholder = "e.g. 100% CD, Plan Check Comments, Record Documents";
      dlvNameInput.addEventListener("input", () => {
        draft.deliverableName = dlvNameInput.value;
      });
      dlvNameInput.addEventListener("change", () => {
        // Deferred so focus has landed on the next field before the card is rebuilt.
        window.setTimeout(renderDialog, 0);
      });
      dlvNameField.appendChild(dlvNameInput);
      grid.appendChild(dlvNameField);
    }

    const updateTarget =
      draft.type === "update_deliverable" && draft.targetProjectIndex >= 0
        ? getProjectDeliverablesList(projects[draft.targetProjectIndex]).find(
            (d) => d.id === draft.targetDeliverableId
          )
        : null;
    grid.appendChild(
      renderDueDateField(proposal, draft, {
        spanClass: draft.type === "update_deliverable" ? "span-6" : "span-4",
        currentDue: String(updateTarget?.due || "").trim(),
      })
    );

    const statusField = createEl("div", `intake-field ${draft.type === "update_deliverable" ? "span-6" : "span-3"}`);
    statusField.appendChild(
      createEl("label", "", draft.type === "update_deliverable" ? "New Status (optional)" : "Status")
    );
    const statusSelect = createEl("select");
    statusSelect.id = `intake_status_${proposal.id}`;
    statusField.querySelector("label").htmlFor = statusSelect.id;
    statusSelect.dataset.field = "status";
    if (draft.type === "update_deliverable") {
      const keepOpt = createEl("option", "", "Keep current status");
      keepOpt.value = "";
      if (!draft.status) keepOpt.selected = true;
      statusSelect.appendChild(keepOpt);
    }
    getStatusOptions().forEach((st) => {
      const opt = createEl("option", "", st);
      opt.value = st;
      if (draft.status === st) opt.selected = true;
      statusSelect.appendChild(opt);
    });
    statusSelect.addEventListener("change", () => {
      draft.status = statusSelect.value;
    });
    statusField.appendChild(statusSelect);
    grid.appendChild(statusField);

    // Notes & Tasks
    const notesField = createEl("div", "intake-field span-7");
    notesField.appendChild(
      createEl("label", "", draft.type === "update_deliverable" ? "Note to Append" : "Notes")
    );
    const notesArea = createEl("textarea");
    notesArea.id = `intake_notes_${proposal.id}`;
    notesField.querySelector("label").htmlFor = notesArea.id;
    notesArea.dataset.field = "notes";
    notesArea.value = draft.notes;
    notesArea.placeholder = "Context, instructions, or key details from the email...";
    notesArea.addEventListener("input", () => {
      draft.notes = notesArea.value;
    });
    notesField.appendChild(notesArea);

    const tasksField = createEl("div", "intake-field span-5");
    tasksField.appendChild(createEl("label", "", "Follow-up Tasks (one per line)"));
    const tasksArea = createEl("textarea");
    tasksArea.id = `intake_tasks_${proposal.id}`;
    tasksField.querySelector("label").htmlFor = tasksArea.id;
    tasksArea.dataset.field = "tasks";
    tasksArea.value = draft.tasksText;
    tasksArea.placeholder = "Optional checklist items...";
    tasksArea.addEventListener("input", () => {
      draft.tasksText = tasksArea.value;
    });
    tasksField.appendChild(tasksArea);

    grid.append(notesField, tasksField);
    card.appendChild(grid);

    // Extra deliverables preview on new_project
    if (draft.type === "new_project" && (draft.extraDeliverables || []).length > 1) {
      const extraNames = draft.extraDeliverables
        .slice(1)
        .map((d) => d.name)
        .filter(Boolean);
      if (extraNames.length) {
        card.appendChild(
          createEl(
            "div",
            "intake-extra-deliverables",
            `Additional initial deliverables included: ${extraNames.join(", ")}`
          )
        );
      }
    }

    // Footer actions
    const footer = createEl("div", "intake-card-footer");
    const footerLeft = createEl("div", "intake-card-footer-left");
    if (proposal.email?.url || proposal.email?.subject) {
      const attachLabel = createEl("label", "intake-checkbox-label");
      const attachCb = createEl("input");
      attachCb.type = "checkbox";
      attachCb.dataset.field = "attachEmail";
      attachCb.checked = Boolean(draft.attachEmail);
      attachCb.addEventListener("change", () => {
        draft.attachEmail = attachCb.checked;
      });
      attachLabel.append(attachCb, createEl("span", "", "Attach Outlook email link & reference"));
      footerLeft.appendChild(attachLabel);
    }

    const footerActions = createEl("div", "intake-card-footer-actions");
    const dismissBtn = createEl("button", "btn ghost tiny", "Dismiss");
    dismissBtn.type = "button";
    dismissBtn.disabled = state.busy;
    dismissBtn.addEventListener("click", () => {
      void handleDismissOne(proposal.id);
    });

    const confirmLabel =
      draft.type === "new_project"
        ? "Confirm & Create Project"
        : draft.type === "update_deliverable"
          ? "Confirm & Update"
          : "Confirm & Add Deliverable";
    const confirmBtn = createEl("button", "btn btn-primary tiny", confirmLabel);
    confirmBtn.type = "button";
    confirmBtn.disabled = state.busy;
    confirmBtn.addEventListener("click", () => {
      void handleConfirmOne(proposal.id);
    });

    footerActions.append(dismissBtn, confirmBtn);
    footer.append(footerLeft, footerActions);
    card.appendChild(footer);

    return card;
  }

  function renderReviewedCard(proposal) {
    const card = createEl("article", "intake-card is-reviewed");
    const head = createEl("div", "intake-card-head");
    const badges = createEl("div", "intake-card-badges");
    badges.appendChild(
      createEl("span", `intake-type-badge type-${proposal.type}`, TYPE_LABELS[proposal.type] || proposal.type)
    );
    badges.appendChild(
      createEl(
        "span",
        `intake-chip ${proposal.status === "approved" ? "confidence-high" : ""}`,
        proposal.status === "approved" ? "Confirmed" : "Dismissed"
      )
    );
    if (proposal.reviewedAt) {
      badges.appendChild(createEl("span", "intake-chip", proposal.reviewedAt.replace("T", " ").replace("Z", " UTC")));
    }

    const headRight = createEl("div", "intake-card-head-right");
    if (proposal.status === "dismissed") {
      const restoreBtn = createEl("button", "btn ghost tiny", "Restore to Pending");
      restoreBtn.type = "button";
      restoreBtn.disabled = state.busy;
      restoreBtn.addEventListener("click", () => {
        void handleRestoreOne(proposal.id);
      });
      headRight.appendChild(restoreBtn);
    }
    head.append(badges, headRight);
    card.appendChild(head);

    const headline =
      proposal.appliedTarget?.label ||
      [
        proposal.project?.id || proposal.project?.name,
        proposal.deliverable?.name || proposal.targetDeliverableName,
      ]
        .filter(Boolean)
        .join(" — ") ||
      proposal.summary ||
      "Proposal";
    card.appendChild(createEl("p", "intake-card-summary", headline));

    const emailBox = renderEmailEvidenceBox(proposal);
    if (emailBox) card.appendChild(emailBox);

    return card;
  }

  function renderDialog() {
    updateHeaderBadge();
    state.proposalsSignature = buildProposalsSignature(state.proposals);
    const dialog = byId("intakeProposalsDlg");
    if (!dialog) return;

    const queueLabel = byId("intakeQueueDirLabel");
    if (queueLabel && state.queueDir) {
      queueLabel.textContent = state.queueDir;
    }

    const counts = { pending: 0, approved: 0, dismissed: 0 };
    state.proposals.forEach((p) => {
      if (p.status in counts) counts[p.status] += 1;
    });

    dialog.querySelectorAll(".intake-filter-tab").forEach((tabBtn) => {
      const tab = tabBtn.dataset.intakeTab;
      const isActive = tab === state.activeTab;
      tabBtn.classList.toggle("is-active", isActive);
      tabBtn.setAttribute("aria-selected", String(isActive));
      const label = tab === "pending" ? "Pending" : tab === "approved" ? "Approved" : "Dismissed";
      tabBtn.textContent = `${label} (${counts[tab] || 0})`;
    });

    const approveAllBtn = byId("intakeApproveAllBtn");
    const dismissAllBtn = byId("intakeDismissAllBtn");
    const clearReviewedBtn = byId("intakeClearReviewedBtn");
    if (approveAllBtn) {
      approveAllBtn.hidden = state.activeTab !== "pending" || counts.pending === 0;
      approveAllBtn.disabled = state.busy;
    }
    if (dismissAllBtn) {
      dismissAllBtn.hidden = state.activeTab !== "pending" || counts.pending === 0;
      dismissAllBtn.disabled = state.busy;
    }
    if (clearReviewedBtn) {
      const activeCount = counts[state.activeTab] || 0;
      clearReviewedBtn.hidden = state.activeTab === "pending" || activeCount === 0;
      clearReviewedBtn.disabled = state.busy;
    }

    const listEl = byId("intakeProposalsList");
    const emptyEl = byId("intakeEmptyState");
    const emptyTitle = byId("intakeEmptyTitle");
    const emptyBody = byId("intakeEmptyBody");
    if (!listEl || !emptyEl) return;

    const visible = state.proposals.filter((p) => p.status === state.activeTab);
    const checking = state.awaitingFirstLoad && !state.hasLoaded;
    emptyEl.classList.toggle("is-loading", checking);
    emptyEl.setAttribute("aria-busy", String(checking));
    if (!visible.length && checking) {
      listEl.replaceChildren();
      emptyEl.hidden = false;
      if (emptyTitle) emptyTitle.textContent = "Checking for proposals…";
      if (emptyBody) emptyBody.textContent = "Reading your intake queue for new AI proposals.";
      return;
    }
    if (!visible.length) {
      listEl.replaceChildren();
      emptyEl.hidden = false;
      if (emptyTitle) {
        emptyTitle.textContent =
          state.activeTab === "pending"
            ? "No pending proposals"
            : state.activeTab === "approved"
              ? "No confirmed proposals yet"
              : "No dismissed proposals";
      }
      if (emptyBody) {
        emptyBody.textContent =
          state.activeTab === "pending"
            ? "Nothing is waiting for confirmation. Drop JSON files into your local intake_queue folder from an Outlook-connected AI agent, or paste JSON output directly."
            : state.activeTab === "approved"
              ? "Confirmed additions will appear here with a record of what was saved to your database."
              : "Dismissed proposals appear here and can be restored to Pending if dismissed by mistake.";
      }
      return;
    }

    emptyEl.hidden = true;
    const focusSnapshot = captureListFocus(listEl);
    const scrollHost = listEl.closest(".intake-dialog-body");
    const scrollTop = scrollHost ? scrollHost.scrollTop : 0;
    if (activeCalendarAnchor && listEl.contains(activeCalendarAnchor)) {
      closeDueDateCalendar(false);
    }
    const fragment = document.createDocumentFragment();
    visible.forEach((proposal) => {
      fragment.appendChild(
        proposal.status === "pending" ? renderPendingCard(proposal) : renderReviewedCard(proposal)
      );
    });
    listEl.replaceChildren(fragment);
    if (scrollHost) scrollHost.scrollTop = scrollTop;
    restoreListFocus(listEl, focusSnapshot);

    if (state.activeTab === "pending") {
      scheduleFolderLookups(0);
    }
  }

  // Cards are rebuilt on every change; keep the caret where the user was typing.
  function captureListFocus(listEl) {
    const active = document.activeElement;
    if (!active || !listEl.contains(active)) return null;
    const card = active.closest("[data-proposal-id]");
    const field = active.dataset?.field;
    if (!card || !field) return null;
    let start = null;
    let end = null;
    try {
      start = typeof active.selectionStart === "number" ? active.selectionStart : null;
      end = typeof active.selectionEnd === "number" ? active.selectionEnd : null;
    } catch {
      start = null;
      end = null;
    }
    return { proposalId: card.dataset.proposalId, field, start, end, scrollTop: active.scrollTop || 0 };
  }

  function restoreListFocus(listEl, snapshot) {
    if (!snapshot) return;
    const card = Array.from(listEl.querySelectorAll("[data-proposal-id]")).find(
      (node) => node.dataset.proposalId === snapshot.proposalId
    );
    const target = card?.querySelector(`[data-field="${snapshot.field}"]`);
    if (!target || typeof target.focus !== "function") return;
    target.focus({ preventScroll: true });
    if (snapshot.start !== null && typeof target.setSelectionRange === "function") {
      try {
        target.setSelectionRange(snapshot.start, snapshot.end ?? snapshot.start);
      } catch {
        // Not every focusable field supports a caret.
      }
    }
    if (snapshot.scrollTop) target.scrollTop = snapshot.scrollTop;
  }

  async function refreshProposals({ silent = false } = {}) {
    if (!api()?.get_intake_proposals) return null;
    if (state.loading) return null;
    state.loading = true;
    try {
      const res = await api().get_intake_proposals();
      if (res?.status !== "success") {
        if (!silent) {
          setStatusBanner(res?.message || "Could not load intake proposals.", true);
        }
        return res;
      }
      state.hasLoaded = true;
      const prevPending = state.pendingCount;
      const prevSignature = state.proposalsSignature;
      state.proposals = Array.isArray(res.proposals) ? res.proposals : [];
      state.proposalsSignature = buildProposalsSignature(state.proposals);
      state.pendingCount = Number(res.pendingCount || 0);
      if (res.queueDir) state.queueDir = res.queueDir;
      if (res.storePath) state.storePath = res.storePath;
      syncDraftsWithProposals(state.proposals);
      updateHeaderBadge();

      if (Array.isArray(res.ingestNotices) && res.ingestNotices.length) {
        const joined = res.ingestNotices.join(" ");
        setStatusBanner(joined, joined.includes("Could not read"));
        if (res.newlyIngestedCount > 0 && silent) {
          notify(`📥 ${res.newlyIngestedCount} new AI proposal${res.newlyIngestedCount === 1 ? "" : "s"} ready for review.`);
        }
      } else if (!silent && prevPending === state.pendingCount) {
        setStatusBanner("");
      }

      // Background checks only rebuild the cards when something actually changed.
      if (byId("intakeProposalsDlg")?.open && (!silent || prevSignature !== state.proposalsSignature)) {
        renderDialog();
      } else if (state.pendingCount > 0) {
        // Find the project folders now, so they are ready when the inbox is opened.
        scheduleFolderLookups(0);
      }
      return res;
    } catch (err) {
      if (!silent) {
        setStatusBanner(`Failed to check intake proposals: ${err?.message || err}`, true);
      }
      return null;
    } finally {
      state.loading = false;
    }
  }

  function rematchUnmatchedDrafts() {
    state.proposals.forEach((proposal) => {
      if (proposal.status !== "pending") return;
      const draft = state.drafts.get(proposal.id);
      if (!draft || draft.type === "new_project" || draft.targetProjectIndex >= 0) return;
      const idx = matchProjectIndex(proposal.project);
      if (idx >= 0) {
        draft.targetProjectIndex = idx;
      }
    });
  }

  async function handleConfirmOne(proposalId) {
    const proposal = state.proposals.find((p) => p.id === proposalId && p.status === "pending");
    if (!proposal || state.busy) return;
    if (typeof projectDataLoadError !== "undefined" && projectDataLoadError) {
      setStatusBanner("Saving is paused because project data could not be loaded. Restart the app first.", true);
      return;
    }
    const draft = getOrCreateDraft(proposal);
    const validation = validateDraft(proposal, draft);
    if (!validation.ok) {
      setStatusBanner(validation.error, true);
      return;
    }

    state.busy = true;
    setStatusBanner("");
    renderDialog();
    const projects = getProjectsDb();
    const dbBackup = JSON.parse(JSON.stringify(projects));
    try {
      const appliedTarget = applyDraftToDatabase(proposal, draft);
      await persistDatabase();
      if (api()?.update_intake_proposal_status) {
        const res = await api().update_intake_proposal_status(proposalId, "approved", appliedTarget);
        if (res?.status === "success") {
          state.proposals = res.proposals || state.proposals;
          state.pendingCount = Number(res.pendingCount ?? 0);
        } else {
          proposal.status = "approved";
          proposal.appliedTarget = appliedTarget;
        }
      } else {
        proposal.status = "approved";
        proposal.appliedTarget = appliedTarget;
        state.pendingCount = state.proposals.filter((p) => p.status === "pending").length;
      }
      state.drafts.delete(proposalId);
      if (appliedTarget.action === "new_project") {
        rematchUnmatchedDrafts();
      }
      notify(`✓ ${appliedTarget.label}`);
      setStatusBanner(`Confirmed: ${appliedTarget.label}`, false);
    } catch (err) {
      // Roll back in-memory mutations so retrying Confirm cannot create duplicates.
      projects.splice(0, projects.length, ...dbBackup);
      if (typeof render === "function") {
        try { render(); } catch {}
      }
      setStatusBanner(err?.message || "Could not confirm proposal.", true);
    } finally {
      state.busy = false;
      renderDialog();
    }
  }

  async function handleConfirmAllReady() {
    if (state.busy) return;
    if (typeof projectDataLoadError !== "undefined" && projectDataLoadError) {
      setStatusBanner("Saving is paused because project data could not be loaded. Restart the app first.", true);
      return;
    }
    const pending = state.proposals.filter((p) => p.status === "pending");
    if (!pending.length) return;

    const orderedPending = [
      ...pending.filter((p) => getOrCreateDraft(p).type === "new_project"),
      ...pending.filter((p) => getOrCreateDraft(p).type !== "new_project"),
    ];

    const readyItems = [];
    const warnItems = [];
    const skippedReasons = [];
    for (const proposal of orderedPending) {
      const draft = getOrCreateDraft(proposal);
      const validation = validateDraft(proposal, draft);
      if (validation.ok) {
        const matchInfo = buildMatchAssessment(proposal, draft);
        if (matchInfo?.level === "warn") {
          warnItems.push({ proposal, draft, reason: matchInfo.message || "Possible duplicate" });
        } else {
          readyItems.push({ proposal, draft });
        }
      } else {
        skippedReasons.push(validation.error);
      }
    }

    if (!readyItems.length && warnItems.length) {
      setStatusBanner(
        `${warnItems.length} proposal${warnItems.length === 1 ? " has" : "s have"} a warning (e.g. possible duplicate). Review and confirm individually.`,
        true
      );
      return;
    }

    if (!readyItems.length) {
      setStatusBanner(
        `No pending proposals are ready yet (${skippedReasons[0] || "fix highlighted fields first"}).`,
        true
      );
      return;
    }

    if (typeof window.confirmAction === "function") {
      const skipBits = [];
      if (warnItems.length) skipBits.push(`${warnItems.length} with warnings skipped`);
      if (skippedReasons.length) skipBits.push(`${skippedReasons.length} incomplete skipped`);
      const detailLines = readyItems.slice(0, 8).map(({ draft }) => {
        if (draft.type === "new_project") return `• New project: ${draft.projectId || ""} ${draft.projectName || ""}`.trim();
        if (draft.type === "update_deliverable") return `• Update: ${draft.targetDeliverableName || draft.deliverableName || "deliverable"}`;
        return `• Add deliverable: ${draft.deliverableName || "deliverable"}`;
      });
      if (readyItems.length > 8) detailLines.push(`…and ${readyItems.length - 8} more`);
      const note = `${detailLines.join("\n")}${skipBits.length ? `\n\n(${skipBits.join(" · ")})` : ""}`;
      const ok = await window.confirmAction(note, {
        title: `Confirm ${readyItems.length} ready proposal${readyItems.length === 1 ? "" : "s"}?`,
        confirmLabel: `Confirm ${readyItems.length}`,
      });
      if (!ok || state.busy) return;
    }

    state.busy = true;
    renderDialog();
    const projects = getProjectsDb();
    const dbBackup = JSON.parse(JSON.stringify(projects));
    try {
      const bulkUpdates = [];
      for (const { proposal, draft } of readyItems) {
        const appliedTarget = applyDraftToDatabase(proposal, draft);
        bulkUpdates.push({ id: proposal.id, status: "approved", appliedTarget });
      }
      await persistDatabase();

      if (api()?.update_intake_proposals_bulk) {
        const res = await api().update_intake_proposals_bulk(bulkUpdates);
        if (res?.status === "success") {
          state.proposals = res.proposals || state.proposals;
          state.pendingCount = Number(res.pendingCount ?? 0);
        }
      } else {
        const map = new Map(bulkUpdates.map((u) => [u.id, u]));
        state.proposals.forEach((p) => {
          const u = map.get(p.id);
          if (u) {
            p.status = "approved";
            p.appliedTarget = u.appliedTarget;
          }
        });
        state.pendingCount = state.proposals.filter((p) => p.status === "pending").length;
      }

      bulkUpdates.forEach((u) => state.drafts.delete(u.id));
      const leftover = skippedReasons.length + warnItems.length;
      const skippedMsg = leftover
        ? ` (${leftover} still need review)`
        : "";
      const summary = `Confirmed ${bulkUpdates.length} proposal${bulkUpdates.length === 1 ? "" : "s"}${skippedMsg}.`;
      notify(`✓ ${summary}`);
      setStatusBanner(summary, false);
    } catch (err) {
      projects.splice(0, projects.length, ...dbBackup);
      if (typeof render === "function") {
        try { render(); } catch {}
      }
      setStatusBanner(err?.message || "Bulk confirmation failed.", true);
    } finally {
      state.busy = false;
      renderDialog();
    }
  }

  async function handleDismissOne(proposalId) {
    if (state.busy) return;
    state.busy = true;
    try {
      if (api()?.update_intake_proposal_status) {
        const res = await api().update_intake_proposal_status(proposalId, "dismissed", null);
        if (res?.status !== "success") {
          throw new Error(res?.message || "Could not dismiss proposal.");
        }
        state.proposals = res.proposals || state.proposals;
        state.pendingCount = Number(res.pendingCount ?? 0);
      } else {
        const target = state.proposals.find((p) => p.id === proposalId);
        if (target) target.status = "dismissed";
        state.pendingCount = state.proposals.filter((p) => p.status === "pending").length;
      }
      state.drafts.delete(proposalId);
      setStatusBanner("Proposal dismissed. You can restore it from the Dismissed tab.", false);
    } catch (err) {
      setStatusBanner(err?.message || "Could not dismiss proposal.", true);
    } finally {
      state.busy = false;
      renderDialog();
    }
  }

  async function handleDismissAllPending() {
    if (state.busy) return;
    const pending = state.proposals.filter((p) => p.status === "pending");
    if (!pending.length) return;
    const plural = pending.length === 1 ? "" : "s";
    const dismissAll =
      typeof window.confirmAction === "function"
        ? await window.confirmAction("Nothing is added to your projects.", {
            title: `Dismiss all ${pending.length} pending proposal${plural}?`,
            confirmLabel: "Dismiss all",
          })
        : true;
    if (!dismissAll || state.busy) return;
    state.busy = true;
    try {
      const updates = pending.map((p) => ({ id: p.id, status: "dismissed" }));
      if (api()?.update_intake_proposals_bulk) {
        const res = await api().update_intake_proposals_bulk(updates);
        if (res?.status !== "success") {
          throw new Error(res?.message || "Could not dismiss pending proposals.");
        }
        state.proposals = res.proposals || state.proposals;
        state.pendingCount = Number(res.pendingCount ?? 0);
      } else {
        const ids = new Set(updates.map((u) => u.id));
        state.proposals.forEach((p) => { if (ids.has(p.id)) p.status = "dismissed"; });
        state.pendingCount = state.proposals.filter((p) => p.status === "pending").length;
      }
      updates.forEach((u) => state.drafts.delete(u.id));
      setStatusBanner(`Dismissed ${updates.length} proposal${updates.length === 1 ? "" : "s"}.`, false);
    } catch (err) {
      setStatusBanner(err?.message || "Could not dismiss pending proposals.", true);
    } finally {
      state.busy = false;
      renderDialog();
    }
  }

  async function handleRestoreOne(proposalId) {
    if (state.busy) return;
    state.busy = true;
    try {
      if (api()?.update_intake_proposal_status) {
        const res = await api().update_intake_proposal_status(proposalId, "pending", null);
        if (res?.status !== "success") {
          throw new Error(res?.message || "Could not restore proposal.");
        }
        state.proposals = res.proposals || state.proposals;
        state.pendingCount = Number(res.pendingCount ?? 0);
      } else {
        const target = state.proposals.find((p) => p.id === proposalId);
        if (target) target.status = "pending";
        state.pendingCount = state.proposals.filter((p) => p.status === "pending").length;
      }
      state.activeTab = "pending";
      setStatusBanner("Proposal restored to Pending.", false);
    } catch (err) {
      setStatusBanner(err?.message || "Could not restore proposal.", true);
    } finally {
      state.busy = false;
      renderDialog();
    }
  }

  async function handleClearReviewed() {
    if (state.busy || !api()?.clear_reviewed_intake_proposals) return;
    const tab = state.activeTab;
    const count = state.proposals.filter((p) => p.status === tab).length;
    if (!count) return;
    if (typeof window.confirmAction === "function") {
      const label = tab === "approved" ? "approved" : "dismissed";
      const ok = await window.confirmAction("This removes them from the intake review history. Projects already updated are not affected.", {
        title: `Clear ${count} ${label} proposal${count === 1 ? "" : "s"}?`,
        confirmLabel: "Clear history",
        danger: true,
      });
      if (!ok || state.busy) return;
    }
    state.busy = true;
    try {
      const res = await api().clear_reviewed_intake_proposals(tab);
      if (res?.status !== "success") {
        throw new Error(res?.message || "Could not clear reviewed proposals.");
      }
      state.proposals = res.proposals || state.proposals;
      state.pendingCount = Number(res.pendingCount ?? 0);
      setStatusBanner(
        `Cleared ${res.removedCount || 0} reviewed item${res.removedCount === 1 ? "" : "s"}.`,
        false
      );
    } catch (err) {
      setStatusBanner(err?.message || "Could not clear reviewed proposals.", true);
    } finally {
      state.busy = false;
      renderDialog();
    }
  }

  async function handleImportPaste() {
    const textarea = byId("intakeJsonInput");
    const rawText = String(textarea?.value || "").trim();
    if (!rawText) {
      setStatusBanner("Paste JSON output from your AI model first.", true);
      textarea?.focus();
      return;
    }
    if (!api()?.import_intake_proposals) {
      setStatusBanner("Backend API is unavailable.", true);
      return;
    }
    state.busy = true;
    try {
      const res = await api().import_intake_proposals(rawText, "Pasted JSON");
      if (res?.status !== "success") {
        setStatusBanner(res?.message || "Could not parse pasted JSON.", true);
        return;
      }
      state.proposals = res.proposals || state.proposals;
      state.pendingCount = Number(res.pendingCount ?? 0);
      if (textarea) textarea.value = "";
      state.activeTab = "pending";
      setImportDrawerOpen(false);
      const dupMsg = res.skippedDuplicates
        ? ` (${res.skippedDuplicates} duplicate${res.skippedDuplicates === 1 ? "" : "s"} skipped)`
        : "";
      setStatusBanner(
        `Added ${res.addedCount} proposal${res.addedCount === 1 ? "" : "s"} to the review queue${dupMsg}.`,
        false
      );
    } finally {
      state.busy = false;
      renderDialog();
    }
  }

  async function handleImportFile() {
    if (!api()?.import_intake_proposals_file) return;
    state.busy = true;
    try {
      const res = await api().import_intake_proposals_file();
      if (!res || res.status === "cancelled") return;
      if (res.status !== "success") {
        setStatusBanner(res.message || "Could not import JSON file.", true);
        return;
      }
      state.proposals = res.proposals || state.proposals;
      state.pendingCount = Number(res.pendingCount ?? 0);
      state.activeTab = "pending";
      setImportDrawerOpen(false);
      setStatusBanner(
        `Imported ${res.addedCount} proposal${res.addedCount === 1 ? "" : "s"} from ${res.fileName || "file"}.`,
        false
      );
    } finally {
      state.busy = false;
      renderDialog();
    }
  }

  async function openDialog() {
    const dialog = byId("intakeProposalsDlg");
    if (!dialog) return;
    setStatusBanner("");
    if (!dialog.open) dialog.showModal();
    state.awaitingFirstLoad = !state.hasLoaded;
    renderDialog();
    try {
      await refreshProposals({ silent: false });
    } finally {
      state.awaitingFirstLoad = false;
    }
    renderDialog();
  }

  function startPolling() {
    if (state.pollTimer) return;
    state.pollTimer = window.setInterval(() => {
      if (document.visibilityState === "visible" && api()?.get_intake_proposals) {
        void refreshProposals({ silent: true });
      }
    }, POLL_INTERVAL_MS);
  }

  function bindEvents() {
    if (state.initialized) return;
    state.initialized = true;

    byId("intakeProposalsBtn")?.addEventListener("click", () => {
      void openDialog();
    });

    byId("intakeRefreshBtn")?.addEventListener("click", () => {
      void refreshProposals({ silent: false });
    });

    byId("intakeToggleImportBtn")?.addEventListener("click", () => {
      setImportDrawerOpen(!state.importDrawerOpen);
    });

    byId("intakeEmptyPasteBtn")?.addEventListener("click", () => {
      setImportDrawerOpen(true);
    });

    const copyPromptAction = () => {
      const includeProjects = Boolean(byId("intakePromptIncludeProjects")?.checked ?? true);
      const prompt = buildAiPrompt(includeProjects);
      void copyToClipboard(prompt, "AI prompt & JSON schema copied to clipboard.");
    };
    byId("intakeCopyPromptBtn")?.addEventListener("click", copyPromptAction);
    byId("intakeEmptyCopyPromptBtn")?.addEventListener("click", copyPromptAction);

    const openFolderAction = async () => {
      if (!api()?.open_intake_queue_folder) return;
      const res = await api().open_intake_queue_folder();
      if (res?.queueDir) {
        state.queueDir = res.queueDir;
        renderDialog();
      }
    };
    byId("intakeOpenQueueBtn")?.addEventListener("click", openFolderAction);
    byId("intakeEmptyOpenFolderBtn")?.addEventListener("click", openFolderAction);

    byId("intakeCopyQueuePathBtn")?.addEventListener("click", () => {
      const path = state.queueDir || byId("intakeQueueDirLabel")?.textContent || "";
      if (path) void copyToClipboard(path, "Queue folder path copied.");
    });

    byId("intakeImportPasteBtn")?.addEventListener("click", () => {
      void handleImportPaste();
    });

    byId("intakeImportFileBtn")?.addEventListener("click", () => {
      void handleImportFile();
    });

    byId("intakeApproveAllBtn")?.addEventListener("click", () => {
      void handleConfirmAllReady();
    });

    byId("intakeDismissAllBtn")?.addEventListener("click", () => {
      void handleDismissAllPending();
    });

    byId("intakeClearReviewedBtn")?.addEventListener("click", () => {
      void handleClearReviewed();
    });

    // The calendar popup is placed once; close it rather than leave it behind when the list moves.
    const dialogEl = byId("intakeProposalsDlg");
    dialogEl?.querySelector(".intake-dialog-body")?.addEventListener(
      "scroll",
      (event) => {
        if (!activeCalendarAnchor || calendarScrollOrigin === null) return;
        // A scroll event can arrive just after opening (bringing the field into view); ignore small moves.
        if (Math.abs(event.currentTarget.scrollTop - calendarScrollOrigin) > 24) {
          closeDueDateCalendar(false);
        }
      },
      { passive: true }
    );
    dialogEl?.addEventListener("close", () => {
      if (activeCalendarAnchor) closeDueDateCalendar(false);
    });

    byId("intakeProposalsDlg")?.querySelectorAll(".intake-filter-tab").forEach((tabBtn) => {
      tabBtn.addEventListener("click", () => {
        state.activeTab = tabBtn.dataset.intakeTab || "pending";
        renderDialog();
      });
    });

    window.addEventListener("focus", () => {
      if (api()?.get_intake_proposals) {
        void refreshProposals({ silent: true });
      }
    });

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && api()?.get_intake_proposals) {
        void refreshProposals({ silent: true });
      }
    });

    window.addEventListener("pywebviewready", () => {
      void refreshProposals({ silent: true });
      startPolling();
    });

    if (api()?.get_intake_proposals) {
      void refreshProposals({ silent: true });
      startPolling();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindEvents, { once: true });
  } else {
    bindEvents();
  }

  window.aciesIntakeProposals = {
    open: openDialog,
    refresh: refreshProposals,
    buildAiPrompt,
    applyDraftToDatabase,
    validateDraft,
    getState: () => state,
    getOrCreateDraft,
    folderLookup: {
      buildFolderQuery,
      needsFolderLookup,
      applyFolderLookupToDraft,
      applyFolderCandidate,
      ensureFolderLookups,
    },
    dates: { parseDraftDate, formatDateValue, describeRelativeDay },
  };
})();
