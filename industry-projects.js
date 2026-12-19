// Industry presentation layer for the Projects tab.
//
// Implements the "Deliverables UI" design: the register row (list view), the
// deliverable plate (board view), one global command line docked to the bottom
// of the application.
//
// Everything here reads the same project + deliverable records script.js owns
// and calls back into its existing handlers (status changes, calendar picker,
// tool launches, notes, folders) so behaviour stays identical — only the
// presentation changes. Loaded after script.js.

const INDUSTRY_STATUS_OPTIONS = Object.freeze([
  "In progress",
  "Waiting",
  "On hold",
  "Pending Review",
  "Complete",
  "Completed (by others)",
  "Delivered",
]);




// ---------------------------------------------------------------------------
// Date + state helpers
// ---------------------------------------------------------------------------

function industryToday() {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return today;
}

function industryDayDiff(date) {
  if (!(date instanceof Date) || isNaN(date)) return null;
  const target = new Date(date);
  target.setHours(0, 0, 0, 0);
  return Math.round((target - industryToday()) / 86400000);
}

function industryPlural(count, singular, plural = `${singular}s`) {
  return `${count} ${count === 1 ? singular : plural}`;
}

function industryRelativeDays(days) {
  if (days === null || days === undefined) return "";
  if (days === 0) return "today";
  if (days === 1) return "tomorrow";
  // Countdowns drop the "in": the stamp reads "2 days", not "in 2 days".
  if (days > 0) return industryPlural(days, "day");
  return `${industryPlural(-days, "day")} late`;
}

function getDeliverablePrimaryStatus(deliverable) {
  return STATUS_PRIORITY.find((status) => hasStatus(deliverable, status)) || "In progress";
}

function getProjectClientLabel(project) {
  const parts = [];
  const account = extractAccountFromPath(project?.path);
  if (account) parts.push(account);
  const nick = String(project?.nick || "").trim();
  if (nick && nick !== account) parts.push(nick);
  return parts.join(" · ");
}

function getProjectShortName(project) {
  const nick = String(project?.nick || "").trim();
  if (nick) return nick;
  const name = String(project?.name || "").trim();
  if (!name) return String(project?.id || "").trim();
  const first = name.split(",")[0].trim();
  return first.length > 28 ? `${first.slice(0, 27)}…` : first;
}

// One read of a deliverable that every Industry surface shares:
//   kind     — late | open | done
//   rail     — hatch | dashed | accent | muted   (the left rail / bar treatment)
//   stamp    — the status object drawn in the Status column
//   dueField — the stored field providing the due date (including legacy records)
function getDeliverableRegisterState(deliverable) {
  const finished = isFinished(deliverable);
  const status = getDeliverablePrimaryStatus(deliverable);
  const dueField = getActiveDueField(deliverable);
  const effectiveDate = parseDueStr(getEffectiveDueStr(deliverable));
  const effectiveDays = effectiveDate ? industryDayDiff(effectiveDate) : null;

  if (finished) {
    return {
      kind: "done",
      rail: "muted",
      status,
      stamp: { text: status || "Complete", style: "neutral" },
      sub: "",
      daysLate: 0,
      daysAhead: effectiveDays,
      dueField,
    };
  }

  // The due date determines whether a deliverable is late.
  if (effectiveDays !== null && effectiveDays < 0) {
    const daysLate = -effectiveDays;
    return {
      kind: "late",
      rail: "hatch",
      status,
      stamp: {
        text: `${daysLate} ${daysLate === 1 ? "DAY" : "DAYS"} LATE`,
        style: "solid",
      },
      sub: status,
      daysLate,
      daysAhead: effectiveDays,
      dueField,
    };
  }

  const relative = effectiveDays === null ? "" : industryRelativeDays(effectiveDays);

  return {
    kind: "open",
    rail: "accent",
    status,
    stamp: { text: status, style: "tag" },
    sub: effectiveDays === null ? "no date set" : relative,
    daysLate: 0,
    daysAhead: effectiveDays,
    dueField,
  };
}

function countAllProjectDeliverables() {
  let count = 0;
  if (!Array.isArray(db)) return 0;
  for (let i = 0; i < db.length; i += 1) {
    const list = db[i]?.deliverables;
    if (Array.isArray(list)) {
      for (let j = 0; j < list.length; j += 1) {
        if (list[j]) count += 1;
      }
    }
  }
  return count;
}

function getAllProjectDeliverableRows() {
  const rows = [];
  (Array.isArray(db) ? db : []).forEach((project) => {
    const deliverables =
      typeof getOverviewDeliverables === "function"
        ? getOverviewDeliverables(project)
        : Array.isArray(project?.deliverables)
          ? project.deliverables
          : [];
    deliverables.forEach((deliverable) => {
      if (!deliverable) return;
      rows.push({ project, deliverable });
    });
  });
  return rows;
}

// Clicks on controls inside a row must not count as "select this row".
function isInteractiveTarget(target) {
  return !!target?.closest?.(
    "button, a, input, textarea, select, [role='button'], [contenteditable='true']"
  );
}

// ---------------------------------------------------------------------------
// Shared pieces: stamps, date fields, action stamps
// ---------------------------------------------------------------------------

function getRegisterStampText(state) {
  return String(state?.stamp?.text || "").trim();
}

// Returns null when there is nothing worth stamping; callers skip the cell.
function createRegisterStamp(state, deliverable, project, { text, dateField } = {}) {
  const label = String(text ?? getRegisterStampText(state)).trim();
  if (!label) return null;
  const tooltip = dateField
    ? `${describeDeliverableDue(deliverable)} Click to change.`
    : "Select this deliverable and choose a status in the command line";
  const stamp = el("button", {
    type: "button",
    className: `reg-stamp reg-stamp--${state.stamp.style}`,
    textContent: label,
    title: tooltip,
    "aria-label": dateField ? tooltip : `Status: ${label}. Select to change status.`,
  });
  stamp.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    if (dateField) {
      showCalendarForDeliverableBadge(stamp, deliverable, project, dateField);
    } else {
      selectDeliverableForCommands(deliverable, project, { expand: true, focus: "status" });
    }
  });
  return stamp;
}

// The single Due cell opens the due date calendar.
function createRegisterDueField(deliverable, project, state) {
  const field = state.dueField;
  const value = field ? String(deliverable?.[field] || "").trim() : "";
  const description = describeDeliverableDue(deliverable);
  const wrap = el("div", {
    className: `reg-field reg-field--due${
      value ? " is-dated" : " is-blank"
    }`,
    role: "button",
    tabIndex: 0,
    title: value ? `${description} Click to change.` : "Set a due date.",
    "aria-label": value ? description : "Set a due date",
  });
  // An unset date reads as an empty cell.
  const val = el("div", { className: `reg-val${value ? "" : " is-empty"}` });
  if (value) {
    val.append(document.createTextNode(humanDate(value) || value));
  } else {
    val.textContent = "—";
  }
  if (state.kind === "late") wrap.classList.add("is-late");
  const open = (event) => {
    event.preventDefault();
    event.stopPropagation();
    showCalendarForDeliverableBadge(wrap, deliverable, project, field);
  };
  wrap.addEventListener("click", open);
  wrap.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") open(event);
  });
  wrap.append(val);
  const days = value ? industryDayDiff(parseDueStr(value)) : null;
  if (days !== null && !isFinished(deliverable) && days <= 0) {
    wrap.appendChild(el("span", {
      className: `reg-date-context${days < 0 ? " is-late" : ""}`,
      textContent: days === 0 ? "Due today" : industryRelativeDays(days),
    }));
  }
  return wrap;
}

function createRegisterIco({ text, title, className = "", onClick }) {
  const button = el("button", {
    type: "button",
    className: `reg-ico ${className}`.trim(),
    textContent: text,
    title,
    "aria-label": title,
  });
  button.draggable = false;
  button.addEventListener("dragstart", (event) => {
    event.preventDefault();
    event.stopPropagation();
  });
  button.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    const result = onClick?.(event);
    if (result && typeof result.catch === "function") {
      result.catch((error) => console.warn("Deliverable action failed:", error));
    }
  });
  return button;
}

// Notes stay in one button; the corner badge counts important project notes.
function addImportantNotesBadge(button, project) {
  const count = getProjectImportantItems(project).length;
  button.classList.add("notes-badge-host");
  if (!count) return;
  button.classList.add("has-count");
  const label = `${button.title}. ${industryPlural(count, "important note")}`;
  button.title = label;
  button.setAttribute("aria-label", label);
  button.appendChild(el("span", {
    className: "notes-important-badge",
    textContent: String(count),
    "aria-hidden": "true",
  }));
}

function createRegisterActions(deliverable, project) {
  const wrap = el("div", { className: "reg-actions" });
  if (!project) return wrap;
  const hasNotes = Boolean(
    typeof getProjectNotesText === "function"
      ? getProjectNotesText(project).trim()
      : String(project.notes || "").trim()
  );
  const notes = createRegisterIco({
    text: "",
    className: hasNotes ? "has-count" : "",
    title: hasNotes
      ? "Project notes — click to view or edit"
      : "Add project notes",
    onClick: () => openProjectNotesModal(project),
  });
  notes.prepend(createIcon("M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z", 15));
  wrap.appendChild(notes);
  return wrap;
}

function attachDeliverableRename(nameEl, deliverable, trigger = nameEl) {
  if (trigger === nameEl) nameEl.title = "Double-click to rename";
  trigger.addEventListener(trigger === nameEl ? "dblclick" : "click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    const input = el("input", {
      className: "reg-code-input",
      type: "text",
      value: deliverable.name || "",
    });
    nameEl.hidden = true;
    nameEl.parentNode.insertBefore(input, nameEl.nextSibling);
    input.focus();
    input.select();
    let finished = false;
    const finish = async (shouldSave) => {
      if (finished) return;
      finished = true;
      const next = input.value.trim();
      if (shouldSave && next && next !== deliverable.name) {
        deliverable.name = next;
        nameEl.textContent = next;
        await save();
      }
      input.remove();
      nameEl.hidden = false;
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        finish(true);
      } else if (e.key === "Escape") {
        e.preventDefault();
        finish(false);
      }
    });
    input.addEventListener("blur", () => finish(true));
    input.addEventListener("click", (e) => e.stopPropagation());
  });
}

// ---------------------------------------------------------------------------
// 1a — Register row (list view)
// ---------------------------------------------------------------------------

function buildDeliverableRegisterColumns(deliverable, project) {
  syncDeliverableWorkItemFields(deliverable);
  if (!deliverable.id) deliverable.id = createId("dlv");
  const state = getDeliverableRegisterState(deliverable);

  const code = el("div", {
    className: "reg-code",
    textContent: deliverable.name || "Deliverable",
  });
  attachDeliverableRename(code, deliverable);

  const due = createRegisterDueField(deliverable, project, state);

  // Deadline warnings live beside dates; status always shows workflow state.
  const statusCol = el("div", { className: "reg-status" });
  const workflowState = { ...state, stamp: { text: state.status, style: "tag" } };
  const stamp = createRegisterStamp(workflowState, deliverable, project);
  if (stamp) {
    stamp.dataset.status = LABEL_TO_KEY[state.status] || "inProgress";
    statusCol.appendChild(stamp);
  }

  const actions = createRegisterActions(deliverable, project);
  return [code, due, statusCol, actions];
}

function renderDeliverableRegisterCell(cell, deliverable, project) {
  if (!cell) return;
  cell.innerHTML = "";
  cell.classList.add("reg-cell");
  if (!deliverable) {
    cell.appendChild(el("div", { className: "reg-code is-empty", textContent: "—" }));
    return;
  }
  buildDeliverableRegisterColumns(deliverable, project).forEach((node) =>
    cell.appendChild(node)
  );
}

// Grouped-by-project mode stacks every visible deliverable of a project in
// one row; each becomes its own four-column line under the shared project.
function renderDeliverableRegisterCellGroup(cell, deliverables, project, note = "") {
  if (!cell) return;
  cell.innerHTML = "";
  cell.classList.add("reg-cell", "reg-cell--multi");
  const stack = el("div", { className: "reg-multi" });
  if (note) {
    stack.appendChild(el("div", { className: "reg-note", textContent: note }));
  }
  if (!deliverables.length) {
    stack.appendChild(el("div", { className: "reg-code is-empty", textContent: "—" }));
  }
  deliverables.forEach((deliverable) => {
    const line = el("div", {
      className: `reg-line reg-line--${getDeliverableRegisterState(deliverable).kind}`,
      tabIndex: 0,
    });
    line.dataset.deliverableId = String(deliverable.id || "");
    buildDeliverableRegisterColumns(deliverable, project).forEach((node) =>
      line.appendChild(node)
    );
    attachDeliverableSelection(line, deliverable, project);
    stack.appendChild(line);
  });
  cell.appendChild(stack);
}

// Selectable rows/cards and the record each one stands for, so a Shift-click
// can walk the rows on screen between the anchor and the clicked row.
const industrySelectableTargets = new WeakMap();

// Clicking (or pressing Enter on) a row makes it the target of the command
// line. Ctrl-click adds or removes a row; Shift-click selects a range.
function attachDeliverableSelection(element, deliverable, project) {
  industrySelectableTargets.set(element, { deliverable, project });
  element.classList.add("cmd-selectable");
  // Shift-click would otherwise extend the browser's text selection.
  element.addEventListener("mousedown", (event) => {
    if (event.shiftKey && !isInteractiveTarget(event.target)) event.preventDefault();
  });
  element.addEventListener("click", (event) => {
    const modifiedTitle = event.target.matches(".plate-title") && (event.shiftKey || event.ctrlKey || event.metaKey);
    if (!modifiedTitle && isInteractiveTarget(event.target)) return;
    if (event.shiftKey) {
      extendDeliverableSelectionTo(element, deliverable, project);
      return;
    }
    if (event.ctrlKey || event.metaKey) {
      toggleDeliverableInSelection(deliverable, project);
      return;
    }
    if (window.getSelection?.()?.toString()) return;
    selectDeliverableForCommands(deliverable, project);
  });
  element.addEventListener("keydown", (event) => {
    if (event.target !== element) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      selectDeliverableForCommands(deliverable, project, { expand: true });
    }
  });
}

// Turns the plain table row script.js builds into a register row: adds the
// rail, moves the account/nick under the project name, marks the state.
function decorateProjectRegisterRow(tr, project, deliverable) {
  if (!tr) return;
  const state = deliverable ? getDeliverableRegisterState(deliverable) : null;
  tr.classList.add("reg-row");
  if (state) tr.classList.add(`reg-row--${state.kind}`);
  if (deliverable && isDeliverablePinned(deliverable)) tr.classList.add("is-pinned");
  if (deliverable?.id) tr.dataset.deliverableId = String(deliverable.id);
  const projectKey = String(project?.id || project?.name || "").trim();
  if (projectKey) tr.dataset.projectKey = projectKey;

  const idCell = tr.querySelector(".cell-id");
  if (idCell && !idCell.querySelector(".reg-rail")) {
    idCell.insertBefore(
      el("span", { className: `reg-rail reg-rail--${state?.rail || "muted"}` }),
      idCell.firstChild
    );
  }

  const main = tr.querySelector(".project-details-main");
  if (main) {
    const smalls = [...main.querySelectorAll("small.muted")];
    const clientText = smalls
      .map((node) => node.textContent.replace(/^\s*\(|\)\s*$/g, "").trim())
      .filter(Boolean)
      .join(" · ");
    smalls.forEach((node) => node.remove());
    main.querySelector(".path-link, .project-title-text")?.classList.add("reg-pname");
    const meta = el("div", { className: "reg-client" });
    const idBadge = idCell?.querySelector(".id-badge");
    if (idBadge) meta.appendChild(idBadge);
    if (clientText) meta.appendChild(el("span", { textContent: `${idBadge ? " · " : ""}${clientText}` }));
    if (typeof isProjectWorkLocally === "function" && isProjectWorkLocally(project)) {
      const syncedBadge = el("button", {
        type: "button",
        className: "work-locally-badge",
        textContent: "SYNCED",
        title: `Synced locally${project?.localProjectPath ? `: ${project.localProjectPath}` : ""} — click for Sync settings`,
      });
      syncedBadge.addEventListener("click", (event) => {
        event.stopPropagation();
        if (typeof openProjectSyncDialog === "function") {
          void openProjectSyncDialog(project, { deliverable, initialView: "folders" });
        }
      });
      meta.appendChild(syncedBadge);
    }
    const rowSyncNotice =
      typeof getProjectPendingSyncNotice === "function" ? getProjectPendingSyncNotice(project) : null;
    if (rowSyncNotice) {
      const noticeText =
        typeof formatProjectSyncNoticeBadge === "function"
          ? formatProjectSyncNoticeBadge(rowSyncNotice)
          : "Sync available";
      const noticeBtn = el("button", {
        type: "button",
        className: `reg-sync-notice${rowSyncNotice.conflictCount > 0 ? " is-conflict" : ""}`,
        textContent: noticeText,
        title: `${rowSyncNotice.message || "Sync changes available"} — click to review, accept, deny, or save for later`,
      });
      noticeBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        if (typeof openProjectSyncDialog === "function") {
          void openProjectSyncDialog(project, { deliverable, initialView: "review" });
        }
      });
      meta.appendChild(noticeBtn);
    }
    main.appendChild(meta);
  }

  if (deliverable && !groupDeliverablesByProject) {
    tr.tabIndex = 0;
    attachDeliverableSelection(tr, deliverable, project);
  }
}

// Numbers each section divider ("Pinned — 01") and fills the footer count.
function finalizeProjectsRegister(tbody, pagination) {
  if (!tbody) return;
  const registerRows = [...tbody.children];
  registerRows.forEach((row, rowIndex) => {
    if (!row.classList.contains("week-separator-row")) return;
    const separator = row.querySelector(".week-separator");
    if (!separator) return;
    let count = separator.querySelector(".reg-sep-count");
    if (!count) {
      count = el("span", { className: "reg-sep-count" });
      separator.appendChild(count);
    }
    let sectionCount = 0;
    for (let i = rowIndex + 1; i < registerRows.length; i += 1) {
      if (registerRows[i].classList.contains("week-separator-row")) break;
      if (registerRows[i].classList.contains("reg-row")) sectionCount += 1;
    }
    count.textContent = String(sectionCount);
  });

  // Back-to-back rows of one project within a section read as one group: the
  // first row names the project, the rest show only their deliverable.
  let previousKey = "";
  registerRows.forEach((row) => {
    if (!row.classList.contains("reg-row")) {
      previousKey = "";
      return;
    }
    const key = row.dataset.projectKey || "";
    row.classList.toggle("reg-row--continued", Boolean(key) && key === previousKey);
    previousKey = key;
  });

  const footer = document.getElementById("registerFooterCount");
  if (footer) {
    const shown = Array.isArray(pagination?.items) ? pagination.items.length : 0;
    const total = countAllProjectDeliverables();
    footer.textContent = `${shown} of ${total} shown`;
  }
  syncCommandDockSelection();
}

// ---------------------------------------------------------------------------
// 1b — Deliverable plate (board view)
// ---------------------------------------------------------------------------

function createBlueprintCorners() {
  return ["tl", "tr", "bl", "br"].map((pos) => el("i", { className: `corner ${pos}` }));
}

function plateFolderLabel(project) {
  return isProjectWorkLocally(project) ? "Open local folder" : "Open server folder";
}

function renderDeliverablePlateCard(deliverable, project, columnKey) {
  syncDeliverableWorkItemFields(deliverable);
  const deliverableId = String(deliverable?.id || createId("dlv")).trim();
  if (!deliverable.id) deliverable.id = deliverableId;
  const state = getDeliverableRegisterState(deliverable);

  const card = el("div", {
    className: `deliverable-card-new plate-card blueprint plate-card--${state.kind}${
      isDeliverablePinned(deliverable) ? " is-pinned-deliverable" : ""
    }`,
    tabIndex: 0,
  });
  card.dataset.deliverableId = deliverableId;
  createBlueprintCorners().forEach((corner) => card.appendChild(corner));

  const head = el("div", { className: "plate-head" });
  const identity = el("div", { className: "plate-identity" });
  const title = el("button", {
    type: "button",
    className: "plate-title", textContent: deliverable.name || "Deliverable",
    title: [plateFolderLabel(project), getProjectActionFolderPath(project)].filter(Boolean).join(": "),
  });
  title.addEventListener("click", event => {
    if (event.shiftKey || event.ctrlKey || event.metaKey || event.detail > 1) return;
    void openProjectPathFolder(project);
  });
  identity.appendChild(title);
  head.appendChild(identity);
  const syncControls = el("div", {
    className: "plate-sync-controls",
    role: "group",
    "aria-label": "Project sync",
  });
  const synced = isProjectWorkLocally(project);
  const checkingSync =
    typeof isProjectSyncChecking === "function" && isProjectSyncChecking(project);
  const syncToggleBtn = el("button", {
    type: "button",
    className: `plate-sync-toggle${synced ? " is-synced" : ""}${checkingSync ? " is-checking" : ""}`,
    "aria-pressed": String(synced),
    title: synced
      ? "Sync is ON (working locally). Click to turn Sync off and check for unuploaded local edits."
      : "Sync is OFF (working on server). Click to turn Sync on and sync this project locally.",
  });
  syncToggleBtn.append(
    createIcon("M21 2v6h-6 M3 12a9 9 0 0 1 15-6.7L21 8 M3 22v-6h6 M21 12a9 9 0 0 1-15 6.7L3 16", 12),
    el("span", { textContent: checkingSync ? "Sync…" : "Sync" })
  );
  syncToggleBtn.addEventListener("click", async (event) => {
    event.stopPropagation();
    syncControls.inert = true;
    try {
      await toggleCommandDockWorkLocally(!isProjectWorkLocally(project), { project, deliverable });
    } finally {
      syncControls.inert = false;
    }
  });
  const syncSettingsBtn = el("button", {
    type: "button",
    className: "plate-sync-settings",
    title: "Sync settings & folders for this project",
    "aria-label": "Sync settings and folders",
  });
  syncSettingsBtn.appendChild(
    createIcon("M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.09a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z", 12)
  );
  syncSettingsBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (typeof openProjectSyncDialog === "function") {
      void openProjectSyncDialog(project, { deliverable, initialView: "folders" });
    }
  });
  syncControls.append(syncToggleBtn, syncSettingsBtn);
  card.appendChild(head);

  // Project number and name retain the directory context menu.
  const projectId = String(project?.id || "").trim();
  const projectName = String(project?.name || "").trim();
  const clientLabel = getProjectClientLabel(project);
  const projectLine = [projectId, projectName].filter(Boolean).join(" · ");
  if (projectLine) {
    const nameEl = el("div", {
      className: "plate-project",
      title: [projectLine, clientLabel].filter(Boolean).join("\n"),
    });
    // These two columns group work independently of its status.
    if (columnKey === "pinned" || columnKey === "nodate") {
      nameEl.appendChild(createRegisterStamp(state, deliverable, project, { text: state.status }));
    }
    if (projectId) nameEl.appendChild(el("span", { className: "plate-number", textContent: projectId }));
    const parts = projectName.split(",").map(part => part.trim());
    const city = parts.length >= 4 ? parts.at(-2) : "";
    const region = city ? parts.at(-1).match(/^[A-Z]{2}\b/)?.[0] : "";
    const shortName = project.nick || (region ? parts[0] : projectName);
    const location = region ? city + ", " + region : "";
    nameEl.appendChild(el("span", { className: "plate-project-text",
      textContent: [shortName, location].filter(Boolean).join(" · "),
    }));
    attachProjectDirectoryContextMenu(nameEl, project);
    card.appendChild(nameEl);
  }

  const plateSyncNotice =
    typeof getProjectPendingSyncNotice === "function" ? getProjectPendingSyncNotice(project) : null;
  if (plateSyncNotice) {
    const noticeBadgeText =
      typeof formatProjectSyncNoticeBadge === "function"
        ? formatProjectSyncNoticeBadge(plateSyncNotice)
        : "Sync recommended";
    const noticeBtn = el("button", {
      type: "button",
      className: `plate-sync-notice${plateSyncNotice.conflictCount > 0 ? " is-conflict" : ""}`,
      title: `${plateSyncNotice.message || "Sync changes detected."} Click to review options (Accept, Deny, or Save for later).`,
      "aria-label": `Sync notification: ${noticeBadgeText}. Click to view sync options.`,
    });
    noticeBtn.append(
      createIcon(
        plateSyncNotice.conflictCount > 0
          ? "M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z M12 9v4 M12 17h.01"
          : "M21 2v6h-6 M3 12a9 9 0 0 1 15-6.7L21 8 M3 22v-6h6 M21 12a9 9 0 0 1-15 6.7L3 16",
        13
      ),
      el("span", { className: "plate-sync-notice-label", textContent: noticeBadgeText }),
      el("span", { className: "plate-sync-notice-action", textContent: "Review" })
    );
    noticeBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      if (typeof openProjectSyncDialog === "function") {
        void openProjectSyncDialog(project, { deliverable, initialView: "review" });
      }
    });
    card.appendChild(noticeBtn);
  }

  const dueValue = getEffectiveDueStr(deliverable);
  const date = dueValue ? humanDate(dueValue) || dueValue : "";
  const days = state.daysAhead;
  const tone = state.kind === "done" ? "done" : state.kind === "late" ? "late"
    : days === 0 ? "today" : days === 1 ? "tomorrow" : "later";
  const dueDate = parseDueStr(dueValue);
  const shortDate = dueDate?.toLocaleDateString(undefined, {
    month: "short", day: "numeric",
    ...(dueDate.getFullYear() !== new Date().getFullYear() ? { year: "numeric" } : {}),
  });
  const dateLabel = tone === "today" ? "Today" : shortDate || date || "Set date";
  const dueCell = el("button", {
    type: "button", className: "plate-deadline",
    title: date ? describeDeliverableDue(deliverable) + " Click to change." : "Set a due date",
    "aria-label": date ? "Change due date, " + date : "Set a due date",
  });
  dueCell.dataset.tone = tone;
  const dateIcon = tone === "done" ? "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M8 12l3 3 5-6"
    : tone === "late" ? "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v6 M12 16h.01"
    : "M3 7q0-2 2-2h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2zM7 3v4M17 3v4M3 10h18";
  dueCell.append(createIcon(dateIcon, 15), document.createTextNode(dateLabel));
  dueCell.addEventListener("click", () =>
    showCalendarForDeliverableBadge(dueCell, deliverable, project, state.dueField));
  const foot = el("div", { className: "plate-foot" });
  const actions = el("button", { type: "button", className: "plate-more",
    title: "Deliverable actions", "aria-label": "Deliverable actions", "aria-haspopup": "dialog",
    textContent: "•••" });
  actions.addEventListener("click", () => openDeliverableQuickPopover(actions, deliverable, project));
  foot.append(dueCell, el("span", { className: "plate-spacer" }), syncControls, actions);
  if (project) {
    // Match the Project Notes editor, including its fallback for older projects.
    const count = getProjectNotesText(project).split(/\r\n?|\n/).filter(line => line.trim()).length;
    const label = `Project notes, ${count} ${count === 1 ? "line" : "lines"}. Click to view or edit.`;
    const notes = el("button", {
      type: "button",
      className: "plate-notes reg-kick",
      textContent: String(count),
      title: label,
      "aria-label": label,
    });
    notes.addEventListener("click", (event) => {
      event.stopPropagation();
      openProjectNotesModal(project);
    });
    notes.prepend(createIcon("M5 4h14q2 0 2 2v10q0 2-2 2H9l-6 4V6q0-2 2-2z", 15));
    foot.appendChild(notes);
  }
  card.appendChild(foot);
  card.addEventListener("contextmenu", event => {
    if (event.defaultPrevented || (event.target !== title && isInteractiveTarget(event.target))) return;
    event.preventDefault();
    openDeliverableQuickPopover(actions, deliverable, project);
  });
  card.addEventListener("dblclick", event => {
    if (isInteractiveTarget(event.target) || event.shiftKey || event.ctrlKey || event.metaKey) return;
    const index = db.indexOf(project);
    if (index >= 0) openEdit(index, deliverableId);
  });

  attachDeliverableSelection(card, deliverable, project);
  return card;
}

// ---------------------------------------------------------------------------
// 1c — Command dock: one command line for the whole application
// ---------------------------------------------------------------------------
//
// Works in either order: type an action and then pick a deliverable, or pick a
// deliverable and then type. The line also searches: projects first, then the
// chosen project's deliverables, then commands. The action list stays
// collapsed under the line until the user expands it.

let industryCommandDock = null;

const COMMAND_SHELF_ICONS = {
  "terminal": "M4 6l6 6-6 6m9 0h7",
  "folder": "M3 5q0-1 1-1h6l2 2h8q1 0 1 1v11q0 2-2 2H5q-2 0-2-2zM3 10h18",
  "grid": "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  "up": "M6 15l6-6 6 6",
  "down": "M6 9l6 6 6-6",
  "right": "M9 6l6 6-6 6",
  "spark": "M10 3q1 8 9 9-8 1-9 9-1-8-8-9 8-1 8-9M19 2v5m-2.5-2.5h5M19 17v4m-2-2h4",
  "add-deliverable": "M12 5v14M5 12h14",
  "notes": "M4 3h16v12l-6 6H4zM14 21v-6h6M8 8h8m-8 4h5",
  "ask-ai-assistant": "M10 3q1 8 9 9-8 1-9 9-1-8-8-9 8-1 8-9M19 2v5m-2.5-2.5h5M19 17v4m-2-2h4",
  "edit-project": "M3 21l5-1L21 7l-4-4L4 16zM14 6l4 4",
  "sync-settings": "M9.5 4l.8-2h3.4l.8 2 2.3 1.3 2.3-.3 1.8 3-1.5 2v4l1.5 2-1.8 3-2.3-.3-2.3 1.3-.8 2h-3.4l-.8-2-2.3-1.3-2.3.3-1.8-3 1.5-2v-4L3.1 8l1.8-3 2.3.3zM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
  "set-due-date": "M3 5h18v16H3zM3 10h18M8 3v4m8-4v4",
  "add-to-timesheet": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2",
  "rename-deliverable": "M3 21l5-1L21 7l-4-4L4 16zM14 6l4 4",
  "duplicate-deliverable": "M9 9h12v12H9zM5 15H3V3h12v2",
  "pin": "M9 3h11v3h-2l-3 6 1 4-1 1-9-9 1-1 3 1 3-2V3M3 21l7-8",
  "delete": "M3 6h18M9 3h6M6 6l1 15h10l1-15M10 10v7m4-7v7",
  "toolCleanDrawings": "M3 18l10-10 4 4L7 22zM10 11l4 4M17 2v4m-2-2h4M6 3v6M3 6h6m10 9v6m-3-3h6",
  "toolPublishDwgs": "M12 16V3m-5 5 5-5 5 5M4 14v5q0 2 2 2h12q2 0 2-2v-5",
  "toolOpenCadFiles": "M2 8l10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5",
  "toolTitleblock": "M3 4h18v16H3zM16 4v16m0-6h5",
  "toolPublishPartial": "M6 8V3h12v5M6 17H3V8h18v9h-3M6 14h12v7H6zM17 11h1",
  "toolStartProject": "M12 5v14M5 12h14",
  "toolSubmittal": "M5 3h10l4 4v14H5zM14 3v6h5M9 14l2 2 4-4",
  "toolRFI": "M4 4h16q1 0 1 1v11q0 1-1 1h-9l-7 4v-4H3V5q0-1 1-1zM8 9h8m-8 4h5",
  "toolCreateNarrativeTemplate": "M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h4",
  "toolCreatePlanCheckTemplate": "M10 19H3V4h18v7M3 11h7V4m3 13 3 3 6-7",
  "toolBackupDrawings": "M4 3h13l4 4v14H4zM8 3v6h8V3M8 21v-8h9v8",
  "toolManageLayers": "M9 14l6-6M10 8l4-4a4.3 4.3 0 0 1 6 6l-4 4M14 16l-4 4a4.3 4.3 0 0 1-6-6l4-4",
  "toolCleanXrefs": "M9 9h12v12H9zM5 15H3V3h12v2",
  "toolWireSizer": "M14 2 4 14h7l-1 8 10-12h-7z",
  "toolOpenServerFolder": "M3 5q0-1 1-1h6l2 2h8q1 0 1 1v11q0 2-2 2H5q-2 0-2-2zM3 10h18",
  "toolCopyProjectLocally": "M3 11a9 9 0 0 1 16-5l2 2m0-5v5h-5m5 5a9 9 0 0 1-16 5l-2-2m0 5v-5h5",
  "quick": "M2 8l10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5",
};

function commandShelfIcon(key, size = 18) {
  const name = key.startsWith("quick:") ? "quick" : key.replace(/^tool:/, "");
  const icon = createIcon(COMMAND_SHELF_ICONS[name] || COMMAND_SHELF_ICONS.grid, size);
  icon.classList.add("cmd-icon");
  return icon;
}

// Keep the same command nodes for browsing, keyboard navigation and ranked search.
function showCommandShelf(view) {
  const dock = industryCommandDock;
  dock.view = view;
  dock.input.value = view === "target" ? "#" : "";
  dock.cancelToolSearch?.();
  setCommandDockActive(-1);
  filterCommandDock();
  dock.columns.scrollTop = 0;
  dock.input.focus({ preventScroll: true });
}

function updateCommandShelf(dock, searching) {
  const multi = dock.multi.length > 1;
  const view = searching ? "search" : multi ? "all" : dock.view;
  const overview = view === "overview";
  dock.columns.dataset.view = view;
  dock.browse.hidden = multi;
  dock.browseLabel.textContent = overview ? "All actions" : "Overview";
  const groups = dock.deliverable
    ? ["status", "deliverable", "tools-all", "ai-review"]
    : ["target", "project", "tools-all", "ai-review"];
  for (const group of dock.sections) {
    group.heading.disabled = searching || multi || view === group.key;
    if (group.recent) group.heading.firstChild.textContent = overview ? "Recent projects" : "Projects";
  }
  if (searching) return;
  for (const item of dock.items) {
    if (overview ? !groups.includes(item.group) || !item.onShelf : view !== "all" && view !== item.group) item.node.hidden = true;
  }
}

function ensureCommandDock() {
  if (industryCommandDock) return industryCommandDock;

  const root = el("div", {
    className: "cmd-dock",
    id: "commandDock",
    role: "region",
    "aria-label": "Command line",
  });
  root.dataset.expanded = "false";

  // Expandable action list (above the line)
  const body = el("div", { className: "cmd-dock-body", id: "commandShelf" });
  body.hidden = true;
  const columns = el("div", { className: "cmd-body" });
  const left = el("div", { className: "cmd-col cmd-col--left" });
  const right = el("div", { className: "cmd-col cmd-col--right" });
  const emptyNotice = el("div", { className: "cmd-no-results", role: "status" });
  emptyNotice.hidden = true;
  columns.append(left, right, emptyNotice);
  const smartHint = el("div", { className: "cmd-smart-hint" });
  smartHint.hidden = true;
  const promptView = el("div", { className: "cmd-prompt-view" });
  promptView.hidden = true;
  const foot = el("div", { className: "cmd-foot" });
  const scope = el("span", { className: "reg-kick cmd-scope" });
  const footShortcuts = el("span", {
    className: "reg-kick cmd-shortcuts",
    textContent: "←→ ↑↓ move · ↩ run · # find a project · esc exit",
  });
  const browseLabel = el("span", { textContent: "All actions" });
  const browse = el("button", { type: "button", className: "cmd-browse" }, [
    commandShelfIcon("grid", 16), browseLabel,
  ]);
  browse.addEventListener("click", () => {
    const overview = columns.dataset.view === "overview";
    showCommandShelf(overview ? "all" : "overview");
  });
  foot.append(
    browse, smartHint,
    footShortcuts,
    el("span", { className: "cmd-spacer" }),
    scope
  );
  body.append(columns, promptView, foot);

  // The line itself
  const bar = el("div", { className: "cmd-dock-bar" });
  const context = el("button", {
    type: "button",
    className: "reg-kick cmd-context",
    title: "Selected deliverable — click to clear",
  });
  const contextLabel = el("span");
  context.append(commandShelfIcon("folder"), contextLabel, commandShelfIcon("down", 15));
  const input = el("input", {
    type: "text",
    className: "cmd-search",
    placeholder: "Type a command…",
    "aria-label": "Command line",
    autocomplete: "off",
    spellcheck: false,
  });
  const pending = el("span", { className: "reg-kick cmd-pending" });
  pending.hidden = true;
  // Per-project: it shows, and changes, Sync (local copy) for whichever project is
  // selected, so commands run on its local copy instead of the server folder.
  const workLocally = el("label", { className: "reg-kick cmd-work-locally" });
  const workLocallyInput = el("input", {
    type: "checkbox",
    className: "cmd-work-locally-input",
    disabled: true,
  });
  workLocally.append(workLocallyInput, el("span", { textContent: "Sync" }));
  const syncSettingsBtn = el("button", {
    type: "button",
    className: "cmd-sync-settings",
    title: "Sync settings & folders for this project",
    "aria-label": "Sync settings and folders",
    disabled: true,
  });
  syncSettingsBtn.appendChild(
    createIcon("M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.09a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z", 14)
  );
  const hint = el("span", { className: "reg-kick cmd-key", textContent: "Ctrl K" });
  const expand = el("button", {
    type: "button",
    className: "cmd-expand",
    "aria-controls": "commandShelf",
    "aria-label": "Actions",
    "aria-expanded": "false",
    title: "Show available actions",
  });
  expand.append(
    el("span", { className: "reg-kick", textContent: "Actions" }),
    el("span", { className: "cmd-expand-chevron" }, [commandShelfIcon("up", 16)])
  );
  const entry = el("label", { className: "cmd-entry" }, [commandShelfIcon("terminal", 21), input]);
  bar.append(context, entry, pending, hint, workLocally, syncSettingsBtn, expand);

  root.append(body, bar);
  document.body.appendChild(root);

  industryCommandDock = {
    root,
    body,
    columns,
    emptyNotice,
    smartHint,
    promptView,
    foot,
    footShortcuts,
    browse,
    browseLabel,
    view: "overview",
    left,
    right,
    scope,
    context,
    contextLabel,
    recentProjectIds: [],
    input,
    pending,
    workLocally,
    workLocallyInput,
    syncSettingsBtn,
    expand,
    deliverable: null,
    project: null,
    // Ctrl/Shift-click selection: holds every selected row when there is more
    // than one (deliverable/project above stay the last one clicked).
    multi: [],
    anchor: null,
    pendingKey: null,
    pendingLabel: "",
    items: [],
    sections: [],
    itemByNode: new WeakMap(),
    activeIndex: -1,
    expanded: false,
    dirty: true,
  };

  input.addEventListener("click", () => {
    if (!industryCommandDock.expanded && !industryActivePrompt) setCommandDockExpanded(true);
  });
  input.addEventListener("input", () => {
    if (industryActivePrompt) {
      handleCommandDockPromptInput();
      return;
    }
    if (input.value.trim() && !industryCommandDock.expanded) {
      setCommandDockExpanded(true);
      return;
    }
    if (industryCommandDock.dirty) {
      industryCommandDock.dirty = false;
      renderCommandDockItems();
      return;
    }
    filterCommandDock();
  });
  installCommandToolSuggestions(industryCommandDock);
  input.addEventListener("keydown", handleCommandDockKeydown);
  workLocallyInput.addEventListener("change", () => {
    void toggleCommandDockWorkLocally(workLocallyInput.checked);
  });
  syncSettingsBtn.addEventListener("click", () => {
    const dock = industryCommandDock;
    if (!dock?.project || dock.multi.length > 1) return;
    if (typeof openProjectSyncDialog === "function") {
      void openProjectSyncDialog(dock.project, {
        deliverable: dock.deliverable || null,
        initialView: "folders",
      });
    }
  });
  // Capture before outside controls run: explicit status/action triggers can
  // still reopen the sheet, while ordinary outside clicks simply dismiss it.
  document.addEventListener("pointerdown", (event) => {
    if (industryCommandDock.expanded && !root.contains(event.target)) {
      if (industryActivePrompt) return;
      setCommandDockExpanded(false);
    }
  }, true);
  body.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target.closest(".cmd-browse, .cmd-group-label")) return;
    if (event.target !== input) handleCommandDockKeydown(event);
  });
  body.addEventListener("click", (event) => {
    const node = event.target?.closest?.(".cmd-item");
    if (!node) return;
    const item = industryCommandDock.itemByNode?.get(node);
    if (!item) return;
    event.preventDefault();
    event.stopPropagation();
    runCommandDockItem(item);
  });
  body.addEventListener("mousemove", (event) => {
    const node = event.target?.closest?.(".cmd-item");
    if (!node) return;
    const item = industryCommandDock.itemByNode?.get(node);
    if (!item || typeof item._itemIndex !== "number") return;
    if (item._itemIndex !== industryCommandDock.activeIndex) {
      setCommandDockActive(item._itemIndex);
    }
  });
  expand.addEventListener("click", () => {
    setCommandDockExpanded(!industryCommandDock.expanded);
    if (industryCommandDock.expanded) input.focus({ preventScroll: true });
  });
  context.addEventListener("click", () => {
    if (industryActivePrompt) {
      cancelCommandDockPrompt();
      return;
    }
    if (industryCommandDock.deliverable || industryCommandDock.project) {
      clearCommandDockSelection();
    } else {
      input.value = "#";
      setCommandDockExpanded(true);
    }
    input.focus({ preventScroll: true });
  });

  updateCommandDockContext();
  return industryCommandDock;
}

function setCommandDockExpanded(expanded) {
  const dock = ensureCommandDock();
  if (!expanded) dock.view = "overview";
  if (!expanded) dock.cancelToolSearch?.();
  dock.expanded = !!expanded;
  dock.body.hidden = !dock.expanded;
  dock.root.dataset.expanded = String(dock.expanded);
  dock.expand.setAttribute("aria-expanded", String(dock.expanded));
  dock.expand.title = dock.expanded ? "Hide available actions" : "Show available actions";
  if (dock.expanded && !industryActivePrompt) {
    if (dock.dirty) {
      dock.dirty = false;
      renderCommandDockItems();
    } else {
      filterCommandDock();
    }
  }
}

function countCommandDockProjectDeliverables(project, cutoff, showAll) {
  const list = Array.isArray(project?.deliverables) ? project.deliverables : [];
  if (!list.length) return 0;
  if (showAll) {
    let total = 0;
    for (let i = 0; i < list.length; i += 1) {
      if (list[i]) total += 1;
    }
    return total;
  }
  let count = 0;
  for (let i = 0; i < list.length; i += 1) {
    const candidate = list[i];
    if (!candidate) continue;
    const due = parseDueStr(getEffectiveDueStr(candidate));
    if (!due || due >= cutoff) count += 1;
  }
  return count;
}

function getCommandDockProjectDeliverables(project, { includeAll = false, now = new Date() } = {}) {
  if (!project) return [];
  const list =
    typeof getOverviewDeliverables === "function"
      ? getOverviewDeliverables(project)
      : Array.isArray(project.deliverables)
        ? project.deliverables
        : [];
  const cutoff = new Date(now);
  cutoff.setHours(0, 0, 0, 0);
  cutoff.setDate(cutoff.getDate() - 30);
  const showAll = includeAll ||
    (typeof userSettings !== "undefined" && userSettings.commandLineShowAllDeliverables === true);
  const sorted = list.filter((candidate) => {
    if (!candidate) return false;
    if (showAll) return true;
    const due = parseDueStr(getEffectiveDueStr(candidate));
    return !due || due >= cutoff;
  });
  sorted.sort(compareDeliverablesByDueDesc);
  return sorted;
}

function updateCommandDockContext() {
  const dock = ensureCommandDock();
  const label = dock.contextLabel || dock.context;
  const { deliverable, project } = dock;
  dock.context.classList.remove("has-selection", "has-project");
  const multiCount = dock.multi.length > 1 ? dock.multi.length : 0;
  if (multiCount) {
    label.textContent = `${multiCount} deliverables selected`;
    dock.context.classList.add("has-selection");
    dock.context.title = "Selected deliverables — click to clear";
    dock.scope.textContent = `Acts on ${multiCount} deliverables · pin, unpin or set a status`;
    dock.input.placeholder = "Type pin, unpin or a status…";
  } else if (deliverable) {
    const parts = [
      String(project?.id || "").trim(),
      String(deliverable?.name || "Deliverable").trim(),
      getProjectShortName(project),
    ].filter(Boolean);
    label.textContent = parts.join(" · ");
    dock.context.classList.add("has-selection");
    dock.context.title = "Selected deliverable — click to go back to the project";
    dock.scope.textContent = "Acts on 1 deliverable";
    dock.input.placeholder = "Type a command · # to search projects…";
  } else if (project) {
    const parts = [String(project?.id || "").trim(), getProjectShortName(project)].filter(Boolean);
    label.textContent = parts.join(" · ");
    dock.context.classList.add("has-project");
    dock.context.title = "Selected project — click to clear";
    dock.scope.textContent = "Project commands available · select a deliverable for more actions";
    dock.input.placeholder = dock.pendingKey
      ? "Now choose a deliverable · # to search…"
      : "Type a command · # to search projects or deliverables…";
  } else {
    label.textContent = "Select project";
    dock.context.title = "Type # then a project number or name, or click a row";
    dock.scope.textContent = "Select a project to run commands";
    dock.input.placeholder = dock.pendingKey
      ? "Now select a row or type # to search a project…"
      : "Type a command or # to find a project";
  }
  // Work locally is per project, so it is off limits while several are selected.
  const workLocallyProject = multiCount ? null : project;
  const workLocally = !!workLocallyProject && isProjectWorkLocally(workLocallyProject);
  const syncAgeLabel =
    workLocally &&
    workLocallyProject?.lastLocalSyncAt &&
    typeof formatLocalSyncAgeLabel === "function"
      ? formatLocalSyncAgeLabel(workLocallyProject.lastLocalSyncAt)
      : "";
  if (workLocally) {
    dock.scope.textContent += syncAgeLabel
      ? ` · working on the local copy · ${syncAgeLabel}`
      : " · working on the local copy";
  }
  dock.workLocallyInput.checked = workLocally;
  dock.workLocallyInput.disabled = !workLocallyProject;
  dock.workLocally.classList.toggle("is-checked", workLocally);
  dock.workLocally.classList.toggle("is-disabled", !workLocallyProject);
  dock.workLocally.title = workLocallyProject
    ? `Sync project locally: the folder, quick access and tools use this project's Local Projects folder instead of the server${
        syncAgeLabel ? ` (last ${syncAgeLabel})` : ""
      }`
    : "Select a project to sync locally";
  if (dock.syncSettingsBtn) {
    dock.syncSettingsBtn.disabled = !workLocallyProject;
    dock.syncSettingsBtn.title = workLocallyProject
      ? "Sync settings & folders for this project"
      : "Select a project to configure synced folders";
  }
  if (dock.pendingKey) {
    const pending = dock.items.find(item => item.key === dock.pendingKey);
    const targetLabel = pending?.scope === "project" ? "project" : "deliverable";
    dock.pending.textContent = `${dock.pendingLabel} · waiting for a ${targetLabel}`;
    dock.pending.hidden = false;
  } else {
    dock.pending.hidden = true;
  }
  dock.root.classList.toggle("has-selection", !!deliverable);
  dock.root.classList.toggle("has-project", !!project && !deliverable);
  dock.root.classList.toggle("has-pending", !!dock.pendingKey);
  if (typeof updateToolsRunsOnBar === "function") updateToolsRunsOnBar();
  if (typeof renderProjectsRowDetail === "function") renderProjectsRowDetail();
  if (typeof window !== "undefined" && typeof window.aciesAiAssistant?.syncFromSelection === "function") {
    window.aciesAiAssistant.syncFromSelection({
      project: multiCount ? null : project || null,
      deliverable: multiCount ? null : deliverable || null,
    });
  }
}

if (typeof window !== "undefined") {
  window.getAciesSelectedContext = function getAciesSelectedContext() {
    const dock = industryCommandDock;
    if (!dock || dock.multi.length > 1) return { project: null, deliverable: null };
    return {
      project: dock.project || null,
      deliverable: dock.deliverable || null,
    };
  };
}

// Turning Sync ON downloads the default folders (discipline + Xrefs, minus Archive)
// immediately when no local copy exists yet, or starts a cancelable sync check when
// a local copy already exists. Turning Sync OFF checks for unuploaded local edits.
async function toggleCommandDockWorkLocally(enabled, target = null) {
  const dock = ensureCommandDock();
  const { project, deliverable } = target || dock;
  if (!project) return;
  dock.workLocallyInput.disabled = true;
  try {
    if (!(await setProjectWorkLocally(project, enabled))) {
      if (enabled && typeof startInitialProjectSyncDownload === "function") {
        await startInitialProjectSyncDownload(project, deliverable);
      } else {
        toast(WORK_LOCALLY_MISSING_COPY_MESSAGE, 6000);
        if (
          enabled &&
          typeof runLocalProjectManager === "function" &&
          typeof buildProjectsTabToolLaunchContext === "function"
        ) {
          void runLocalProjectManager(
            buildProjectsTabToolLaunchContext(project, deliverable)
          );
        }
      }
    } else {
      if (typeof renderProjectsPreservingExpandedDeliverables === "function") {
        renderProjectsPreservingExpandedDeliverables();
      }
      if (typeof runProjectSyncCheckActivity === "function") {
        void runProjectSyncCheckActivity(project, {
          deliverable,
          trigger: enabled ? "enable_local" : "disable_local",
        });
      }
    }
  } catch (error) {
    console.warn("Failed to change Sync:", error);
    toast(error?.message || "Unable to change Sync.");
  } finally {
    // The folder command's label depends on the mode, so rebuild the list too.
    renderCommandDockItems();
    updateCommandDockContext();
  }
}

// The "Target" group: projects until one is chosen, then that project's
// deliverables until one is chosen. Typing in the line searches it.
function buildCommandDockTargetGroup(deliverable, project) {
  if (deliverable) return null;
  if (project) {
    const items = getCommandDockProjectDeliverables(project).map((candidate) => {
      const state = getDeliverableRegisterState(candidate);
      const dateStr = getEffectiveDueStr(candidate);
      const dateLabel = dateStr ? `${humanDate(dateStr) || dateStr}` : "";
      const meta = [state.status || (state.kind === "done" ? "" : "no status"), dateLabel, state.kind === "late" ? state.stamp.text.toLowerCase() : state.sub]
        .filter(Boolean)
        .join(" · ");
      return {
        key: `deliverable:${candidate.id}`,
        kind: "deliverable",
        label: String(candidate?.name || "Deliverable"),
        search: `${candidate?.name || ""} ${meta}`,
        meta,
        railKind: state.kind,
        run: () => selectDeliverableForCommands(candidate, project, { expand: true }),
      };
    });
    return {
      key: "target",
      column: "left",
      label: `Deliverables · ${getProjectShortName(project)}`,
      items,
      limit: 12,
      empty: "No recent deliverables. Enable Show all deliverables in command line in Settings to see older entries.",
    };
  }
  const cutoff = new Date();
  cutoff.setHours(0, 0, 0, 0);
  cutoff.setDate(cutoff.getDate() - 30);
  const showAll =
    typeof userSettings !== "undefined" && userSettings.commandLineShowAllDeliverables === true;
  const items = (Array.isArray(db) ? db : []).map((candidate) => {
    const id = String(candidate?.id || "").trim();
    const name = String(candidate?.name || "").trim();
    const client = getProjectClientLabel(candidate);
    const count = countCommandDockProjectDeliverables(candidate, cutoff, showAll);
    return {
      key: `project:${id || name}`,
      kind: "project",
      label: name || id || "Project",
      prefix: id,
      search: `${id} ${name} ${client} ${candidate?.nick || ""}`,
      meta: [client, industryPlural(count, "deliverable")].filter(Boolean).join(" · "),
      run: () => selectProjectForCommands(candidate),
    };
  });
  return {
    key: "target",
    column: "left",
    label: "Projects",
    items,
    limit: 10,
    empty: "No projects yet.",
  };
}

// Every command, keyed so a pending action survives selection and re-renders.
function buildCommandDockGroups(
  deliverable,
  project,
  selected = deliverable ? [{ deliverable, project }] : []
) {
  const hasTarget = !!deliverable;
  const rerender = () => renderProjectsPreservingExpandedDeliverables();
  // With several rows selected only the commands marked `bulk` are offered;
  // they act on every selected deliverable (target.targets).
  const multi = selected.length > 1;
  const pinnedCount = selected.filter((entry) => isDeliverablePinned(entry.deliverable)).length;
  const setPinnedForTargets = async (targets, nextPinned) => {
    const snapshots =
      typeof snapshotDeliverableUndoState === "function"
        ? targets.map((entry) => ({
            deliverable: entry.deliverable,
            snapshot: snapshotDeliverableUndoState(entry.deliverable),
          }))
        : null;
    targets.forEach((entry) => setDeliverablePinnedState(entry.deliverable, nextPinned));
    rerender();
    const savePromise = save({ skipWorkItemSync: true });
    if (snapshots?.length && typeof pushProjectUndo === "function") {
      const verb = nextPinned ? "Pinned" : "Unpinned";
      const label =
        snapshots.length === 1
          ? `${verb} "${snapshots[0].deliverable?.name || "Deliverable"}".`
          : `${verb} ${industryPlural(snapshots.length, "deliverable")}.`;
      pushProjectUndo({
        label,
        undo: async () => {
          snapshots.forEach(({ deliverable: dlv, snapshot }) =>
            restoreDeliverableUndoState(dlv, snapshot)
          );
          rerender();
          await save({ skipWorkItemSync: true });
        },
      });
      if (typeof toast === "function") {
        toast(label, { actionLabel: "Undo", onAction: () => undoLastProjectAction() });
      }
    }
    await savePromise;
  };

  const statusItems = INDUSTRY_STATUS_OPTIONS.map((status) => ({
    key: `status:${status}`,
    label: status,
    kind: "status",
    bulk: true,
    checked: multi
      ? selected.every((entry) => hasStatus(entry.deliverable, status))
      : hasTarget && hasStatus(deliverable, status),
    run: async (target) => {
      const snapshots =
        typeof snapshotDeliverableUndoState === "function"
          ? target.targets.map((entry) => ({
              deliverable: entry.deliverable,
              snapshot: snapshotDeliverableUndoState(entry.deliverable),
            }))
          : null;
      target.targets.forEach((entry) => setSingleStatus(entry.deliverable, status));
      rerender();
      const savePromise = save({ skipWorkItemSync: true });
      if (snapshots?.length && typeof pushProjectUndo === "function") {
        const label =
          snapshots.length === 1
            ? `Set "${snapshots[0].deliverable?.name || "Deliverable"}" to ${status}.`
            : `Set ${industryPlural(snapshots.length, "deliverable")} to ${status}.`;
        pushProjectUndo({
          label,
          undo: async () => {
            snapshots.forEach(({ deliverable: dlv, snapshot }) =>
              restoreDeliverableUndoState(dlv, snapshot)
            );
            rerender();
            await save({ skipWorkItemSync: true });
          },
        });
        if (typeof toast === "function") {
          toast(label, { actionLabel: "Undo", onAction: () => undoLastProjectAction() });
        }
      }
      await savePromise;
    },
  }));

  const deliverableItems = [
    {
      key: "set-due-date",
      bulk: true,
      label: multi ? `Set due date (${selected.length})` : "Set due date",
      search: "set due date change deadline reschedule shift clear date",
      run: (target) => startSetDueDatePrompt(target.targets),
    },
    {
      key: "add-to-timesheet",
      label: "Add to Timesheet",
      search: "add to timesheet log time hours day",
      run: (target) => startTimesheetHoursPrompt(target.project, target.deliverable),
    },
    {
      key: "add-deliverable",
      scope: "project",
      label: "Add Deliverable",
      search: "add deliverable new create deliverable description deadline",
      run: (target, query) => {
        let initialDesc = "";
        if (query) {
          const m = query.match(/^(?:add\s+deliverable|add\s+dlv|add)\s+(.+)$/i);
          if (m && m[1].trim()) initialDesc = m[1].trim();
        }
        startAddDeliverablePrompt(target.project, initialDesc);
      },
    },
    {
      key: "rename-deliverable",
      label: "Rename deliverable",
      search: "rename deliverable edit title name",
      run: (target) => startRenameDeliverablePrompt(target.project, target.deliverable),
    },
    {
      key: "duplicate-deliverable",
      label: "Duplicate deliverable",
      search: "duplicate deliverable copy clone",
      run: (target) => duplicateDeliverableFromDock(target.project, target.deliverable),
    },
    multi
      ? {
          key: "pin",
          bulk: true,
          label: `Pin ${industryPlural(selected.length - pinnedCount, "deliverable")}`,
          search: "pin selected deliverables",
          hidden: pinnedCount === selected.length,
          run: (target) =>
            setPinnedForTargets(
              target.targets.filter((entry) => !isDeliverablePinned(entry.deliverable)),
              true
            ),
        }
      : {
          key: "pin",
          label: hasTarget && isDeliverablePinned(deliverable) ? "Unpin deliverable" : "Pin deliverable",
          run: (target) =>
            setPinnedForTargets(
              [{ deliverable: target.deliverable, project: target.project }],
              !isDeliverablePinned(target.deliverable)
            ),
        },
    {
      key: "unpin",
      bulk: true,
      label: `Unpin ${industryPlural(pinnedCount, "deliverable")}`,
      search: "unpin selected deliverables",
      hidden: !multi || pinnedCount === 0,
      run: (target) =>
        setPinnedForTargets(
          target.targets.filter((entry) => isDeliverablePinned(entry.deliverable)),
          false
        ),
    },
    {
      key: "notes",
      scope: "project",
      label: "Open project notes",
      search: "open project notes comment memo",
      run: (target) => openProjectNotesModal(target.project),
    },
    {
      key: "ask-ai-assistant",
      scope: "project",
      label: "Ask AI Assistant",
      search: "ask ai assistant claude codex antigravity chat agent",
      run: (target) => {
        window.aciesAiAssistant?.focusProject?.(
          target?.project?.id || "",
          { deliverableId: target?.deliverable?.id || "", deliverableName: target?.deliverable?.name || "" }
        );
      },
    },
    {
      key: "folder",
      scope: "project",
      label: project && isProjectWorkLocally(project) ? "Open local project folder" : "Open project folder",
      hidden: !!project && !getProjectActionFolderPath(project),
      run: async (target) => {
        if (isProjectWorkLocally(target.project)) {
          await openProjectDirectory(target.project, "local");
          return;
        }
        if (!target.project?.path) {
          toast("This project has no folder path.");
          return;
        }
        if (!window.pywebview?.api?.open_path) {
          toast("Open path is unavailable.");
          return;
        }
        try {
          const result = await window.pywebview.api.open_path(convertPath(target.project.path));
          if (result?.status && result.status !== "success") {
            throw new Error(result.message || "Unable to open folder.");
          }
          toast("Opening folder...");
        } catch (error) {
          toast(error?.message || "Failed to open path.");
        }
      },
    },
    {
      key: "sync-settings",
      scope: "project",
      label: "Sync settings & folders",
      run: async (target) => {
        if (!target.project) return;
        if (typeof openProjectSyncDialog === "function") {
          await openProjectSyncDialog(target.project, {
            deliverable: target.deliverable || null,
            initialView: "folders",
          });
        }
      },
    },
    {
      key: "edit-project",
      scope: "project",
      label: "Edit project",
      run: (target) => {
        const index = Array.isArray(db) ? db.indexOf(target.project) : -1;
        if (index >= 0) openEdit(index);
      },
    },
    {
      key: "delete",
      label: "Delete deliverable",
      danger: true,
      run: (target) => removeDeliverable(target.project, target.deliverable),
    },
  ];

  const toolEntries = getDeliverableToolMenuEntries();
  const hotkeys = getCommandHotkeyEntries().map((entry) => ({
    ...entry,
    key: `hotkey:${entry.number}`,
    search: `${entry.number} ${entry.label}`,
    hintKey: `${entry.number} ↵`,
    shortcut: entry.number,
  }));
  const quickActions = DELIVERABLE_QUICK_ACCESS_ACTIONS.map((action, index) => ({
    key: `quick:${action.id}`,
    label: getDeliverableQuickAccessActionLabel(action),
    hintKey: index === 0 ? "Ctrl ⏎" : "",
    shortcut: index === 0 ? "Enter" : "",
    run: (target) => action.run(target.project, target.deliverable),
  }));
  const allTools = toolEntries.flatMap((entry) => {
    const item = {
      category: entry.category,
      key: `tool:${entry.id}`,
      label: entry.menuLabel || entry.label,
      tag: true,
      scope: entry.scope,
      run: (target) =>
        launchSharedToolCard(
          entry.id,
          buildProjectsTabToolLaunchContext(target.project, target.deliverable)
        ),
    };
    if (entry.id !== "toolPublishDwgs") return [item];
    return [
      item,
      {
        key: "tool:toolPublishPartial",
        label: "Partial Print",
        search: "partial print publish selected sheets",
        tag: true,
        run: (target) =>
          launchSharedToolCard("toolPublishDwgs", {
            ...buildProjectsTabToolLaunchContext(target.project, target.deliverable),
            publishMode: "partial",
          }),
      },
    ];
  });

  const targetGroup = buildCommandDockTargetGroup(deliverable, project);
  const projectSearchGroup = project ? buildCommandDockTargetGroup(null, null) : null;
  if (projectSearchGroup) {
    projectSearchGroup.key = "project-search";
    projectSearchGroup.items = projectSearchGroup.items.map(item => ({ ...item, searchOnly: true }));
  }
  if (multi) {
    return [
      { key: "status", column: "left", label: `Status · ${selected.length} selected`, items: statusItems },
      {
        key: "deliverable",
        column: "left",
        label: `Deliverables · ${selected.length} selected`,
        items: deliverableItems.filter((item) => item.bulk),
      },
    ];
  }
  return [
    ...(targetGroup ? [targetGroup] : []),
    ...(projectSearchGroup ? [projectSearchGroup] : []),
    { key: "status", column: "left", label: "Status", items: statusItems },
    { key: "project", column: "left", label: "Project actions", items: deliverableItems.filter(item => item.scope === "project" && item.key !== "ask-ai-assistant") },
    { key: "deliverable", column: "left", label: "Deliverable", items: deliverableItems.filter(item => item.scope !== "project") },
    { key: "hotkeys", column: "right", label: "Hotkeys", items: hotkeys, empty: "Assign numbers in Settings → Hotkeys." },
    { key: "quick-access", column: "right", label: "Quick access", items: quickActions },
    { key: "tools-all", column: "right", label: "Tools", items: allTools.filter(item => item.category !== "ai-review"), tags: true },
    { key: "ai-review", column: "right", label: "AI review", items: [
      ...allTools.filter(item => item.category === "ai-review"),
      ...deliverableItems.filter(item => item.key === "ask-ai-assistant"),
    ], tags: true },
  ];
}

function findDeliverableElement(deliverable) {
  const id = String(deliverable?.id || "").trim();
  if (!id) return null;
  const selector = `[data-deliverable-id="${CSS.escape(id)}"]`;
  return (
    document.querySelector(`#projectsCardView ${selector}`) ||
    document.querySelector(`#tbody ${selector}`)
  );
}

function renderCommandDockItems() {
  const dock = industryCommandDock;
  dock.view = "overview";
  dock.columns.scrollTop = 0;
  dock.dirty = false;
  const groups = buildCommandDockGroups(dock.deliverable, dock.project, getCommandDockTargets());
  // Keep the last five project IDs in memory, without changing register order or project data.
  const projectId = String(dock.project?.id || "").trim();
  if (projectId && dock.multi.length < 2) {
    dock.recentProjectIds = [projectId, ...dock.recentProjectIds.filter(id => id !== projectId)].slice(0, 5);
  }
  const hotkeys = groups.find(group => group.key === "hotkeys")?.items || [];
  const featuredTools = ["toolCleanDrawings", "toolPublishDwgs", "toolOpenCadFiles", "toolTitleblock", "toolPublishPartial"];
  dock.left.innerHTML = "";
  dock.right.innerHTML = "";
  dock.items = [];
  dock.sections = [];
  dock.itemByNode = new WeakMap();
  dock.activeIndex = -1;

  const leftFrag = document.createDocumentFragment();
  const rightFrag = document.createDocumentFragment();

  groups.forEach((group) => {
    const hostFrag = group.column === "left" ? leftFrag : rightFrag;
    const section = el("div", { className: `cmd-group cmd-group--${group.key}` });
    const heading = el("button", { type: "button", className: "reg-kick cmd-group-label" }, [
      el("span", { textContent: group.label }), commandShelfIcon("right", 14),
    ]);
    heading.addEventListener("click", () => showCommandShelf(group.key));
    section.appendChild(heading);
    const list = el("div", { className: `cmd-list${group.tags ? " cmd-list--tags" : ""}` });
    const available = group.items.filter(item => !item.hidden);
    let recent = false;
    if (group.key === "target" && !dock.project && dock.recentProjectIds.length) {
      const rank = item => (dock.recentProjectIds.indexOf(item.prefix) + 1) || 6;
      available.sort((a, b) => rank(a) - rank(b));
      recent = available.length > 0 && available.slice(0, 5).every(item => rank(item) <= 5);
    }
    if (group.key === "tools-all") {
      const rank = item => (featuredTools.indexOf(item.key.slice(5)) + 1) || featuredTools.length + 1;
      available.sort((a, b) => rank(a) - rank(b));
    }
    available.forEach((item, position) => {
      const isTarget = item.kind === "project" || item.kind === "deliverable";
      const node = el("button", {
        type: "button",
        className: `cmd-item${item.tag ? " cmd-item--tag" : ""}${item.danger ? " is-danger" : ""}${
          item.kind === "status" ? " cmd-item--status" : ""
        }${isTarget ? ` cmd-item--target cmd-item--${item.kind}` : ""}${item.checked ? " is-checked" : ""}`,
      });
      node.setAttribute("role", "menuitem");
      node.dataset.commandKey = item.key;
      node.title = [item.label, item.meta].filter(Boolean).join(" · ");
      if (!isTarget && item.kind !== "status") node.appendChild(commandShelfIcon(item.value || item.key));
      if (item.kind === "status") {
        node.appendChild(el("span", { className: "cmd-radio", "aria-hidden": "true" }));
      }
      if (item.kind === "deliverable") {
        node.appendChild(el("span", { className: `reg-rail reg-rail--${getRailForKind(item.railKind)} cmd-item-rail` }));
      }
      if (item.prefix) {
        node.appendChild(el("span", { className: "reg-kick cmd-item-prefix", textContent: item.prefix }));
      }
      node.appendChild(el("span", { className: "cmd-item-label", textContent: item.label }));
      if (item.meta) {
        node.appendChild(el("span", { className: "cmd-item-meta", textContent: item.meta }));
      }
      const shortcut = item.hintKey || hotkeys.find(binding => binding.value === item.key)?.number;
      if (shortcut) {
        node.appendChild(el("span", { className: "reg-kick cmd-key-hint", textContent: shortcut }));
      }
      list.appendChild(node);
      const onShelf = position < 5 || group.key === "status";
      const entry = { ...item, node, group: group.key, section, onShelf, _itemIndex: dock.items.length };
      dock.items.push(entry);
      dock.itemByNode.set(node, entry);
    });
    section.appendChild(list);
    const more = el("div", { className: "cmd-more reg-kick" });
    more.hidden = true;
    section.appendChild(more);
    const hasEmptyNote = !group.items.length && Boolean(group.empty);
    if (hasEmptyNote) {
      section.appendChild(el("div", { className: "cmd-empty", textContent: group.empty }));
    }
    dock.sections.push({ key: group.key, section, heading, recent, limit: group.limit || 0, more, hasEmptyNote });
    hostFrag.appendChild(section);
  });
  dock.left.appendChild(leftFrag);
  dock.right.appendChild(rightFrag);
  filterCommandDock();
}

function getRailForKind(kind) {
  if (kind === "late") return "hatch";
  if (kind === "nostatus") return "dashed";
  if (kind === "done") return "muted";
  return "accent";
}

// Commands default to requiring a deliverable; project commands opt in to
// running with just a project. Both support choosing the command first.
function runCommandDockItem(item) {
  const dock = industryCommandDock;
  if (!item) return;
  dock.cancelToolSearch?.();
  if (item.kind === "project" || item.kind === "deliverable") {
    dock.input.value = "";
    item.run?.();
    if (typeof onCommandDockTargetPicked === "function") onCommandDockTargetPicked();
    return;
  }
  const needsProject = item.scope === "project";
  if (needsProject ? !dock.project : !dock.deliverable) {
    dock.pendingKey = item.key;
    dock.pendingLabel = item.label;
    // A command chosen in a single category still needs the target picker.
    dock.view = "overview";
    dock.columns.scrollTop = 0;
    dock.input.value = "";
    filterCommandDock();
    updateCommandDockContext();
    toast(`${item.label} — now select a ${needsProject ? "project" : "deliverable"}.`);
    return;
  }
  const target = {
    deliverable: dock.deliverable,
    project: dock.project,
    targets: getCommandDockTargets(),
  };
  // A "#" query is a target search, never argument text for the command.
  const parsed = parseCommandDockQuery(dock.input.value);
  const query = parsed.targetMode ? "" : dock.input.value.trim();
  dock.pendingKey = null;
  dock.pendingLabel = "";
  dock.input.value = "";
  filterCommandDock();
  updateCommandDockContext();
  try {
    const result = item.run?.(target, query);
    if (result && typeof result.catch === "function") {
      result.catch((error) => {
        console.warn("Command failed:", error);
        toast(error?.message || "Command failed.");
      });
    }
  } finally {
    if (!industryActivePrompt) {
      setCommandDockExpanded(false);
      dock.input.blur();
    }
  }
}

function getVisibleCommandDockItems() {
  return industryCommandDock.items.filter((item) => !item.node.hidden);
}

function setCommandDockActive(index) {
  const dock = industryCommandDock;
  dock.cancelToolSearch?.();
  if (dock.activeIndex >= 0 && dock.items[dock.activeIndex]?.node) {
    dock.items[dock.activeIndex].node.classList.remove("is-active");
  }
  dock.activeIndex = -1;
  const item = dock.items[index];
  if (!item || item.node.hidden) {
    updateCommandDockSmartHint();
    return;
  }
  item.node.classList.add("is-active");
  dock.activeIndex = index;
  if (dock.expanded) item.node.scrollIntoView?.({ block: "nearest" });
  updateCommandDockSmartHint();
}

function moveCommandDockActive(step) {
  const dock = industryCommandDock;
  const visible = getVisibleCommandDockItems();
  if (!visible.length) return;
  const currentVisibleIndex = visible.findIndex((item) => item === dock.items[dock.activeIndex]);
  let nextVisible = currentVisibleIndex + step;
  if (nextVisible < 0) nextVisible = visible.length - 1;
  if (nextVisible >= visible.length) nextVisible = 0;
  setCommandDockActive(dock.items.indexOf(visible[nextVisible]));
}

function moveCommandDockSpatial(direction) {
  const dock = industryCommandDock;
  const visible = getVisibleCommandDockItems();
  if (!visible.length) return;

  const currentIndex = visible.findIndex((item) => item === dock.items[dock.activeIndex]);
  if (currentIndex < 0) {
    const target = (direction === "left" || direction === "up") ? visible.length - 1 : 0;
    setCommandDockActive(dock.items.indexOf(visible[target]));
    return;
  }

  const current = visible[currentIndex];
  const cRect = current?.node?.getBoundingClientRect?.() || { left: 0, right: 0, top: 0, bottom: 0, width: 0, height: 0 };
  const hasDimensions = cRect.width > 0 && cRect.height > 0;

  if (!hasDimensions) {
    const step = (direction === "right" || direction === "down") ? 1 : -1;
    moveCommandDockActive(step);
    return;
  }

  const cCenter = {
    x: cRect.left + cRect.width / 2,
    y: cRect.top + cRect.height / 2,
  };

  let best = null;
  let bestScore = Infinity;

  visible.forEach((candidate) => {
    if (candidate === current) return;
    const r = candidate.node?.getBoundingClientRect?.();
    if (!r || r.width <= 0 || r.height <= 0) return;
    const center = { x: r.left + r.width / 2, y: r.top + r.height / 2 };

    if (direction === "right") {
      if (center.x <= cCenter.x + 4 && r.left < cRect.left + 8) return;
      const dx = Math.max(0, r.left - cRect.right);
      const dy = Math.abs(center.y - cCenter.y);
      const isSameRow = r.bottom > cRect.top + 4 && r.top < cRect.bottom - 4;
      const score = isSameRow ? (dx + dy * 0.2) : (dx + dy * 2.5 + (center.y > cCenter.y ? 0 : 40));
      if (score < bestScore) {
        bestScore = score;
        best = candidate;
      }
    } else if (direction === "left") {
      if (center.x >= cCenter.x - 4 && r.right > cRect.right - 8) return;
      const dx = Math.max(0, cRect.left - r.right);
      const dy = Math.abs(center.y - cCenter.y);
      const isSameRow = r.bottom > cRect.top + 4 && r.top < cRect.bottom - 4;
      const score = isSameRow ? (dx + dy * 0.2) : (dx + dy * 2.5 + (center.y < cCenter.y ? 0 : 40));
      if (score < bestScore) {
        bestScore = score;
        best = candidate;
      }
    } else if (direction === "down") {
      if (center.y <= cCenter.y + 4 && r.top < cRect.top + 8) return;
      const dy = Math.max(0, r.top - cRect.bottom);
      const dx = Math.abs(center.x - cCenter.x);
      const isSameCol = r.right > cRect.left + 4 && r.left < cRect.right - 4;
      const score = isSameCol ? (dy + dx * 0.2) : (dy + dx * 2);
      if (score < bestScore) {
        bestScore = score;
        best = candidate;
      }
    } else if (direction === "up") {
      if (center.y >= cCenter.y - 4 && r.bottom > cRect.bottom - 8) return;
      const dy = Math.max(0, cRect.top - r.bottom);
      const dx = Math.abs(center.x - cCenter.x);
      const isSameCol = r.right > cRect.left + 4 && r.left < cRect.right - 4;
      const score = isSameCol ? (dy + dx * 0.2) : (dy + dx * 2);
      if (score < bestScore) {
        bestScore = score;
        best = candidate;
      }
    }
  });

  if (best) {
    setCommandDockActive(dock.items.indexOf(best));
  } else {
    if (direction === "right") {
      let wrapTarget = null;
      let minX = Infinity;
      visible.forEach((candidate) => {
        const r = candidate.node?.getBoundingClientRect?.();
        if (r && r.left < minX) {
          minX = r.left;
          wrapTarget = candidate;
        }
      });
      setCommandDockActive(dock.items.indexOf(wrapTarget || visible[(currentIndex + 1) % visible.length]));
    } else if (direction === "left") {
      let wrapTarget = null;
      let maxX = -Infinity;
      visible.forEach((candidate) => {
        const r = candidate.node?.getBoundingClientRect?.();
        if (r && r.right > maxX) {
          maxX = r.right;
          wrapTarget = candidate;
        }
      });
      setCommandDockActive(dock.items.indexOf(wrapTarget || visible[(currentIndex - 1 + visible.length) % visible.length]));
    } else if (direction === "down") {
      moveCommandDockActive(1);
    } else if (direction === "up") {
      moveCommandDockActive(-1);
    }
  }
}

// The line searches commands by default; a leading "#" switches it to
// searching targets (projects, then the chosen project's deliverables).
function parseCommandDockQuery(rawValue) {
  const trimmed = String(rawValue || "").trim();
  const targetMode = trimmed.startsWith("#");
  const query = (targetMode ? trimmed.slice(1) : trimmed).trim().toLowerCase();
  const rawTokens = [];
  const tokenPattern = /"([^"]*)(?:"|$)|([^\s",;]+)/g;
  let match;
  while ((match = tokenPattern.exec(query)) !== null) {
    const isQuoted = match[1] !== undefined;
    const text = (isQuoted ? match[1] : match[2]).replace(/\s+/g, " ").trim();
    if (text) rawTokens.push({ text, isQuoted });
  }
  const nonConnectors = rawTokens.filter(
    (entry) =>
      entry.isQuoted ||
      !(entry.text === "and" || entry.text === "&" || entry.text === "+")
  );
  const tokens = (nonConnectors.length ? nonConnectors : rawTokens).map(
    (entry) => entry.text
  );
  return { targetMode, query, tokens };
}

function isCommandDockTargetItem(item) {
  return item.kind === "project" || item.kind === "deliverable";
}

function commandDockWithinOneEdit(left, right) {
  if (Math.abs(left.length - right.length) > 1) return false;
  let index = 0;
  while (index < Math.min(left.length, right.length) && left[index] === right[index]) index++;
  if (index === Math.min(left.length, right.length)) return true;
  if (left.length < right.length) return left.slice(index) === right.slice(index + 1);
  if (left.length > right.length) return left.slice(index + 1) === right.slice(index);
  return left.slice(index + 1) === right.slice(index + 1) || (
    left[index] === right[index + 1] && left[index + 1] === right[index] &&
    left.slice(index + 2) === right.slice(index + 2)
  );
}

const COMMAND_DOCK_STOPWORDS = new Set([
  "a", "an", "the", "i", "me", "my", "we", "our", "you", "your",
  "want", "need", "would", "like", "try", "trying", "help", "please", "just",
  "how", "do", "does", "did", "can", "could", "should", "will",
  "to", "for", "of", "in", "on", "at", "by", "from", "with", "into", "about",
  "this", "that", "these", "those", "some", "any", "all", "it", "them",
  "is", "are", "am", "be", "been", "being", "get", "go", "use", "run",
  "make", "let", "lets", "out", "up", "there", "here", "one", "across", "their",
]);

const COMMAND_DOCK_LEMMAS = Object.freeze({
  frozen: "freeze",
  freezing: "freeze",
  freezes: "freeze",
  unfrozen: "unfreeze",
  unfreezing: "unfreeze",
  unfreezes: "unfreeze",
  hidden: "hide",
  hiding: "hide",
  hides: "hide",
  unhiding: "unhide",
  unhidden: "unhide",
  moving: "move",
  moved: "move",
  sizing: "size",
  sized: "size",
  saving: "save",
  saved: "save",
  using: "use",
  used: "use",
  closing: "close",
  closed: "close",
  dwgs: "dwg",
  pdfs: "pdf",
  xrefs: "xref",
  rfis: "rfi",
  tb: "titleblock",
  tblock: "titleblock",
  pcc: "plancheck",
  vd: "voltagedrop",
  dlv: "deliverable",
  dlvs: "deliverable",
  ts: "timesheet",
  bgd: "background",
  bgds: "background",
  elec: "electrical",
  mech: "mechanical",
  plumb: "plumbing",
  hrs: "hour",
  hr: "hour",
  hours: "hour",
  sent: "send",
  copies: "copy",
  copying: "copy",
  copied: "copy",
  modifying: "modify",
  modified: "modify",
  directories: "directory",
  entries: "entry",
});

// Intent metadata for natural-language smart search on the project action bar.
// Tool descriptions inherit from INDUSTRY_TOOL_CAPTIONS unless overridden here.
const COMMAND_DOCK_INTENTS = Object.freeze({
  "tool:toolManageLayers": {
    phrases: [
      "freeze layer", "thaw layer", "unfreeze layer", "delete layer", "remove layer",
      "erase layer", "purge layer", "hide layer", "unhide layer", "show layer",
      "turn off layer", "turn on layer", "switch off layer", "switch on layer",
      "layer off", "layer on", "layer state", "manage layer", "modify layer",
      "batch layer", "fix xref", "repair xref", "repath xref", "remap xref",
      "broken xref", "missing xref", "xref path", "external reference",
    ],
    keywords:
      "freeze thaw unfreeze layer layers xref xrefs repath remap repair fix broken missing external reference hide unhide show turn switch off on purge erase delete modify manage batch ceiling grid furniture background dwg cad",
  },
  "tool:toolPublishDwgs": {
    phrases: [
      "plot pdf", "print pdf", "make pdf", "create pdf", "export pdf", "one pdf",
      "combine pdf", "combine layout", "plot layout", "print layout", "plot drawing",
      "print drawing", "plot set", "print set", "full set", "batch plot",
      "batch print", "sheet set", "issue set", "pdf set", "publish pdf",
    ],
    keywords:
      "publish plot print pdf export combine layout layouts bluebeam full set sheets batch issue drawing dwg",
  },
  "tool:toolPublishPartial": {
    description: "Plots only selected sheets or layouts to PDF instead of the full drawing set.",
    phrases: [
      "partial print", "partial plot", "partial pdf", "selected sheet",
      "specific sheet", "single sheet", "one sheet", "few sheet", "individual sheet",
      "subset sheet", "selected layout", "print selected", "plot selected",
    ],
    keywords:
      "partial print plot pdf selected specific single few individual subset sheet sheets layout layouts",
  },
  "tool:toolCleanDrawings": {
    phrases: [
      "clean drawing", "clean cad", "clean dwg", "cad release", "send cad",
      "export cad", "release cad", "release dwg", "purge dwg", "purge drawing",
      "audit dwg", "check titleblock", "clean copy", "send out cad",
    ],
    keywords:
      "clean cad dwg purge audit release export send consultant contractor titleblock copy drawing",
  },
  "tool:toolCleanXrefs": {
    phrases: [
      "new background", "arch background", "architectural background",
      "update background", "swap background", "replace background",
      "incoming arch", "clean xref", "replace xref", "update xref",
      "prep background", "prepare background", "old xref",
    ],
    keywords:
      "background backgrounds bgd arch architectural architect incoming newest xref xrefs clean swap replace update prep prepare",
  },
  "tool:toolOpenCadFiles": {
    phrases: [
      "open sheet", "open cad", "open dwg", "open drawing", "launch autocad",
      "open autocad", "edit dwg", "edit cad", "open plan",
    ],
    keywords: "open sheet sheets cad dwg autocad drawing drawings plan plans edit launch",
  },
  "tool:toolTitleblock": {
    phrases: [
      "open titleblock", "open title block", "open border",
      "title block", "titleblock", "update titleblock", "edit titleblock",
      "issue date", "sheet date", "sheet title", "revision date",
      "update border", "stamp sheet", "sheet info", "change titleblock",
    ],
    keywords:
      "open titleblock title block tb border stamp date issue revision attribute attributes sheet info field fields",
  },
  "tool:toolOpenServerFolder": {
    phrases: [
      "open server", "open server folder", "open server project folder",
      "open server directory", "server folder", "server project folder",
      "server directory", "network folder", "network drive", "shared drive",
    ],
    keywords: "open server project folder directory explorer network shared drive remote path windows",
  },
  "tool:toolStartProject": {
    phrases: [
      "start project", "new project", "setup project", "set up project", "new project setup",
      "initialize project", "copy template", "create folder", "project template",
      "seed drawing", "bootstrap project", "setup electrical",
    ],
    keywords:
      "start setup initialize init bootstrap template templates folder folders panel workbook seed new electrical project",
  },
  "tool:toolCopyProjectLocally": {
    phrases: [
      "work locally", "copy locally", "local copy", "sync local", "offline copy",
      "download project", "sync server", "push local", "pull server", "sync both",
    ],
    keywords: "local locally copy sync offline download upload push pull server mirror",
  },
  "tool:toolBackupDrawings": {
    phrases: [
      "save backup", "backup drawing", "back up drawing", "archive project",
      "archive drawing", "save snapshot", "create backup", "backup folder",
      "restore point", "dated archive",
    ],
    keywords: "backup archive snapshot save copy dated preserve restore folder",
  },
  "tool:toolWireSizer": {
    phrases: [
      "wire size", "size wire", "conductor size", "size conductor",
      "voltage drop", "conduit fill", "cable size", "feeder size",
      "branch circuit", "calculate voltage", "check voltage", "size feeder",
    ],
    keywords:
      "wire conductor cable size sizing voltage drop voltagedrop vd conduit fill ampacity awg kcmil nec feeder circuit breaker calc calculate",
  },
  "tool:toolSubmittal": {
    phrases: [
      "review submittal", "check submittal", "submittal markup", "shop drawing",
      "cut sheet", "lighting package", "fixture submittal", "gear submittal",
      "controls submittal", "contractor package", "propose markup",
    ],
    keywords:
      "submittal review markup shop drawing cut sheet fixture lighting controls gear package pdf bluebeam contractor",
  },
  "tool:toolRFI": {
    phrases: [
      "draft rfi", "answer rfi", "respond rfi", "rfi response",
      "contractor question", "request for information", "answer question",
    ],
    keywords: "rfi request information contractor question answer respond response draft",
  },
  "tool:toolCreateNarrativeTemplate": {
    phrases: [
      "revision narrative", "delta narrative", "change narrative", "sheet change",
      "compare drawing", "compare sheet", "bulletin narrative", "draft narrative",
      "word narrative", "summarize change",
    ],
    keywords:
      "narrative revision delta change changes compare previous bulletin addendum word template",
  },
  "tool:toolCreatePlanCheckTemplate": {
    phrases: [
      "plan check", "plancheck", "permit comment", "city comment",
      "plan check comment", "response letter", "comment response",
      "draft response", "correction response", "permit correction",
    ],
    keywords:
      "plan check plancheck pcc permit city jurisdiction comment comments correction corrections response letter word template",
  },
  "quick:openLatestPdf": {
    description: "Opens the most recently issued PDF plan set for the active discipline.",
    phrases: [
      "latest pdf", "open pdf", "current set", "electrical set", "mechanical set",
      "plumbing set", "latest set", "latest plan", "issued pdf", "view plan",
    ],
    keywords: "open latest current pdf set plan plans issued electrical mechanical plumbing view",
  },
  "quick:openLatestArchSet": {
    description: "Opens the latest architectural background PDF set from the project's Arch folder.",
    phrases: [
      "latest arch", "arch set", "arch pdf", "architectural set",
      "architectural plan", "architect drawing", "open arch", "view arch",
      "background pdf",
    ],
    keywords: "open latest arch architectural architect pdf set plan plans background view",
  },
  "set-due-date": {
    description: "Sets, shifts, or clears the due date on the selected deliverable(s).",
    phrases: [
      "due date", "change date", "change deadline", "set deadline",
      "push back", "move date", "clear date", "update due", "reschedule deliverable",
    ],
    keywords: "due date deadline reschedule shift postpone delay move clear schedule",
  },
  "add-to-timesheet": {
    description: "Logs hours for this project and deliverable on your timesheet.",
    phrases: [
      "log time", "log hour", "add hour", "enter time", "enter hour",
      "record time", "record hour", "add timesheet", "time entry",
    ],
    keywords: "timesheet time hour hours log enter record billable day week ts",
  },
  "add-deliverable": {
    description: "Creates a new deliverable with description and optional due date on this project.",
    phrases: [
      "add deliverable", "new deliverable", "create deliverable",
      "new milestone", "add milestone", "new submission",
    ],
    keywords: "add new create deliverable dlv milestone task submission",
  },
  "rename-deliverable": {
    description: "Renames the selected deliverable.",
    phrases: ["rename deliverable", "change name", "edit name", "edit title", "retitle deliverable"],
    keywords: "rename title name edit change retitle",
  },
  "duplicate-deliverable": {
    description: "Creates a copy of the selected deliverable.",
    phrases: ["duplicate deliverable", "copy deliverable", "clone deliverable"],
    keywords: "duplicate copy clone repeat",
  },
  pin: {
    description: "Pins or unpins the selected deliverable so it stays at the top.",
    phrases: ["pin deliverable", "unpin deliverable", "star deliverable", "bookmark deliverable"],
    keywords: "pin unpin star favorite bookmark highlight priority top",
  },
  unpin: {
    description: "Unpins the selected deliverables.",
    phrases: ["unpin deliverable", "remove pin", "unstar deliverable"],
    keywords: "unpin unstar remove bookmark",
  },
  notes: {
    description: "Opens the project's notes and scratchpad page.",
    phrases: ["project note", "open note", "open scratchpad", "project memo", "project page", "project wiki"],
    keywords: "note notes scratchpad memo page wiki doc documentation",
  },
  "ask-ai-assistant": {
    description: "Opens the AI Assistant focused on this project and deliverable.",
    phrases: ["ask ai", "ai assistant", "chat ai", "open chat", "ask claude", "ask codex", "ask antigravity"],
    keywords: "ask ai assistant chat agent claude codex antigravity copilot prompt",
  },
  folder: {
    description: "Opens the project folder in Windows File Explorer.",
    phrases: [
      "open folder", "project folder", "file explorer", "show explorer",
      "browse file", "open directory", "local folder",
    ],
    keywords: "open folder directory explorer files browse path windows",
  },
  "edit-project": {
    description: "Edits the project's name, number, nickname, path, and metadata.",
    phrases: ["edit project", "project setting", "project info", "change project", "update project", "project path"],
    keywords: "edit project settings info metadata path rename number nickname",
  },
  delete: {
    description: "Permanently removes the selected deliverable from the project.",
    phrases: ["delete deliverable", "remove deliverable", "trash deliverable"],
    keywords: "delete remove trash erase deliverable",
  },
  "status:In progress": {
    description: "Sets deliverable status to In progress.",
    phrases: ["in progress", "mark in progress", "start working"],
    keywords: "in progress working active started wip ongoing",
  },
  "status:Waiting": {
    description: "Sets deliverable status to Waiting.",
    phrases: ["mark waiting", "waiting on", "awaiting info"],
    keywords: "waiting blocked awaiting pending info client architect",
  },
  "status:Pending Review": {
    description: "Sets deliverable status to Pending Review.",
    phrases: ["pending review", "ready for review", "needs qc", "needs qa"],
    keywords: "pending review qa qc check backcheck internal review",
  },
  "status:On hold": {
    description: "Sets deliverable status to On hold.",
    phrases: ["on hold", "put on hold", "pause deliverable"],
    keywords: "on hold paused hold stopped deferred shelved",
  },
  "status:Complete": {
    description: "Sets deliverable status to Complete.",
    phrases: ["mark complete", "mark done", "all done"],
    keywords: "complete completed done finished closed wrap",
  },
  "status:Completed (by others)": {
    description: "Sets deliverable status to Completed (by others).",
    phrases: ["completed by others", "done by others"],
    keywords: "completed others someone else done",
  },
  "status:Delivered": {
    description: "Sets deliverable status to Delivered.",
    phrases: ["mark delivered", "sent to client", "issued to client"],
    keywords: "delivered sent issued submitted transmitted out",
  },
});

function normalizeCommandQueryText(text) {
  return String(text || "")
    .toLowerCase()
    .replace(/\bx[\s-]+refs?\b/g, "xref")
    .replace(/\btitle[\s-]+blocks?\b/g, "titleblock")
    .replace(/\bplan[\s-]+checks?\b/g, "plancheck")
    .replace(/\bvoltage[\s-]+drops?\b/g, "voltagedrop")
    .replace(/\bback[\s-]+ups?\b/g, "backup")
    .replace(/\bset[\s-]+ups?\b/g, "setup");
}

function stemCommandToken(rawToken) {
  let token = String(rawToken || "").toLowerCase().replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
  if (!token) return "";
  if (COMMAND_DOCK_LEMMAS[token]) token = COMMAND_DOCK_LEMMAS[token];
  if (token.length > 4 && token.endsWith("ies")) {
    token = token.slice(0, -3) + "y";
  } else if (token.length > 5 && token.endsWith("ing")) {
    token = token.slice(0, -3);
    if (token.length >= 3 && token[token.length - 1] === token[token.length - 2] && /[bcdfgklmnprstz]$/.test(token)) {
      token = token.slice(0, -1);
    }
  } else if (token.length > 4 && token.endsWith("ied")) {
    token = token.slice(0, -3) + "y";
  } else if (token.length > 4 && token.endsWith("ed")) {
    token = token.slice(0, -2);
    if (token.length >= 3 && token[token.length - 1] === token[token.length - 2] && /[bcdfgklmnprstz]$/.test(token)) {
      token = token.slice(0, -1);
    }
  } else if (token.length > 4 && /(?:ches|shes|xes|zes|ses)$/.test(token)) {
    token = token.slice(0, -2);
  } else if (token.length > 3 && token.endsWith("s") && !/(?:ss|us|is)$/.test(token)) {
    token = token.slice(0, -1);
  }
  if (COMMAND_DOCK_LEMMAS[token]) token = COMMAND_DOCK_LEMMAS[token];
  if (token.length > 4 && token.endsWith("e") && !/[aeiou]e$/.test(token)) {
    token = token.slice(0, -1);
  }
  return token;
}

function tokenizeCommandForSmartSearch(text) {
  const normalized = normalizeCommandQueryText(text);
  const words = normalized.match(/[\p{L}\p{N}]+/gu) || [];
  const rawStems = [];
  const contentStems = [];
  for (const word of words) {
    const stem = stemCommandToken(word);
    if (!stem) continue;
    rawStems.push(stem);
    if (!COMMAND_DOCK_STOPWORDS.has(word) && !COMMAND_DOCK_STOPWORDS.has(stem)) {
      contentStems.push(stem);
    }
  }
  return { words, rawStems, contentStems };
}

function getCommandDockItemDescription(item) {
  if (!item) return "";
  const intent = COMMAND_DOCK_INTENTS[item.key];
  if (intent?.description) return intent.description;
  if (String(item.key || "").startsWith("tool:")) {
    const id = item.key.slice("tool:".length);
    if (typeof INDUSTRY_TOOL_CAPTIONS !== "undefined" && INDUSTRY_TOOL_CAPTIONS[id]) {
      return INDUSTRY_TOOL_CAPTIONS[id];
    }
  }
  return "";
}

function buildCommandDockIntentProfile(item) {
  if (item._intentProfile) return item._intentProfile;
  const intent = COMMAND_DOCK_INTENTS[item.key] || null;
  const description = getCommandDockItemDescription(item);
  const labelText = String(item.label || "");
  const searchText = String(item.search || "");
  const vocabSource = [labelText, searchText, description, intent?.keywords || ""].filter(Boolean).join(" ");
  const { contentStems: vocabContent } = tokenizeCommandForSmartSearch(vocabSource);
  const vocabSet = new Set(vocabContent);
  const phrases = (intent?.phrases || [])
    .map((phrase) => tokenizeCommandForSmartSearch(phrase).rawStems)
    .filter((stems) => stems.length > 0);
  phrases.forEach((stems) => stems.forEach((s) => {
    if (!COMMAND_DOCK_STOPWORDS.has(s)) vocabSet.add(s);
  }));
  item._intentProfile = {
    description,
    vocabSet,
    vocabList: Array.from(vocabSet),
    phrases,
  };
  return item._intentProfile;
}

function buildCommandDockStemDocFreq(items) {
  const docFreq = new Map();
  for (const item of items) {
    if (isCommandDockTargetItem(item)) continue;
    const profile = buildCommandDockIntentProfile(item);
    for (const stem of profile.vocabSet) {
      docFreq.set(stem, (docFreq.get(stem) || 0) + 1);
    }
  }
  return docFreq;
}

function smartStemMatchesVocab(stem, profile) {
  if (profile.vocabSet.has(stem)) return { matched: true, exact: true, typo: 0 };
  if (stem.length >= 4) {
    for (const candidate of profile.vocabList) {
      if (candidate.startsWith(stem)) {
        return { matched: true, exact: false, typo: 0 };
      }
    }
  }
  if (stem.length >= 5 && /^\p{L}+$/u.test(stem)) {
    for (const candidate of profile.vocabList) {
      if (candidate.length >= 5 && /^\p{L}+$/u.test(candidate) && commandDockWithinOneEdit(stem, candidate)) {
        return { matched: true, exact: false, typo: 1 };
      }
    }
  }
  return { matched: false, exact: false, typo: 0 };
}

function smartPhraseMatched(phraseStems, queryStems) {
  let typos = 0;
  for (const pStem of phraseStems) {
    let found = false;
    for (const qStem of queryStems) {
      if (qStem === pStem) {
        found = true;
        break;
      }
      if (pStem.length >= 4 && qStem.length >= 4 && /^\p{L}+$/u.test(pStem) && /^\p{L}+$/u.test(qStem)) {
        if (qStem.startsWith(pStem) || pStem.startsWith(qStem)) {
          found = true;
          break;
        }
        if (commandDockWithinOneEdit(qStem, pStem)) {
          found = true;
          typos++;
          break;
        }
      }
    }
    if (!found) return null;
  }
  return { length: phraseStems.length, typos };
}

function scoreCommandDockTargetMatch(item, query, tokens) {
  const fold = (value) =>
    String(value || "")
      .toLowerCase()
      .normalize("NFD")
      .replace(/\p{M}/gu, "");
  const collapse = (value) =>
    fold(value)
      .replace(/['’ʼ`′]/g, "")
      .replace(/(?<=[\p{L}\p{N}])[.\-&]+(?=[\p{L}\p{N}])/gu, "")
      .replace(/[^\p{L}\p{N}]+/gu, " ")
      .trim();

  const label = fold(item.label);
  const haystack = fold(`${item.search || ""} ${item.label || ""}`);
  const foldedQuery = fold(query);
  const collapsedLabel = collapse(label);
  const collapsedHaystack = collapse(haystack);
  const collapsedQuery = collapse(foldedQuery);

  if (label === foldedQuery || (collapsedQuery && collapsedLabel === collapsedQuery)) return 0;
  if (haystack.includes(foldedQuery) || (collapsedQuery && collapsedHaystack.includes(collapsedQuery))) return 1;

  const words = collapsedHaystack ? collapsedHaystack.split(" ") : [];
  let typos = 0;
  for (const rawToken of tokens) {
    const token = fold(rawToken);
    const collapsedToken = collapse(token);
    const compactToken = collapsedToken.replaceAll(" ", "");
    if (
      haystack.includes(token) ||
      (collapsedToken && collapsedHaystack.includes(collapsedToken))
    ) {
      continue;
    }
    // Cross-space word-boundary compound match (e.g., "tacobell" -> "Taco Bell")
    if (compactToken.length >= 4 && /\p{L}/u.test(compactToken)) {
      let compoundHit = false;
      for (let i = 0; i < words.length && !compoundHit; i += 1) {
        let concat = "";
        for (let j = i; j < words.length && concat.length < compactToken.length + 12; j += 1) {
          concat += words[j];
          if (concat.startsWith(compactToken)) {
            compoundHit = true;
            break;
          }
          if (concat.length >= compactToken.length) break;
        }
      }
      if (compoundHit) continue;
    }
    // Short fragments and identifiers stay literal to avoid noisy matches.
    const fuzzyToken = collapsedToken || token;
    if (
      fuzzyToken.length < 3 ||
      !/^\p{L}+$/u.test(fuzzyToken) ||
      !words.some(
        (word) =>
          word.length >= 3 &&
          /^\p{L}+$/u.test(word) &&
          commandDockWithinOneEdit(fuzzyToken, word)
      )
    ) {
      return Infinity;
    }
    typos++;
  }
  return typos ? 10 + typos : 2;
}

function evaluateCommandDockSmartMatch(item, query, tokens, docFreq = null) {
  if (isCommandDockTargetItem(item)) {
    const score = scoreCommandDockTargetMatch(item, query, tokens);
    return { score, kind: Number.isFinite(score) ? "direct" : "none", reason: "" };
  }

  const label = String(item.label || "").toLowerCase();
  const search = String(item.search || "").toLowerCase();
  const haystack = `${search} ${label}`.trim();

  // Direct label / explicit search matches always rank ahead of inferred matches.
  if (label === query) return { score: 0, kind: "direct", reason: "" };
  if (label.startsWith(query)) return { score: 0.5, kind: "direct", reason: "" };
  if (item.key === "add-deliverable" && /^(?:add\s+deliverable|add\s+dlv)\s+\S/i.test(query)) {
    return { score: 0.8, kind: "direct", reason: "" };
  }
  if (label.includes(query)) return { score: 1, kind: "direct", reason: "" };
  if (search && haystack.includes(query)) return { score: 1.2, kind: "direct", reason: "" };

  const labelWords = label.match(/[\p{L}\p{N}]+/gu) || [];
  const haystackWords = haystack.match(/[\p{L}\p{N}]+/gu) || [];
  let directTypos = 0;
  let allInLabel = tokens.length > 0;
  let allInHaystack = tokens.length > 0;
  for (const token of tokens) {
    if (!label.includes(token)) {
      if (token.length >= 3 && /^\p{L}+$/u.test(token) && labelWords.some(w =>
        w.length >= 3 && /^\p{L}+$/u.test(w) && commandDockWithinOneEdit(token, w)
      )) {
        directTypos++;
      } else {
        allInLabel = false;
      }
    }
    if (!haystack.includes(token)) {
      if (!(token.length >= 3 && /^\p{L}+$/u.test(token) && haystackWords.some(w =>
        w.length >= 3 && /^\p{L}+$/u.test(w) && commandDockWithinOneEdit(token, w)
      ))) {
        allInHaystack = false;
      }
    }
  }
  if (allInLabel) {
    return { score: directTypos ? 2 + directTypos * 0.35 : 1.5, kind: "direct", reason: "" };
  }
  if (allInHaystack) {
    return { score: 2.2, kind: "direct", reason: "" };
  }

  // Keep 1-2 character typing literal so short prefixes stay crisp,
  // except known 2-letter CAD abbreviations (e.g. vd, tb, ts).
  if (query.length < 3 && !COMMAND_DOCK_LEMMAS[query]) {
    return { score: Infinity, kind: "none", reason: "" };
  }

  const profile = buildCommandDockIntentProfile(item);
  const { rawStems, contentStems } = tokenizeCommandForSmartSearch(query);
  if (!rawStems.length) return { score: Infinity, kind: "none", reason: "" };

  // 1. Check explicit intent phrases (e.g., "freeze layer", "turn off layer", "voltage drop").
  let bestPhrase = null;
  for (const phraseStems of profile.phrases) {
    const hit = smartPhraseMatched(phraseStems, rawStems);
    if (!hit) continue;
    if (!bestPhrase || hit.length > bestPhrase.length ||
        (hit.length === bestPhrase.length && hit.typos < bestPhrase.typos)) {
      bestPhrase = hit;
    }
  }

  // 2. Score content-token coverage weighted by term specificity (IDF).
  const activeTokens = contentStems.length ? contentStems : rawStems;
  let matchedCount = 0;
  let matchedExactCount = 0;
  let matchedSpecificCount = 0;
  let weightedMatched = 0;
  let weightedTotal = 0;
  let vocabTypos = 0;

  for (const stem of activeTokens) {
    const df = docFreq ? (docFreq.get(stem) || 1) : 1;
    const idf = 1 / Math.log2(df + 1.5);
    weightedTotal += idf;
    const hit = smartStemMatchesVocab(stem, profile);
    if (hit.matched) {
      matchedCount++;
      if (hit.exact) matchedExactCount++;
      weightedMatched += idf;
      vocabTypos += hit.typo;
      if (df <= 4) matchedSpecificCount++;
    }
  }

  const coverage = activeTokens.length ? matchedCount / activeTokens.length : 0;
  const weightedCoverage = weightedTotal > 0 ? weightedMatched / weightedTotal : 0;

  // Never infer destructive actions (like Delete deliverable) from partial/ambiguous intent.
  if (item.danger) {
    if (!bestPhrase) return { score: Infinity, kind: "none", reason: "" };
    const score = 3.6 + bestPhrase.typos * 0.4 + (1 - coverage);
    return { score, kind: "inferred", reason: profile.description };
  }

  if (bestPhrase) {
    // High-confidence intent phrase match (e.g., "freeze a layer" -> Modify XREFs & Layers).
    const lengthBonus = Math.min(0.45, (bestPhrase.length - 1) * 0.15);
    const score = 3.2 - lengthBonus + (1 - weightedCoverage) * 0.8 + bestPhrase.typos * 0.35;
    return { score, kind: "inferred", reason: profile.description };
  }

  // All content tokens matched the command's expanded vocabulary (caption + keywords).
  if (matchedCount === activeTokens.length && (activeTokens.length >= 2 || matchedSpecificCount >= 1 || matchedExactCount >= 1)) {
    const specificityBonus = Math.min(0.6, matchedSpecificCount * 0.25);
    const genericPenalty = matchedSpecificCount === 0 ? 0.5 : 0;
    const score = 4.6 - specificityBonus + genericPenalty + vocabTypos * 0.4;
    return { score, kind: "inferred", reason: profile.description };
  }

  // Longer natural-language sentences (3+ content words): allow high-specificity partial coverage.
  if (activeTokens.length >= 3 && matchedCount >= 2 && matchedSpecificCount >= 1 && weightedCoverage >= 0.55) {
    const score = 6.2 + (1 - weightedCoverage) * 1.5 + vocabTypos * 0.4;
    return { score, kind: "inferred", reason: profile.description };
  }

  return { score: Infinity, kind: "none", reason: "" };
}

function scoreCommandDockMatch(item, query, tokens, docFreq = null) {
  return evaluateCommandDockSmartMatch(item, query, tokens, docFreq).score;
}

function updateCommandDockSmartHint() {
  const dock = industryCommandDock;
  if (!dock?.smartHint) return;
  if (industryActivePrompt || !dock.expanded) {
    dock.smartHint.hidden = true;
    dock.smartHint.textContent = "";
    return;
  }
  const active = dock.items[dock.activeIndex];
  if (!active || active.node?.hidden || isCommandDockTargetItem(active)) {
    dock.smartHint.hidden = true;
    dock.smartHint.textContent = "";
    return;
  }
  const description = active.matchReason || getCommandDockItemDescription(active);
  const isRecommended = Boolean(active.isRecommended || active.matchKind === "inferred");
  if (!description && !isRecommended) {
    dock.smartHint.hidden = true;
    dock.smartHint.textContent = "";
    return;
  }
  dock.smartHint.innerHTML = "";
  if (isRecommended) {
    dock.smartHint.appendChild(el("span", {
      className: "cmd-smart-hint-kicker",
      textContent: "✦ Recommended",
    }));
  }
  dock.smartHint.appendChild(el("span", {
    className: "cmd-smart-hint-label",
    textContent: active.label,
  }));
  if (description) {
    dock.smartHint.appendChild(el("span", {
      className: "cmd-smart-hint-desc",
      textContent: `— ${description}`,
    }));
  }
  dock.smartHint.hidden = false;
}

function pickSuggestedTool(tools, scores) {
  if (!Array.isArray(scores) || scores.length !== tools.length ||
      scores.some(score => !Number.isFinite(score) || score < 0 || score > 1)) return null;
  // Let a strong intent match recover a missed synonym. Prefer literal matches
  // when Gemini considers multiple tools similarly relevant.
  const ranked = tools.map((item, i) => {
    const local = item.matchScore <= 2 ? 1 : Number.isFinite(item.matchScore) ? 0.5 : 0;
    return { item, confidence: scores[i], weight: 0.85 * scores[i] + 0.15 * local };
  }).sort((a, b) => b.weight - a.weight);
  const [best, second] = ranked;
  if (!best || best.confidence < 0.75 || (second && best.weight - second.weight < 0.05)) return null;
  return best.item;
}

function attachCommandDockBadge(item, text, ariaPrefix) {
  if (!item?.node) return null;
  item.node.querySelectorAll(".cmd-suggest-badge").forEach((n) => n.remove());
  const badge = el("span", {
    className: "cmd-suggest-badge",
    textContent: text,
    role: "status",
    "aria-label": `${ariaPrefix}: ${item.label}`,
  });
  item.node.appendChild(badge);
  return badge;
}

function installCommandToolSuggestions(dock) {
  const toggle = el("input", { type: "checkbox" });
  const label = el("label", {
    className: "reg-kick",
    title: "Send paused command searches and tool descriptions to Google Gemini for suggestions. # searches stay local.",
  });
  label.append(commandShelfIcon("spark", 16), " Gemini suggestions", toggle);
  dock.foot.insertBefore(label, dock.scope);
  const preference = "commandGeminiSuggestions";
  toggle.checked = true;
  try { toggle.checked = localStorage.getItem(preference) !== "off"; } catch {}
  let generation = 0;
  let timer;
  let badge;
  let searching = false;
  dock.isGeminiSuggestionsEnabled = () => toggle.checked;
  dock.cancelToolSearch = () => {
    generation++;
    clearTimeout(timer);
    searching = false;
  };
  toggle.addEventListener("keydown", event => {
    if (event.key !== "Escape") event.stopPropagation();
  });
  toggle.addEventListener("change", () => {
    try { localStorage.setItem(preference, toggle.checked ? "on" : "off"); } catch {}
    if (!industryActivePrompt) filterCommandDock();
    dock.input.focus();
    if (toggle.checked) schedule();
  });
  dock.input.addEventListener("blur", dock.cancelToolSearch);
  dock.input.addEventListener("input", event => {
    if (!event.isComposing) schedule();
  });
  dock.body.addEventListener("pointerover", event => {
    if (event.target.closest?.(".cmd-item")) dock.cancelToolSearch();
  });
  dock.clearToolSuggestion = () => {
    dock.cancelToolSearch();
    badge?.remove();
    badge = null;
    dock.items.forEach((item) => {
      item.isRecommended = false;
      item.node?.querySelectorAll(".cmd-suggest-badge").forEach((n) => n.remove());
    });
  };

  function schedule() {
    dock.cancelToolSearch();
    const api = window.pywebview?.api;
    const { query, targetMode } = parseCommandDockQuery(dock.input.value);
    if (!toggle.checked || !api?.suggest_command_tool || !dock.expanded || industryActivePrompt ||
        dock.pendingKey || targetMode || query.length < 3 || query.length > 200 ||
        !/\p{L}/u.test(query) || dock.items.some(item => item.matchScore === 0)) return;
    const tools = dock.items.filter(item =>
      ["tools-all", "ai-review", "quick-access", "project", "deliverable"].includes(item.group) &&
      !item.danger
    );
    if (!tools.length) return;
    const ticket = generation;
    const current = () => ticket === generation && dock.expanded && !industryActivePrompt &&
      document.activeElement === dock.input && dock.input.value.trim().toLowerCase() === query;
    const hasVisibleMatch = dock.activeIndex >= 0;
    if (!hasVisibleMatch && dock.emptyNotice) {
      dock.emptyNotice.textContent = "Searching for a matching action…";
      dock.emptyNotice.hidden = false;
    }
    timer = setTimeout(async () => {
      if (!current()) return;
      searching = true;
      const descriptions = tools.map(item => {
        const desc = getCommandDockItemDescription(item) || item.search || item.key;
        return [item.label, desc].join(" — ").slice(0, 400);
      });
      let scores;
      try { scores = await api.suggest_command_tool(query, descriptions); }
      catch { scores = null; }
      searching = false;
      if (!current()) return;
      const item = pickSuggestedTool(tools, scores);
      if (!item) {
        if (dock.emptyNotice && !getVisibleCommandDockItems().length) {
          dock.emptyNotice.textContent =
            "No matching actions. Try describing what you want (e.g. freeze a layer, plot pdf, voltage drop) or type # to search projects.";
          dock.emptyNotice.hidden = false;
        }
        return;
      }
      if (dock.emptyNotice) dock.emptyNotice.hidden = true;
      item.section.hidden = false;
      item.node.hidden = false;
      item.isRecommended = true;
      if (dock.left && item.section.parentNode === dock.left) dock.left.hidden = false;
      if (dock.right && item.section.parentNode === dock.right) dock.right.hidden = false;
      if (dock.columns) {
        const visibleCols = [!dock.left?.hidden, !dock.right?.hidden].filter(Boolean).length;
        dock.columns.classList.toggle("is-single-col", visibleCols === 1);
      }
      badge = attachCommandDockBadge(item, "✦ Suggested", "Suggested tool");
      setCommandDockActive(item._itemIndex);
    }, hasVisibleMatch ? 1400 : 700);
  }
}

function filterCommandDock() {
  const dock = industryCommandDock;
  dock.clearToolSuggestion?.();
  const { targetMode, query, tokens } = parseCommandDockQuery(dock.input.value);
  const hasQuery = targetMode || tokens.length > 0;
  const matches = (item) => {
    if (isCommandDockTargetItem(item)) {
      // Targets browse freely while the line is empty, but only "#" searches them.
      if (!targetMode) return !tokens.length && !item.searchOnly;
      if (!tokens.length) return true;
      return true;
    }
    if (targetMode) return false;
    if (tokens.length === 1 && /^\d+$/.test(tokens[0])) return item.key === `hotkey:${tokens[0]}`;
    if (!tokens.length) return !item.searchOnly;
    return true;
  };
  const current = dock.items[dock.activeIndex];
  const numericShortcut = !targetMode && /^\d+$/.test(query);
  const docFreq = !targetMode && tokens.length && !numericShortcut
    ? buildCommandDockStemDocFreq(dock.items)
    : null;
  const prevOrder = dock.items.slice();
  dock.items.forEach((item, index) => {
    item.searchOrder ??= index;
    item.isRecommended = false;
    if (!matches(item)) {
      item.matchScore = Infinity;
      item.matchKind = "none";
      item.matchReason = "";
    } else if (tokens.length && !numericShortcut) {
      const evaluated = evaluateCommandDockSmartMatch(item, query, tokens, docFreq);
      item.matchScore = evaluated.score;
      item.matchKind = evaluated.kind;
      item.matchReason = evaluated.reason;
    } else {
      item.matchScore = 0;
      item.matchKind = "direct";
      item.matchReason = "";
    }
    item.node.hidden = !Number.isFinite(item.matchScore);
  });
  // Keep the grouped layout, ranking matches within each group before its limit.
  const sections = dock.sections || [];
  const sectionOrder = new Map();
  for (let i = 0; i < sections.length; i += 1) {
    sectionOrder.set(sections[i].section, i);
  }
  dock.items.sort((a, b) =>
    (sectionOrder.get(a.section) ?? -1) - (sectionOrder.get(b.section) ?? -1) ||
    (tokens.length ? a.matchScore - b.matchScore : 0) || a.searchOrder - b.searchOrder
  );
  let orderChanged = false;
  for (let i = 0; i < dock.items.length; i += 1) {
    dock.items[i]._itemIndex = i;
    if (dock.items[i] !== prevOrder[i]) orderChanged = true;
  }
  if (orderChanged) {
    dock.items.forEach(item => item.node.parentNode?.appendChild(item.node));
  }
  // Group visible items per section in one linear pass.
  if (dock.browse) updateCommandShelf(dock, hasQuery);
  const visibleBySection = new Map();
  for (let i = 0; i < dock.items.length; i += 1) {
    const item = dock.items[i];
    if (item.node.hidden) continue;
    let bucket = visibleBySection.get(item.section);
    if (!bucket) {
      bucket = [];
      visibleBySection.set(item.section, bucket);
    }
    bucket.push(item);
  }
  // Long target lists show only the first few until the query narrows them.
  let leftVisible = false;
  let rightVisible = false;
  for (let i = 0; i < sections.length; i += 1) {
    const { section, limit, more, hasEmptyNote, key } = sections[i];
    const sectionItems = visibleBySection.get(section) || [];
    if (limit) {
      for (let j = limit; j < sectionItems.length; j += 1) {
        sectionItems[j].node.hidden = true;
      }
      const overflow = sectionItems.length - limit;
      more.hidden = overflow <= 0;
      if (overflow > 0) {
        more.textContent = `+${overflow} more · keep typing to narrow`;
      }
    }
    const anyVisible = sectionItems.length > 0;
    const emptyNote = hasEmptyNote ?? Boolean(section.querySelector(".cmd-empty"));
    const showEmpty = !dock.browse || dock.view === "all" || dock.view === key ||
      (dock.view === "overview" && key === "target");
    section.hidden = !anyVisible && !(emptyNote && !hasQuery && showEmpty);
    if (!section.hidden) {
      if (section.parentNode === dock.left) leftVisible = true;
      if (section.parentNode === dock.right) rightVisible = true;
    }
  }
  if (dock.left) dock.left.hidden = hasQuery && !leftVisible;
  if (dock.right) dock.right.hidden = hasQuery && !rightVisible;
  if (dock.columns) {
    const colCount = [!dock.left?.hidden, !dock.right?.hidden].filter(Boolean).length;
    dock.columns.classList.toggle("is-single-col", hasQuery && colCount === 1);
  }
  const visible = getVisibleCommandDockItems();
  if (dock.emptyNotice) {
    if (hasQuery && !visible.length) {
      dock.emptyNotice.textContent = targetMode
        ? "No matching projects or deliverables."
        : "No matching actions. Try describing what you want (e.g. freeze a layer, plot pdf, voltage drop) or type # to search projects.";
      dock.emptyNotice.hidden = false;
    } else {
      dock.emptyNotice.hidden = true;
    }
  }
  if (hasQuery) {
    const best = visible.reduce((result, item) => !result || item.matchScore < result.matchScore ? item : result, null);
    const selected = current && !current.node.hidden && current.matchScore === best?.matchScore ? current : best;
    if (selected && selected.matchKind === "inferred") {
      selected.isRecommended = true;
      attachCommandDockBadge(selected, "✦ Recommended", "Recommended action");
    }
    setCommandDockActive(selected ? dock.items.indexOf(selected) : -1);
  } else if (current && current.node.hidden) {
    setCommandDockActive(-1);
  } else if (current) {
    setCommandDockActive(dock.items.indexOf(current));
  } else {
    updateCommandDockSmartHint();
  }
}

function focusCommandDockGroup(focus) {
  const dock = industryCommandDock;
  let index = -1;
  if (focus === "status") {
    index = dock.items.findIndex((item) => item.kind === "status" && item.checked);
    if (index < 0) index = dock.items.findIndex((item) => item.kind === "status");
  } else if (focus === "tools") {
    index = dock.items.findIndex((item) => !item.node.hidden && ["hotkeys", "tools-all", "ai-review"].includes(item.group));
  }
  if (index >= 0) setCommandDockActive(index);
}

function handleCommandDockKeydown(event) {
  const dock = industryCommandDock;
  if (!dock) return;
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    dismissCommandDock();
    return;
  }
  if (industryActivePrompt) {
    handleCommandDockPromptKeydown(event);
    return;
  }
  if (event.key === "ArrowDown") {
    event.preventDefault();
    if (!dock.expanded) setCommandDockExpanded(true);
    moveCommandDockSpatial("down");
    return;
  }
  if (event.key === "ArrowUp") {
    event.preventDefault();
    if (!dock.expanded) setCommandDockExpanded(true);
    moveCommandDockSpatial("up");
    return;
  }
  if (event.key === "ArrowRight") {
    const isInput = event.target === dock.input;
    const atEnd = isInput && dock.input.selectionStart === dock.input.value.length && dock.input.selectionEnd === dock.input.value.length;
    if (!isInput || dock.input.value === "" || atEnd) {
      event.preventDefault();
      if (!dock.expanded) setCommandDockExpanded(true);
      moveCommandDockSpatial("right");
      return;
    }
  }
  if (event.key === "ArrowLeft") {
    const isInput = event.target === dock.input;
    const atStart = isInput && dock.input.selectionStart === 0 && dock.input.selectionEnd === 0;
    if (!isInput || dock.input.value === "" || atStart) {
      event.preventDefault();
      if (!dock.expanded) setCommandDockExpanded(true);
      moveCommandDockSpatial("left");
      return;
    }
  }
  if (event.key === "Enter") {
    event.preventDefault();
    if (event.ctrlKey || event.metaKey) {
      const quick = dock.items.find((item) => item.shortcut === "Enter");
      if (quick) runCommandDockItem(quick);
      return;
    }
    const active = dock.items[dock.activeIndex];
    if (active && !active.node.hidden) {
      runCommandDockItem(active);
      return;
    }
    const visible = getVisibleCommandDockItems();
    if (dock.input.value.trim() && visible.length === 1) runCommandDockItem(visible[0]);
    return;
  }
  if ((event.ctrlKey || event.metaKey) && /^[1-9]$/.test(event.key)) {
    const target = dock.items.find((item) => item.shortcut === event.key);
    if (target) {
      event.preventDefault();
      runCommandDockItem(target);
    }
  }
}

// Escape exits the whole command interaction in one step.
function dismissCommandDock() {
  const dock = industryCommandDock;
  if (!dock || industryActivePrompt?.saving) return;
  // Opened from Tools > Choose project: close it but keep the project the tools run on.
  if (!industryActivePrompt && typeof closeToolsRunsOnPicker === "function" && closeToolsRunsOnPicker()) return;
  if (industryActivePrompt) cancelCommandDockPrompt();
  dock.input.value = "";
  dock.pendingKey = null;
  dock.pendingLabel = "";
  dock.deliverable = null;
  dock.project = null;
  dock.multi = [];
  dock.anchor = null;
  setCommandDockExpanded(false);
  renderCommandDockItems();
  updateCommandDockContext();
  syncCommandDockSelection();
  const focused = document.activeElement;
  if (focused && dock.root.contains(focused)) focused.blur();
}

// ---------------------------------------------------------------------------
// 1d — Command line interactive prompts (e.g. Add Deliverable)
// ---------------------------------------------------------------------------

let industryActivePrompt = null;

function parsePromptDate(text) {
  if (!text) return null;
  const s = String(text).trim().toLowerCase();
  if (!s) return null;
  const baseDate = arguments.length > 1 ? arguments[1] : null;

  const today = new Date();
  today.setHours(0, 0, 0, 0);

  // Relative offsets: +7d, -2d, +1w, +2w, +1m (shift from baseDate if provided, else today)
  const rel = s.match(/^([+-])\s*(\d+)\s*(d|day|days|w|wk|wks|week|weeks|m|mo|mos|month|months)$/);
  if (rel) {
    const sign = rel[1] === "-" ? -1 : 1;
    const amount = parseInt(rel[2], 10) * sign;
    const unit = rel[3][0];
    const anchor =
      baseDate && typeof baseDate.getTime === "function" && !isNaN(baseDate.getTime())
        ? new Date(baseDate.getFullYear(), baseDate.getMonth(), baseDate.getDate())
        : new Date(today);
    if (unit === "d") anchor.setDate(anchor.getDate() + amount);
    else if (unit === "w") anchor.setDate(anchor.getDate() + amount * 7);
    else if (unit === "m") anchor.setMonth(anchor.getMonth() + amount);
    return anchor;
  }

  if (s === "today") return today;
  if (s === "tomorrow") {
    const d = new Date(today);
    d.setDate(today.getDate() + 1);
    return d;
  }
  if (s === "friday" || s === "this friday") {
    const d = new Date(today);
    const day = today.getDay();
    const diff = (5 - day + 7) % 7 || 7;
    d.setDate(today.getDate() + diff);
    return d;
  }
  if (s === "next friday") {
    const d = new Date(today);
    const day = today.getDay();
    const diff = ((5 - day + 7) % 7 || 7) + 7;
    d.setDate(today.getDate() + diff);
    return d;
  }
  if (s === "next week" || s === "in 1 week") {
    const d = new Date(today);
    d.setDate(today.getDate() + 7);
    return d;
  }
  if (s === "2 weeks" || s === "in 2 weeks") {
    const d = new Date(today);
    d.setDate(today.getDate() + 14);
    return d;
  }
  if (s === "end of month" || s === "eom" || s === "in 1 month" || s === "1 month") {
    return new Date(today.getFullYear(), today.getMonth() + 1, 0);
  }

  // Check month/day format without year: "9/15" or "09/15"
  const m = s.match(/^(\d{1,2})[\/\.-](\d{1,2})$/);
  if (m) {
    const mm = parseInt(m[1], 10);
    const dd = parseInt(m[2], 10);
    const year = today.getFullYear();
    const candidate = new Date(year, mm - 1, dd, 12, 0, 0);
    if (!isNaN(candidate.getTime())) {
      return candidate;
    }
  }

  if (typeof parseDueStr === "function") {
    const parsed = parseDueStr(text);
    if (parsed && !isNaN(parsed.getTime())) return parsed;
  }

  const candidate = new Date(text);
  return isNaN(candidate.getTime()) ? null : candidate;
}

function formatPromptDate(date) {
  if (!(date instanceof Date) || isNaN(date.getTime())) return "";
  if (typeof formatDueDateShort === "function") {
    return formatDueDateShort(date);
  }
  const mm = String(date.getMonth() + 1).padStart(2, "0");
  const dd = String(date.getDate()).padStart(2, "0");
  const yyyy = date.getFullYear();
  return `${mm}/${dd}/${yyyy}`;
}

function parseTimesheetPromptDate(text) {
  const raw = String(text || "today").trim().toLowerCase();
  if (raw === "today" || raw === "yesterday") {
    const date = new Date();
    date.setHours(12, 0, 0, 0);
    if (raw === "yesterday") date.setDate(date.getDate() - 1);
    return date;
  }
  const iso = raw.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  const us = raw.match(/^(\d{1,2})\/(\d{1,2})(?:\/(\d{4}))?$/);
  if (!iso && !us) return null;
  const year = Number(iso ? iso[1] : us[3] || new Date().getFullYear());
  const month = Number(iso ? iso[2] : us[1]);
  const day = Number(iso ? iso[3] : us[2]);
  const date = new Date(year, month - 1, day, 12);
  return date.getFullYear() === year && date.getMonth() === month - 1 && date.getDate() === day ? date : null;
}

function startTimesheetHoursPrompt(project, deliverable) {
  if (!project || !deliverable) return;
  const dock = ensureCommandDock();
  industryActivePrompt = {
    type: "timesheet-hours", project, deliverable, step: 0,
    values: { hours: "", date: "" },
  };
  dock.columns.hidden = true;
  dock.promptView.hidden = false;
  setCommandDockExpanded(true);
  renderPromptView();
  syncPromptInput();
}

async function advanceTimesheetHoursPrompt(raw) {
  const prompt = industryActivePrompt;
  if (!prompt || prompt.saving) return;
  if (prompt.step === 0) {
    const hours = Number(raw);
    if (!raw || !Number.isFinite(hours) || hours <= 0 || hours > 24 ||
        Math.abs(hours * 10 - Math.round(hours * 10)) > 1e-8) {
      toast("Enter hours greater than 0, up to 24, in increments of 0.1.");
      return;
    }
    prompt.values.hours = String(hours);
    setPromptStep(1);
    return;
  }
  const date = parseTimesheetPromptDate(raw);
  if (!date) {
    toast("Enter a valid date: MM/DD/YYYY, YYYY-MM-DD, today, or yesterday.");
    return;
  }
  prompt.values.date = raw;
  prompt.saving = true;
  try {
    const result = await addDeliverableHoursToTimesheet(prompt.project, prompt.deliverable, prompt.values.hours, date);
    if (industryActivePrompt === prompt) {
      cancelCommandDockPrompt({ silent: true });
      setCommandDockExpanded(false);
      industryCommandDock?.input?.blur();
    }
    toast(`Added ${result.hours} hours to ${getProjectShortName(prompt.project)} for ${formatPromptDate(date)}.`);
  } catch (error) {
    toast(error?.message || "Failed to add timesheet hours.");
  } finally {
    prompt.saving = false;
  }
}

function renderTimesheetHoursPrompt() {
  const dock = industryCommandDock;
  const { project, deliverable, step, values } = industryActivePrompt;
  const host = dock.promptView;
  host.innerHTML = "";
  const cancel = el("button", { type: "button", className: "cmd-prompt-cancel-btn", textContent: "✕ Cancel" });
  cancel.addEventListener("click", () => cancelCommandDockPrompt());
  const header = el("div", { className: "cmd-prompt-header" });
  header.append(el("div", { className: "cmd-prompt-title", textContent: `Add to Timesheet · ${getProjectShortName(project)} · ${deliverable.name || "Deliverable"}` }), cancel);
  const guide = el("div", { className: "cmd-prompt-guide" });
  guide.append(el("div", { className: "cmd-prompt-instruction", textContent: step === 0 ? "Step 1 of 2: Enter hours to add." : `Step 2 of 2: Add ${values.hours} hours on which date?` }));
  guide.append(el("div", { className: "cmd-prompt-subinstruction", textContent: step === 0 ? "Use increments of 0.1 hours. Existing project hours will be increased." : "Press Enter for today, or enter MM/DD/YYYY, YYYY-MM-DD, or yesterday. The date selects the timesheet week." }));
  const chips = el("div", { className: "cmd-prompt-chips" });
  (step === 0 ? ["0.5", "1", "2", "4", "8"] : ["Today", "Yesterday"]).forEach((value) => {
    const button = el("button", { type: "button", className: "cmd-prompt-chip", textContent: value });
    button.addEventListener("click", () => advancePromptStep(value));
    chips.append(button);
  });
  guide.append(chips);
  host.append(header, guide);
}

function startSetDueDatePrompt(targets) {
  const list = Array.isArray(targets) ? targets.filter((entry) => entry?.deliverable) : [];
  if (!list.length) {
    toast("Please select a deliverable first.");
    return;
  }
  const dock = ensureCommandDock();
  const singleExisting = list.length === 1 ? getEffectiveDueStr(list[0].deliverable) : "";
  industryActivePrompt = {
    type: "set-due-date",
    targets: list,
    step: 0,
    values: { due: singleExisting || "" },
  };
  dock.columns.hidden = true;
  dock.promptView.hidden = false;
  setCommandDockExpanded(true);
  renderPromptView();
  syncPromptInput();
}

async function advanceSetDueDatePrompt(raw) {
  const prompt = industryActivePrompt;
  if (!prompt || prompt.saving) return;
  const targets = prompt.targets || [];
  const lower = raw.toLowerCase();
  const isClear = !raw || lower === "clear" || lower === "none" || lower === "remove";

  if (!isClear && !parsePromptDate(raw)) {
    toast("Invalid date. Use MM/DD/YYYY, this friday, +1w, +7d, or clear.");
    return;
  }

  prompt.saving = true;
  const snapshots =
    typeof snapshotDeliverableUndoState === "function"
      ? targets.map((entry) => ({
          deliverable: entry.deliverable,
          snapshot: snapshotDeliverableUndoState(entry.deliverable),
        }))
      : null;

  let changedCount = 0;
  let lastFormatted = "";
  targets.forEach((entry) => {
    let nextValue = "";
    if (!isClear) {
      const existing = parseDueStr(getEffectiveDueStr(entry.deliverable));
      const parsed = parsePromptDate(raw, existing);
      if (!parsed) return;
      nextValue = formatPromptDate(parsed);
      lastFormatted = nextValue;
    }
    if (applyDeliverableDueDate(entry.deliverable, "due", nextValue)) {
      changedCount += 1;
    }
  });

  cancelCommandDockPrompt({ silent: true });
  if (!changedCount) return;

  renderProjectsPreservingExpandedDeliverables();
  setCommandDockExpanded(false);
  industryCommandDock?.input?.blur();
  const savePromise = typeof save === "function" ? save({ skipWorkItemSync: true }) : Promise.resolve();

  const label = isClear
    ? changedCount === 1
      ? "Cleared due date."
      : `Cleared due date on ${industryPlural(changedCount, "deliverable")}.`
    : changedCount === 1
      ? `Set due date to ${lastFormatted}.`
      : `Updated due date on ${industryPlural(changedCount, "deliverable")}.`;

  if (snapshots?.length && typeof pushProjectUndo === "function") {
    pushProjectUndo({
      label,
      undo: async () => {
        snapshots.forEach(({ deliverable: dlv, snapshot }) =>
          restoreDeliverableUndoState(dlv, snapshot)
        );
        renderProjectsPreservingExpandedDeliverables();
        await save({ skipWorkItemSync: true });
      },
    });
    toast(label, { actionLabel: "Undo", onAction: () => undoLastProjectAction() });
  } else {
    toast(label);
  }
  await savePromise;
}

function renderSetDueDatePrompt() {
  const dock = industryCommandDock;
  const { targets } = industryActivePrompt;
  const host = dock.promptView;
  host.innerHTML = "";

  const header = el("div", { className: "cmd-prompt-header" });
  const title = el("div", { className: "cmd-prompt-title" });
  const targetLabel =
    targets.length === 1
      ? `${getProjectShortName(targets[0].project)} · ${targets[0].deliverable?.name || "Deliverable"}`
      : industryPlural(targets.length, "selected deliverable");
  title.append(
    el("span", { className: "reg-kick cmd-prompt-tag", textContent: "Set Due Date" }),
    el("span", { className: "cmd-prompt-project-name", textContent: targetLabel })
  );
  const cancelBtn = el("button", { type: "button", className: "cmd-prompt-cancel-btn", textContent: "✕ Cancel", title: "Cancel (Esc)" });
  cancelBtn.addEventListener("click", () => cancelCommandDockPrompt());
  header.append(title, cancelBtn);

  const guide = el("div", { className: "cmd-prompt-guide" });
  guide.append(
    el("div", { className: "cmd-prompt-instruction", textContent: targets.length === 1 ? "Enter a new due date." : `Set due date for ${industryPlural(targets.length, "deliverable")}.` }),
    el("div", { className: "cmd-prompt-subinstruction", textContent: "Use MM/DD/YYYY, 9/15, this friday, +1w, +7d, or press Enter with empty text to clear." }),
    el("div", { className: "cmd-prompt-chips-label", textContent: "Quick Dates" })
  );

  const chips = el("div", { className: "cmd-prompt-chips" });
  [
    { label: "Today", value: "today" },
    { label: "This Friday", value: "this friday" },
    { label: "Next Friday", value: "next friday" },
    { label: "+1 Week", value: "+1w" },
    { label: "+2 Weeks", value: "+2w" },
    { label: "Clear date", value: "clear" },
  ].forEach((chip) => {
    const button = el("button", { type: "button", className: "cmd-prompt-chip", textContent: chip.label });
    button.addEventListener("click", () => advancePromptStep(chip.value));
    chips.append(button);
  });
  guide.append(chips);
  host.append(header, guide);
}

function startRenameDeliverablePrompt(project, deliverable) {
  if (!project || !deliverable) return;
  const dock = ensureCommandDock();
  industryActivePrompt = {
    type: "rename-deliverable",
    project,
    deliverable,
    step: 0,
    values: { name: String(deliverable.name || "").trim() },
  };
  dock.columns.hidden = true;
  dock.promptView.hidden = false;
  setCommandDockExpanded(true);
  renderPromptView();
  syncPromptInput();
}

async function advanceRenameDeliverablePrompt(raw) {
  const prompt = industryActivePrompt;
  if (!prompt || prompt.saving) return;
  const nextName = String(raw || "").trim();
  if (!nextName) {
    toast("Please enter a deliverable name.");
    return;
  }
  const { deliverable } = prompt;
  const prevName = deliverable.name || "";
  cancelCommandDockPrompt({ silent: true });
  if (nextName === prevName) {
    setCommandDockExpanded(false);
    return;
  }
  deliverable.name = nextName;
  renderProjectsPreservingExpandedDeliverables();
  setCommandDockExpanded(false);
  industryCommandDock?.input?.blur();
  const savePromise = typeof save === "function" ? save({ skipWorkItemSync: true }) : Promise.resolve();
  const label = `Renamed deliverable to "${nextName}".`;
  if (typeof pushProjectUndo === "function") {
    pushProjectUndo({
      label,
      undo: async () => {
        deliverable.name = prevName;
        renderProjectsPreservingExpandedDeliverables();
        await save({ skipWorkItemSync: true });
      },
    });
    toast(label, { actionLabel: "Undo", onAction: () => undoLastProjectAction() });
  } else {
    toast(label);
  }
  await savePromise;
}

function renderRenameDeliverablePrompt() {
  const dock = industryCommandDock;
  const { project, deliverable } = industryActivePrompt;
  const host = dock.promptView;
  host.innerHTML = "";
  const header = el("div", { className: "cmd-prompt-header" });
  const title = el("div", { className: "cmd-prompt-title" });
  title.append(
    el("span", { className: "reg-kick cmd-prompt-tag", textContent: "Rename Deliverable" }),
    el("span", { className: "cmd-prompt-project-name", textContent: `${getProjectShortName(project)} · ${deliverable?.name || "Deliverable"}` })
  );
  const cancelBtn = el("button", { type: "button", className: "cmd-prompt-cancel-btn", textContent: "✕ Cancel", title: "Cancel (Esc)" });
  cancelBtn.addEventListener("click", () => cancelCommandDockPrompt());
  header.append(title, cancelBtn);
  const guide = el("div", { className: "cmd-prompt-guide" });
  guide.append(
    el("div", { className: "cmd-prompt-instruction", textContent: "Enter the new name for this deliverable." }),
    el("div", { className: "cmd-prompt-subinstruction", textContent: "Press Enter to save or Esc to cancel." })
  );
  host.append(header, guide);
}

async function duplicateDeliverableFromDock(project, deliverable) {
  if (!project || !deliverable) return;
  const clone =
    typeof deepCloneJson === "function"
      ? deepCloneJson(deliverable, {})
      : JSON.parse(JSON.stringify(deliverable));
  clone.id = typeof createId === "function"
    ? createId("dlv")
    : `dlv_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  const baseName = String(deliverable.name || "Deliverable").trim();
  clone.name = `${baseName} (Copy)`;
  clone.pinned = false;
  delete clone.pinnedOrder;
  const normalized = typeof normalizeDeliverable === "function" ? normalizeDeliverable(clone) : clone;
  if (!Array.isArray(project.deliverables)) project.deliverables = [];
  const idx = project.deliverables.indexOf(deliverable);
  const insertAt = idx >= 0 ? idx + 1 : project.deliverables.length;
  project.deliverables.splice(insertAt, 0, normalized);

  renderProjectsPreservingExpandedDeliverables();
  selectDeliverableForCommands(normalized, project, { expand: false });
  setCommandDockExpanded(false);
  const savePromise = typeof save === "function" ? save({ skipWorkItemSync: true }) : Promise.resolve();

  const label = `Duplicated "${baseName}".`;
  if (typeof pushProjectUndo === "function") {
    pushProjectUndo({
      label,
      undo: async () => {
        const list = Array.isArray(project.deliverables) ? project.deliverables : [];
        const copyIdx = list.indexOf(normalized);
        if (copyIdx >= 0) list.splice(copyIdx, 1);
        renderProjectsPreservingExpandedDeliverables();
        await save({ skipWorkItemSync: true });
      },
    });
    toast(label, { actionLabel: "Undo", onAction: () => undoLastProjectAction() });
  } else {
    toast(label);
  }
  await savePromise;
}

function startAddDeliverablePrompt(project, initialDescription = "") {
  if (!project) {
    toast("Please select a project first.");
    return;
  }
  const dock = ensureCommandDock();
  const initialName = String(initialDescription || "").trim();
  industryActivePrompt = {
    type: "add-deliverable",
    project,
    step: initialName ? 1 : 0,
    values: {
      name: initialName,
      due: "",
    },
  };

  dock.columns.hidden = true;
  dock.promptView.hidden = false;
  setCommandDockExpanded(true);
  renderPromptView();
  syncPromptInput();
}

function syncPromptInput() {
  const dock = industryCommandDock;
  if (!dock || !industryActivePrompt) return;
  const { step, values } = industryActivePrompt;

  dock.root.classList.add("has-pending");
  if (industryActivePrompt.type === "set-due-date") {
    const count = industryActivePrompt.targets?.length || 1;
    dock.pending.textContent = count > 1 ? `Set Due Date · ${count} selected` : "Set Due Date";
    dock.pending.hidden = false;
    dock.input.placeholder = "MM/DD/YYYY, this friday, +1w, +7d, or empty to clear…";
    dock.input.value = values.due || "";
    dock.scope.textContent = "↩ apply date · esc cancel";
    if (dock.footShortcuts) dock.footShortcuts.textContent = dock.scope.textContent;
    dock.input.focus({ preventScroll: true });
    if (dock.input.value) dock.input.select();
    return;
  }
  if (industryActivePrompt.type === "rename-deliverable") {
    dock.pending.textContent = "Rename Deliverable";
    dock.pending.hidden = false;
    dock.input.placeholder = "Enter new deliverable name…";
    dock.input.value = values.name || "";
    dock.scope.textContent = "↩ rename · esc cancel";
    if (dock.footShortcuts) dock.footShortcuts.textContent = dock.scope.textContent;
    dock.input.focus({ preventScroll: true });
    if (dock.input.value) dock.input.select();
    return;
  }
  if (industryActivePrompt.type === "timesheet-hours") {
    dock.pending.textContent = `Add to Timesheet · ${step + 1}/2 ${step === 0 ? "Hours" : "Date"}`;
    dock.pending.hidden = false;
    dock.input.placeholder = step === 0 ? "Hours to add (e.g. 2.5)…" : "Date (MM/DD/YYYY), or press Enter for today…";
    dock.input.value = step === 0 ? values.hours : values.date;
    dock.scope.textContent = step === 0 ? "↩ continue · esc cancel" : "↩ add hours · ⌫ back · esc cancel";
    if (dock.footShortcuts) dock.footShortcuts.textContent = dock.scope.textContent;
    dock.input.focus({ preventScroll: true });
    if (dock.input.value) dock.input.select();
    return;
  }
  if (step === 0) {
    dock.pending.textContent = "Add Deliverable · 1/2 Description";
    dock.pending.hidden = false;
    dock.input.placeholder = "Enter deliverable description (e.g. DD90) and press Enter…";
    dock.input.value = values.name || "";
    dock.scope.textContent = "Step 1 of 2: Description · ↩ continue · esc cancel";
    if (dock.footShortcuts) dock.footShortcuts.textContent = "↩ continue · esc cancel";
  } else if (step === 1) {
    dock.pending.textContent = "Add Deliverable · 2/2 Due Date";
    dock.pending.hidden = false;
    dock.input.placeholder = "Enter due date (MM/DD/YYYY) or press Enter to complete…";
    dock.input.value = values.due || "";
    dock.scope.textContent = "Step 2 of 2: Due Date · ↩ complete · ⌫ back · esc cancel";
    if (dock.footShortcuts) dock.footShortcuts.textContent = "↩ complete · ⌫ back · esc cancel";
  }
  dock.input.focus({ preventScroll: true });
  if (dock.input.value) {
    dock.input.select();
  }
}

function setPromptStep(stepIndex) {
  if (!industryActivePrompt) return;
  if (industryActivePrompt.saving) return;
  const lastStep = 1;
  industryActivePrompt.step = Math.max(0, Math.min(lastStep, stepIndex));
  renderPromptView();
  syncPromptInput();
}

function advancePromptStep(forcedValue) {
  const dock = industryCommandDock;
  if (!dock || !industryActivePrompt) return;
  const raw = String(forcedValue !== undefined ? forcedValue : dock.input.value).trim();
  if (industryActivePrompt.type === "timesheet-hours") {
    return advanceTimesheetHoursPrompt(raw);
  }
  if (industryActivePrompt.type === "set-due-date") {
    return advanceSetDueDatePrompt(raw);
  }
  if (industryActivePrompt.type === "rename-deliverable") {
    return advanceRenameDeliverablePrompt(raw);
  }
  const { step, values } = industryActivePrompt;

  if (step === 0) {
    if (!raw) {
      toast("Please enter a deliverable description.");
      dock.input.focus({ preventScroll: true });
      return;
    }
    values.name = raw;
    setPromptStep(1);
  } else if (step === 1) {
    if (!raw || raw.toLowerCase() === "skip" || raw.toLowerCase() === "none") {
      values.due = "";
      return completeAddDeliverablePrompt();
    }
    const d = parsePromptDate(raw);
    if (!d) {
      toast("Invalid date format. Use MM/DD/YYYY (or press Enter to complete).");
      return;
    }
    values.due = formatPromptDate(d);
    return completeAddDeliverablePrompt();
  }
}

async function completeAddDeliverablePrompt() {
  if (!industryActivePrompt) return;
  const { project, values } = industryActivePrompt;
  const name = String(values.name || "").trim() || "Deliverable";
  const due = String(values.due || "").trim();

  const deliverable = typeof createDeliverable === "function"
    ? createDeliverable({ name, due })
    : {
        id: "dlv-" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7),
        name,
        due,
        statuses: [],
        statusTags: [],
        attachments: [],
        noteItems: [],
        tasks: [],
      };

  if (!Array.isArray(project.deliverables)) {
    project.deliverables = [];
  }
  project.deliverables.push(deliverable);

  cancelCommandDockPrompt({ silent: true });

  if (typeof save === "function") {
    try {
      await save();
    } catch (err) {
      console.warn("Failed to save after adding deliverable:", err);
    }
  }

  if (typeof renderProjectsPreservingExpandedDeliverables === "function") {
    renderProjectsPreservingExpandedDeliverables();
  } else if (typeof render === "function") {
    render();
  }

  selectDeliverableForCommands(deliverable, project, { expand: false });
  setCommandDockExpanded(false);
  industryCommandDock?.input?.blur();
  toast(`Added deliverable "${name}" to ${getProjectShortName(project)}.`);
}

function cancelCommandDockPrompt({ silent = false } = {}) {
  const promptLabels = {
    "timesheet-hours": "Add to Timesheet",
    "set-due-date": "Set Due Date",
    "rename-deliverable": "Rename Deliverable",
    "add-deliverable": "Add Deliverable",
  };
  const promptLabel = promptLabels[industryActivePrompt?.type] || "Add Deliverable";
  if (industryActivePrompt?.saving && !silent) return;
  industryActivePrompt = null;
  const dock = industryCommandDock;
  if (!dock) return;

  if (dock.promptView) {
    dock.promptView.hidden = true;
    dock.promptView.innerHTML = "";
  }
  if (dock.columns) {
    dock.columns.hidden = false;
  }

  dock.pendingKey = null;
  dock.pendingLabel = "";
  dock.input.value = "";
  if (dock.footShortcuts) {
    dock.footShortcuts.textContent = "←→ ↑↓ move · ↩ run · # find a project · esc exit";
  }
  renderCommandDockItems();
  updateCommandDockContext();
  if (!silent) {
    toast(`Cancelled ${promptLabel}.`);
  }
  dock.input.focus({ preventScroll: true });
}

function handleCommandDockPromptKeydown(event) {
  const dock = industryCommandDock;
  if (!dock || !industryActivePrompt) return;

  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    dismissCommandDock();
    return;
  }
  if (event.key === "Backspace" && dock.input.value === "") {
    event.preventDefault();
    if (industryActivePrompt.step > 0) {
      setPromptStep(industryActivePrompt.step - 1);
    }
    return;
  }
  if (event.key === "ArrowLeft") {
    const isInput = event.target === dock.input;
    const atStart = !isInput || (dock.input.selectionStart === 0 && dock.input.selectionEnd === 0);
    if ((!isInput || dock.input.value === "" || atStart) && industryActivePrompt.step > 0) {
      event.preventDefault();
      setPromptStep(industryActivePrompt.step - 1);
      return;
    }
  }
  if (event.key === "ArrowRight") {
    const isInput = event.target === dock.input;
    const atEnd = !isInput || (dock.input.selectionStart === dock.input.value.length && dock.input.selectionEnd === dock.input.value.length);
    if (!isInput || dock.input.value === "" || atEnd) {
      if (industryActivePrompt.step > 0 || dock.input.value.trim()) {
        event.preventDefault();
        advancePromptStep();
        return;
      }
    }
  }
  if (event.key === "Enter") {
    event.preventDefault();
    advancePromptStep();
    return;
  }
  if (event.key === "Tab") {
    event.preventDefault();
    if (event.shiftKey) {
      if (industryActivePrompt.step > 0) {
        setPromptStep(industryActivePrompt.step - 1);
      }
    } else {
      advancePromptStep();
    }
    return;
  }
}

function handleCommandDockPromptInput() {
  if (!industryActivePrompt) return;
  const dock = industryCommandDock;
  if (!dock) return;
  const liveVal = dock.input.value.trim();
  const { step, values } = industryActivePrompt;

  const previewName = dock.promptView.querySelector('[data-preview="name"]');
  const previewDue = dock.promptView.querySelector('[data-preview="due"]');

  if (step === 0 && previewName) {
    previewName.textContent = liveVal || "Untitled";
  } else if (step === 1 && previewDue) {
    previewDue.textContent = liveVal || "—";
  }
}

function renderPromptView() {
  const dock = industryCommandDock;
  if (!dock || !industryActivePrompt) return;
  if (industryActivePrompt.type === "timesheet-hours") return renderTimesheetHoursPrompt();
  if (industryActivePrompt.type === "set-due-date") return renderSetDueDatePrompt();
  if (industryActivePrompt.type === "rename-deliverable") return renderRenameDeliverablePrompt();
  const { project, step, values } = industryActivePrompt;
  const host = dock.promptView;
  host.innerHTML = "";

  // 1. Header
  const header = el("div", { className: "cmd-prompt-header" });
  const title = el("div", { className: "cmd-prompt-title" });
  title.append(
    el("span", { className: "reg-kick cmd-prompt-tag", textContent: "Add Deliverable" }),
    el("span", {
      className: "cmd-prompt-project-name",
      textContent: `${project?.id ? project.id + " · " : ""}${getProjectShortName(project)}`,
    })
  );
  const cancelBtn = el("button", {
    type: "button",
    className: "cmd-prompt-cancel-btn",
    textContent: "✕ Cancel",
    title: "Cancel (Esc)",
  });
  cancelBtn.addEventListener("click", () => cancelCommandDockPrompt());
  header.append(title, cancelBtn);

  // 2. Stepper
  const stepper = el("div", { className: "cmd-prompt-stepper" });
  const stepsConfig = [
    { label: "Description", val: values.name },
    { label: "Due Date", val: values.due || "None" },
  ];
  stepsConfig.forEach((cfg, idx) => {
    if (idx > 0) {
      stepper.appendChild(el("span", { className: "cmd-prompt-step-divider", textContent: "›" }));
    }
    const stepEl = el("div", {
      className: `cmd-prompt-step${idx === step ? " is-active" : ""}${idx < step ? " is-completed" : ""}`,
      title: idx < step ? `Click to edit ${cfg.label}` : "",
    });
    const numEl = el("span", {
      className: "cmd-prompt-step-num",
      textContent: idx < step ? "✓" : String(idx + 1),
    });
    const infoEl = el("div", { className: "cmd-prompt-step-info" });
    infoEl.append(
      el("span", { className: "cmd-prompt-step-label", textContent: cfg.label }),
      el("span", {
        className: "cmd-prompt-step-val",
        textContent: idx < step ? cfg.val : idx === step ? "Active" : "Upcoming",
      })
    );
    stepEl.append(numEl, infoEl);
    if (idx < step) {
      stepEl.addEventListener("click", () => setPromptStep(idx));
    }
    stepper.appendChild(stepEl);
  });

  // 3. Body: Guide (left) & Preview (right)
  const body = el("div", { className: "cmd-prompt-body" });
  const guide = el("div", { className: "cmd-prompt-guide" });

  let instructionText = "";
  let subinstructionText = "";
  let chipsList = [];

  if (step === 0) {
    instructionText = "Enter a name or description for this deliverable.";
    subinstructionText = "e.g. DD90, 50% CD, Permit Set, Plan Check Responses, or select a preset below:";
    chipsList = [
      { label: "DD90", value: "DD90" },
      { label: "50% CD", value: "50% CD" },
      { label: "100% CD", value: "100% CD" },
      { label: "IFP", value: "IFP" },
      { label: "Plan Check Response", value: "Plan Check Response" },
      { label: "As-Built", value: "As-Built" },
    ];
  } else if (step === 1) {
    instructionText = "Enter the due date for this deliverable.";
    subinstructionText = "Format: MM/DD/YYYY (or pick a shortcut below). Press Enter to complete without a date:";
    chipsList = [
      { label: "This Friday", value: "this friday" },
      { label: "Next Friday", value: "next friday" },
      { label: "In 2 Weeks", value: "2 weeks" },
      { label: "End of Month", value: "end of month" },
      { label: "Today", value: "today" },
      { label: "Skip (No date)", value: "skip", isPrimary: true },
    ];
  }

  guide.append(
    el("div", { className: "cmd-prompt-instruction", textContent: instructionText }),
    el("div", { className: "cmd-prompt-subinstruction", textContent: subinstructionText }),
    el("div", { className: "cmd-prompt-chips-label", textContent: "Quick Suggestions" })
  );

  const chipsContainer = el("div", { className: "cmd-prompt-chips" });
  chipsList.forEach((chip) => {
    const chipBtn = el("button", {
      type: "button",
      className: `cmd-prompt-chip${chip.isPrimary ? " is-primary" : ""}`,
      textContent: chip.label,
    });
    chipBtn.addEventListener("click", () => {
      advancePromptStep(chip.value);
    });
    chipsContainer.appendChild(chipBtn);
  });
  guide.appendChild(chipsContainer);

  // Preview card
  const preview = el("div", { className: "cmd-prompt-preview" });
  preview.appendChild(el("div", { className: "cmd-prompt-preview-title", textContent: "Deliverable Preview" }));

  function createPreviewRow(label, initialVal, dataKey) {
    const row = el("div", { className: "cmd-prompt-preview-row" });
    row.append(
      el("span", { className: "cmd-prompt-preview-label", textContent: label }),
      el("span", { className: "cmd-prompt-preview-val", "data-preview": dataKey, textContent: initialVal })
    );
    return row;
  }

  preview.append(
    createPreviewRow("Deliverable", values.name || "Untitled", "name"),
    createPreviewRow("Project", getProjectShortName(project), "project"),
    createPreviewRow("Due Date", values.due || "—", "due"),
    createPreviewRow("Status", "In progress", "status")
  );

  body.append(guide, preview);
  host.append(header, stepper, body);
}

// Selection ---------------------------------------------------------------

function selectDeliverableForCommands(deliverable, project, { expand = false, focus = "" } = {}) {
  const dock = ensureCommandDock();
  const same = dock.deliverable === deliverable && dock.multi.length < 2;
  dock.deliverable = deliverable || null;
  dock.project = project || null;
  dock.multi = [];
  dock.anchor = deliverable ? { deliverable, project: project || null } : null;
  renderCommandDockItems();
  updateCommandDockContext();
  syncCommandDockSelection();

  if (dock.pendingKey && dock.deliverable) {
    const pending = dock.items.find((item) => item.key === dock.pendingKey);
    if (pending) {
      runCommandDockItem(pending);
      return;
    }
    dock.pendingKey = null;
    dock.pendingLabel = "";
    updateCommandDockContext();
  }

  if (expand) setCommandDockExpanded(true);
  if (focus) focusCommandDockGroup(focus);
  if (expand || focus || !same || document.activeElement !== dock.input) {
    dock.input.focus({ preventScroll: true });
  }
}

// Everything the next command acts on: the Ctrl/Shift-click selection when
// there is one, otherwise the single selected deliverable.
function getCommandDockTargets() {
  const dock = industryCommandDock;
  if (!dock) return [];
  if (dock.multi.length > 1) return dock.multi.slice();
  return dock.deliverable ? [{ deliverable: dock.deliverable, project: dock.project }] : [];
}

// Replaces the selection. `primary` (the row just clicked) stays the dock's
// deliverable/project so single-target code keeps working.
function setCommandDockTargets(entries, primary = null, { focus = true } = {}) {
  const dock = ensureCommandDock();
  const unique = [];
  entries.forEach((entry) => {
    if (!entry?.deliverable) return;
    if (unique.some((existing) => existing.deliverable === entry.deliverable)) return;
    unique.push({ deliverable: entry.deliverable, project: entry.project || null });
  });
  const lead =
    unique.find((entry) => entry.deliverable === primary?.deliverable) ||
    unique[unique.length - 1] ||
    null;
  dock.multi = unique.length > 1 ? unique : [];
  dock.deliverable = lead?.deliverable || null;
  dock.project = lead?.project || null;
  if (!lead) dock.anchor = null;
  // A command chosen before the rows waits for one row, not a group.
  if (dock.multi.length) {
    dock.pendingKey = null;
    dock.pendingLabel = "";
  }
  renderCommandDockItems();
  updateCommandDockContext();
  syncCommandDockSelection();
  if (focus) dock.input.focus({ preventScroll: true });
}

// Ctrl-click: add the row to the selection, or take it out.
function toggleDeliverableInSelection(deliverable, project) {
  const dock = ensureCommandDock();
  const current = getCommandDockTargets();
  const entry = { deliverable, project: project || null };
  if (current.some((existing) => existing.deliverable === deliverable)) {
    setCommandDockTargets(current.filter((existing) => existing.deliverable !== deliverable));
    return;
  }
  dock.anchor = entry;
  setCommandDockTargets([...current, entry], entry);
}

// Shift-click: select every row on screen from the anchor (the last row
// clicked without Shift) to this one.
function extendDeliverableSelectionTo(element, deliverable, project) {
  const dock = ensureCommandDock();
  const anchor = dock.anchor || (dock.deliverable ? { deliverable: dock.deliverable, project: dock.project } : null);
  const rows = [...document.querySelectorAll("#tbody .cmd-selectable, #projectsCardView .cmd-selectable")]
    .filter((node) => industrySelectableTargets.has(node) && node.getClientRects().length);
  const end = rows.indexOf(element);
  const start = anchor
    ? rows.findIndex((node) => industrySelectableTargets.get(node).deliverable === anchor.deliverable)
    : -1;
  if (start < 0 || end < 0) {
    selectDeliverableForCommands(deliverable, project);
    return;
  }
  const range = rows
    .slice(Math.min(start, end), Math.max(start, end) + 1)
    .map((node) => industrySelectableTargets.get(node));
  dock.anchor = anchor;
  setCommandDockTargets(range, { deliverable, project });
}

// Picking a project selects its latest visible deliverable for commands.
// Opening a project page points the command line at that project without
// taking focus from the editor or running a waiting command.
function syncCommandDockToProject(project) {
  if (!project) return;
  const dock = ensureCommandDock();
  if (dock.project === project && dock.multi.length < 2) return;
  const latest = getCommandDockProjectDeliverables(project)[0] || null;
  dock.project = project;
  dock.deliverable = latest;
  dock.multi = [];
  dock.anchor = latest ? { deliverable: latest, project } : null;
  renderCommandDockItems();
  updateCommandDockContext();
  syncCommandDockSelection();
}

function selectProjectForCommands(project, { expand = true } = {}) {
  const dock = ensureCommandDock();
  dock.project = project || null;
  dock.deliverable = null;
  dock.multi = [];
  dock.anchor = null;
  dock.input.value = "";
  const latest = getCommandDockProjectDeliverables(project)[0];
  if (latest) {
    selectDeliverableForCommands(latest, project, { expand });
    return;
  }
  renderCommandDockItems();
  updateCommandDockContext();
  syncCommandDockSelection();
  const pending = dock.items.find(item => item.key === dock.pendingKey);
  if (dock.project && pending?.scope === "project") {
    runCommandDockItem(pending);
    return;
  }
  if (expand) setCommandDockExpanded(true);
  const first = dock.items.findIndex((item) => item.kind === "deliverable");
  if (first >= 0) setCommandDockActive(first);
  dock.input.focus({ preventScroll: true });
}

// Steps back: deliverable → project → nothing.
function clearCommandDockSelection() {
  if (industryActivePrompt) {
    cancelCommandDockPrompt();
    return;
  }
  const dock = ensureCommandDock();
  dock.multi = [];
  dock.anchor = null;
  if (dock.deliverable) {
    dock.deliverable = null;
  } else {
    dock.project = null;
  }
  dock.input.value = "";
  renderCommandDockItems();
  updateCommandDockContext();
  syncCommandDockSelection();
}

// Re-applies the highlight after every render and drops selections whose
// records no longer exist.
function syncCommandDockSelection() {
  if (typeof updateProjectTutorialSelection === "function") updateProjectTutorialSelection();
  const dock = industryCommandDock;
  if (!dock) return;
  document
    .querySelectorAll(".reg-row.is-selected, .reg-line.is-selected, .plate-card.is-selected")
    .forEach((node) => node.classList.remove("is-selected"));
  if (dock.multi.length) {
    const kept = dock.multi.filter((entry) =>
      Array.isArray(db) && db.includes(entry.project) &&
      getCommandDockProjectDeliverables(entry.project, { includeAll: true }).includes(entry.deliverable)
    );
    if (kept.length !== dock.multi.length) {
      // Re-enters this function with only the surviving rows.
      setCommandDockTargets(kept, { deliverable: dock.deliverable }, { focus: false });
      return;
    }
  }
  if (dock.project && !(Array.isArray(db) && db.includes(dock.project))) {
    dock.project = null;
    dock.deliverable = null;
    renderCommandDockItems();
    updateCommandDockContext();
    return;
  }
  if (!dock.deliverable) return;
  const stillExists = getCommandDockProjectDeliverables(dock.project, { includeAll: true }).includes(dock.deliverable);
  if (!stillExists) {
    dock.deliverable = null;
    renderCommandDockItems();
    updateCommandDockContext();
    return;
  }
  getCommandDockTargets().forEach((entry) => {
    const id = String(entry.deliverable.id || "").trim();
    if (!id) return;
    document
      .querySelectorAll(`[data-deliverable-id="${CSS.escape(id)}"]`)
      .forEach((node) => {
        if (node.matches(".reg-row, .reg-line, .plate-card")) node.classList.add("is-selected");
      });
  });
}

function hasVisibleCommandBlockingOverlay() {
  if (document.querySelector("dialog[open]")) return true;
  if (typeof document.querySelectorAll !== "function") {
    const match = document.querySelector("[aria-modal='true'], details[open]");
    return Boolean(match && !match.hidden && !match.closest?.("[hidden], dialog:not([open])"));
  }
  return Array.from(document.querySelectorAll("[aria-modal='true'], details[open]")).some((node) => {
    if (!node || node.hidden) return false;
    if (node.closest?.("[hidden], dialog:not([open])")) return false;
    if (typeof node.getClientRects === "function" && !node.getClientRects().length) return false;
    return true;
  });
}

// Ctrl+K focuses the command line from anywhere on the Projects tab.
function bindCommandDockShortcut() {
  document.addEventListener("keydown", (event) => {
    // Let fields, editors, dialogs and native menu typeahead keep their input.
    if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key.length !== 1 || !event.key.trim()) return;
    if (document.body.dataset.activeTab !== "projects") return;
    const target = event.target;
    if (target?.isContentEditable || target?.closest?.(
      "input, textarea, select, [contenteditable]:not([contenteditable='false']), [role='textbox'], [role='combobox'], [role='menu'], [role='listbox']"
    )) return;
    if (hasVisibleCommandBlockingOverlay()) return;
    const dock = ensureCommandDock();
    if (!dock.root.getClientRects().length) return;
    event.preventDefault();
    // Starting from outside the input begins a fresh query, retaining context
    // until the user explicitly chooses another project.
    dock.input.value = event.key;
    setCommandDockExpanded(true);
    dock.input.focus({ preventScroll: true });
    dock.input.setSelectionRange(dock.input.value.length, dock.input.value.length);
    dock.input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  document.addEventListener("keydown", (event) => {
    if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k") return;
    if (document.querySelector("dialog[open]")) return;
    const target = event.target;
    if (
      target &&
      target !== industryCommandDock?.input &&
      (target.matches?.("input, textarea, select, [contenteditable='true']") ||
        target.isContentEditable)
    ) {
      return;
    }
    event.preventDefault();
    if (document.body.dataset.activeTab !== "projects") {
      document.querySelector('.main-tab-btn[data-tab="projects"]')?.click();
    }
    const dock = ensureCommandDock();
    if (document.activeElement === dock.input && dock.expanded) {
      setCommandDockExpanded(false);
      dock.input.blur();
      return;
    }
    setCommandDockExpanded(true);
    dock.input.focus({ preventScroll: true });
    dock.input.select();
  });
}

// ---------------------------------------------------------------------------
// List view: details panel for the selected row
// ---------------------------------------------------------------------------

// Wide windows only; narrower ones keep the command line as the one place to act.
let rowDetailMedia = null;
function getRowDetailMedia() {
  if (!rowDetailMedia && typeof window.matchMedia === "function") {
    rowDetailMedia = window.matchMedia("(min-width: 1200px)");
    const onChange = () => renderProjectsRowDetail();
    if (typeof rowDetailMedia.addEventListener === "function") {
      rowDetailMedia.addEventListener("change", onChange);
    } else if (typeof rowDetailMedia.addListener === "function") {
      rowDetailMedia.addListener(onChange);
    }
  }
  return rowDetailMedia;
}
const ROW_DETAIL_QUICK_KEYS = [
  "folder",
  "add-to-timesheet",
  "pin",
  "rename-deliverable",
  "duplicate-deliverable",
];

// The side details panel for the selected list row is turned off; the
// command line at the bottom stays the place to act on a selection.
const ROW_DETAIL_ENABLED = false;

function getRowDetailTarget() {
  if (!ROW_DETAIL_ENABLED) return null;
  const dock = industryCommandDock;
  if (!dock || projectsViewMode !== "list") return null;
  if (!getRowDetailMedia()?.matches) return null;
  const { deliverable, project } = dock;
  if (!deliverable || !project || dock.multi.length > 1) return null;
  if (!Array.isArray(db) || !db.includes(project)) return null;
  if (!getCommandDockProjectDeliverables(project, { includeAll: true }).includes(deliverable)) return null;
  return { deliverable, project };
}

function getRowDetailDueText(deliverable) {
  const dueStr = getEffectiveDueStr(deliverable);
  const due = parseDueStr(dueStr);
  if (!due) return { date: "No due date", context: "" };
  const days = isFinished(deliverable) ? null : industryDayDiff(due);
  let context = "";
  if (days !== null) {
    if (days > 1) context = `In ${industryRelativeDays(days)}`;
    else {
      const relative = industryRelativeDays(days);
      context = relative.charAt(0).toUpperCase() + relative.slice(1);
    }
  }
  return { date: humanDate(dueStr) || dueStr, context, late: days !== null && days < 0 };
}

// The command line's own actions for one deliverable, keyed by command, so
// panels and popovers run exactly what the command line runs (undo included).
function getDeliverableActionItems(deliverable, project) {
  const items = new Map();
  buildCommandDockGroups(deliverable, project, getCommandDockTargets()).forEach((group) => {
    group.items.forEach((item) => {
      if (!item.hidden && !items.has(item.key)) items.set(item.key, item);
    });
  });
  return items;
}

function runDeliverableActionItem(items, key) {
  const item = items.get(key);
  if (item) runCommandDockItem(item);
  return !!item;
}

function buildDeliverableStatusButtons(items, run) {
  const list = el("div", { className: "prd-statuses", "aria-label": "Status" });
  list.setAttribute("role", "group");
  items.forEach((item) => {
    if (item.kind !== "status") return;
    const button = el("button", {
      type: "button",
      className: `prd-status${item.checked ? " is-checked" : ""}`,
      textContent: item.label,
      "aria-pressed": item.checked ? "true" : "false",
    });
    button.addEventListener("click", () => run(item.key));
    list.appendChild(button);
  });
  return list;
}

// Selects a deliverable for the command line without moving keyboard focus.
function selectDeliverableQuietly(deliverable, project) {
  const dock = ensureCommandDock();
  dock.project = project || null;
  dock.deliverable = deliverable || null;
  dock.multi = [];
  dock.anchor = deliverable ? { deliverable, project: project || null } : null;
  renderCommandDockItems();
  updateCommandDockContext();
  syncCommandDockSelection();
}

// ---------------------------------------------------------------------------
// Project page: quick edit popover for a deliverable chip
// ---------------------------------------------------------------------------

let deliverableQuickPopover = null;

function closeDeliverableQuickPopover({ restoreFocus = true } = {}) {
  const state = deliverableQuickPopover;
  if (!state) return;
  deliverableQuickPopover = null;
  state.node.remove();
  document.removeEventListener("pointerdown", state.onOutside, true);
  window.removeEventListener("resize", state.onResize);
  if (restoreFocus) {
    if (state.anchor?.isConnected) {
      state.anchor.focus({ preventScroll: true });
      return;
    }
    const id = String(state.deliverable?.id || "");
    const chip = id
      ? document.querySelector(`#pageProjectStrip [data-deliverable-id="${CSS.escape(id)}"]`)
      : null;
    chip?.focus({ preventScroll: true });
  }
}

function openDeliverableQuickPopover(anchor, deliverable, project) {
  if (!anchor || !deliverable || !project) return;
  const wasOpenFor = deliverableQuickPopover?.deliverable;
  closeDeliverableQuickPopover({ restoreFocus: false });
  if (wasOpenFor === deliverable) {
    // A second click on the same chip closes it.
    anchor.focus({ preventScroll: true });
    return;
  }
  const rect = anchor.getBoundingClientRect();
  // Selecting re-renders the strip, so measure the chip first.
  selectDeliverableQuietly(deliverable, project);
  const items = getDeliverableActionItems(deliverable, project);
  const runAndClose = (key, { restoreFocus = true } = {}) => {
    closeDeliverableQuickPopover({ restoreFocus: false });
    runDeliverableActionItem(items, key);
    // The action re-renders the strip; put focus back on the new chip.
    if (restoreFocus) {
      const id = String(deliverable.id || "");
      const chip = id
        ? document.querySelector(`#pageProjectStrip [data-deliverable-id="${CSS.escape(id)}"]`)
        : null;
      chip?.focus({ preventScroll: true });
    }
  };

  const close = el("button", {
    type: "button",
    className: "icon-btn prd-close",
    "aria-label": "Close",
    title: "Close (Esc)",
    textContent: "×",
  });
  close.addEventListener("click", () => closeDeliverableQuickPopover());
  const due = getRowDetailDueText(deliverable);
  const changeDue = el("button", { type: "button", className: "btn btn-secondary prd-inline-btn", textContent: "Change" });
  changeDue.addEventListener("click", () => runAndClose("set-due-date", { restoreFocus: false }));
  const more = el("button", { type: "button", className: "btn btn-secondary prd-action prd-all" }, [
    el("span", { textContent: "All actions" }),
    el("kbd", { className: "prd-kbd", textContent: "Ctrl K" }),
  ]);
  more.addEventListener("click", () => {
    closeDeliverableQuickPopover({ restoreFocus: false });
    setCommandDockExpanded(true);
    industryCommandDock.input.focus({ preventScroll: true });
  });

  const cardTitle = anchor.closest(".plate-card")?.querySelector(".plate-title");
  const titleId = `ddp-title-${Date.now()}`;
  const node = el("div", { className: "deliverable-quick-popover", "aria-labelledby": titleId }, [
    el("header", { className: "prd-header" }, [
      el("div", { className: "prd-heading" }, [
        el("h2", { className: "prd-title", id: titleId, textContent: deliverable.name || "Untitled deliverable" }),
      ]),
      close,
    ]),
    el("section", { className: "prd-section" }, [
      el("h3", { className: "prd-label", textContent: "Due" }),
      el("div", { className: `prd-due${due.late ? " is-late" : ""}` }, [
        el("span", { className: "prd-due-date", textContent: due.date }),
        due.context ? el("span", { className: "prd-due-context", textContent: due.context }) : null,
        el("span", { className: "prd-spacer" }),
        changeDue,
      ].filter(Boolean)),
    ]),
    el("section", { className: "prd-section" }, [
      el("h3", { className: "prd-label", textContent: "Status" }),
      buildDeliverableStatusButtons(items, (key) => runAndClose(key)),
    ]),
    more,
  ]);
  node.setAttribute("role", "dialog");
  if (cardTitle) {
    const rename = el("button", {
      type: "button", className: "btn btn-secondary prd-action", textContent: "Rename",
    });
    const folder = el("button", {
      type: "button", className: "btn btn-secondary prd-action", textContent: plateFolderLabel(project),
    });
    rename.addEventListener("click", () => closeDeliverableQuickPopover({ restoreFocus: false }));
    attachDeliverableRename(cardTitle, deliverable, rename);
    folder.addEventListener("click", () => {
      closeDeliverableQuickPopover();
      void openProjectPathFolder(project);
    });
    more.before(el("div", { className: "prd-card-actions" }, [rename, folder]));
  }
  node.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeDeliverableQuickPopover();
    }
  });
  document.body.appendChild(node);

  // Below the chip, kept inside the window.
  const width = node.offsetWidth;
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
  node.style.left = `${Math.round(left)}px`;
  const top = rect.bottom + 6 + node.offsetHeight <= window.innerHeight - 8
    ? rect.bottom + 6 : Math.max(8, rect.top - node.offsetHeight - 6);
  node.style.top = `${Math.round(top)}px`;

  const onOutside = (event) => {
    if (node.contains(event.target)) return;
    if (anchor.contains(event.target) || event.target.closest?.("#pageProjectStrip .pps-deliverable")) return;
    closeDeliverableQuickPopover({ restoreFocus: false });
  };
  const onResize = () => closeDeliverableQuickPopover({ restoreFocus: false });
  document.addEventListener("pointerdown", onOutside, true);
  window.addEventListener("resize", onResize);
  deliverableQuickPopover = { node, anchor, deliverable, onOutside, onResize };
  node.querySelector(".prd-status.is-checked, .prd-status")?.focus({ preventScroll: true });
}

function renderProjectsRowDetail() {
  const aside = document.getElementById("projectsRowDetail");
  if (!aside) return;
  const split = document.getElementById("projectsListSplit");
  const target = getRowDetailTarget();
  if (!target) {
    if (!aside.hidden || aside.childElementCount) {
      aside.hidden = true;
      aside.replaceChildren();
    }
    split?.classList.remove("has-detail");
    return;
  }
  const { deliverable, project } = target;
  const dock = industryCommandDock;
  const items = getDeliverableActionItems(deliverable, project);
  const run = (key) => runDeliverableActionItem(items, key);
  const actionButton = (key, className = "btn btn-secondary") => {
    const item = items.get(key);
    if (!item) return null;
    const button = el("button", { type: "button", className, textContent: item.label });
    button.addEventListener("click", () => run(key));
    return button;
  };
  const section = (label, children) =>
    el("section", { className: "prd-section" }, [
      el("h3", { className: "prd-label", textContent: label }),
      ...children.filter(Boolean),
    ]);

  // Header: what is selected, and a way out.
  const close = el("button", {
    type: "button",
    className: "icon-btn prd-close",
    title: "Clear selection (Esc)",
    "aria-label": "Clear selection",
    textContent: "×",
  });
  close.addEventListener("click", () => clearCommandDockSelection());
  const projectLink = el("button", {
    type: "button",
    className: "prd-project",
    title: "Edit project",
    textContent: [String(project.id || "").trim(), String(project.name || "").trim()]
      .filter(Boolean).join(" · ") || "Project",
  });
  projectLink.addEventListener("click", () => {
    const idx = db.indexOf(project);
    if (idx >= 0) openEdit(idx, deliverable?.id || "");
  });
  const header = el("header", { className: "prd-header" }, [
    el("div", { className: "prd-heading" }, [
      el("h2", { className: "prd-title", textContent: deliverable.name || "Untitled deliverable" }),
      projectLink,
    ]),
    close,
  ]);

  // Due date.
  const due = getRowDetailDueText(deliverable);
  const dueRow = el("div", { className: `prd-due${due.late ? " is-late" : ""}` }, [
    el("span", { className: "prd-due-date", textContent: due.date }),
    due.context ? el("span", { className: "prd-due-context", textContent: due.context }) : null,
    el("span", { className: "prd-spacer" }),
  ].filter(Boolean));
  const changeDue = el("button", { type: "button", className: "btn btn-secondary prd-inline-btn", textContent: "Change" });
  changeDue.addEventListener("click", () => run("set-due-date"));
  dueRow.appendChild(changeDue);

  // Status: one button per status, the current one pressed.
  const statusList = buildDeliverableStatusButtons(items, run);

  // Notes: the deliverable's own note items, pinned first.
  const notes = (Array.isArray(deliverable.noteItems) ? deliverable.noteItems : [])
    .filter((note) => String(note?.text || "").trim())
    .sort((a, b) => Number(b?.pinned === true) - Number(a?.pinned === true));
  const noteList = notes.length
    ? el("ul", { className: "prd-notes" },
        notes.slice(0, 4).map((note) =>
          el("li", { className: `prd-note${note.pinned ? " is-pinned" : ""}`, textContent: String(note.text).trim() })
        ))
    : el("p", { className: "prd-empty", textContent: "No notes on this deliverable." });
  const notesMore = notes.length > 4
    ? el("p", { className: "prd-empty", textContent: `${notes.length - 4} more in editor` })
    : null;
  const openNotes = actionButton("notes", "btn btn-secondary prd-inline-btn");

  // Other actions, then everything else through the command line.
  const quick = el("div", { className: "prd-actions" },
    ROW_DETAIL_QUICK_KEYS.map((key) => actionButton(key, "btn btn-secondary prd-action")).filter(Boolean));
  const allActions = el("button", { type: "button", className: "btn btn-secondary prd-action prd-all" }, [
    el("span", { textContent: "All actions" }),
    el("kbd", { className: "prd-kbd", textContent: "Ctrl K" }),
  ]);
  allActions.addEventListener("click", () => {
    setCommandDockExpanded(true);
    dock.input.focus({ preventScroll: true });
  });
  quick.appendChild(allActions);

  const remove = actionButton("delete", "btn prd-delete");

  aside.replaceChildren(...[
    header,
    section("Due", [dueRow]),
    section("Status", [statusList]),
    section(notes.length ? `Notes (${notes.length})` : "Notes", [noteList, notesMore, openNotes]),
    section("Actions", [quick]),
    remove ? el("div", { className: "prd-danger" }, [remove]) : null,
  ].filter(Boolean));
  aside.hidden = false;
  split?.classList.add("has-detail");
}

// ---------------------------------------------------------------------------
// Chrome: footer and wiring
// ---------------------------------------------------------------------------

function refreshDeadlineShortcuts() {
  const group = document.querySelector("#projectsFilterControls .deadline-shortcuts");
  if (!group || projectsViewMode !== "list") return;
  group.hidden = areProjectFiltersPausedForSearch();
  if (group.hidden) return;
  const buttons = Array.from(group.querySelectorAll("[data-period]"));
  const counts = new Map(buttons.map(button => [button.dataset.period, 0]));
  const now = new Date();
  for (const project of db) {
    for (const item of getProjectDeliverables(project)) {
      if (!matchesProjectStatusFilter(item, statusFilter)) continue;
      const due = parseDueStr(getEffectiveDueStr(item, now));
      for (const [period, total] of counts) {
        if (matchesDeadlinePeriod(item, period, due, now)) counts.set(period, total + 1);
      }
    }
  }
  for (const button of buttons) {
    const period = button.dataset.period;
    button.setAttribute("aria-pressed", String(period === dueFilter));
    button.querySelector("span").textContent = counts.get(period);
  }
}

function updateProjectsIndustryChrome() {
  refreshDeadlineShortcuts();
  const footer = document.getElementById("registerFooter");
  if (footer) footer.hidden = projectsViewMode !== "list";
  // Projects and deliverables change with every render; rebuild the dock's
  // target list immediately only while expanded, otherwise defer until opened.
  if (industryCommandDock && !industryActivePrompt) {
    if (industryCommandDock.expanded) {
      renderCommandDockItems();
    } else {
      industryCommandDock.dirty = true;
    }
  }
  // The board renders after this call inside render(); re-apply the highlight
  // once it has.
  if (projectsViewMode === "card") {
    requestAnimationFrame(syncCommandDockSelection);
  }
  if (typeof renderProjectsRowDetail === "function") renderProjectsRowDetail();
}

document.addEventListener("DOMContentLoaded", () => {
  ensureCommandDock();
  bindCommandDockShortcut();
  const panel = document.getElementById("projects-panel");
  const toolbar = panel?.querySelector(".panel-toolbar");
  const filters = document.getElementById("projectsFilterControls");
  filters?.querySelector(".deadline-shortcuts")?.addEventListener("click", event => {
    const button = event.target.closest("[data-period]");
    if (!button || areProjectFiltersPausedForSearch()) return;
    const period = button.dataset.period;
    setProjectsFilterValue("timeframe", dueFilter === period ? "all" : period);
    render();
  });
  if (toolbar && filters) {
    const search = toolbar.querySelector(".nav-search");
    const actions = toolbar.querySelector(".toolbar-actions");
    if (search) filters.prepend(search);
    if (actions) filters.appendChild(actions);
    toolbar.hidden = true;
    // The original toolbar no longer occupies space. Recalculate after the
    // controls move and whenever search or a wrapped filter changes height.
    if (typeof ResizeObserver !== "undefined") {
      new ResizeObserver(updateStickyOffsets).observe(filters);
    } else {
      updateStickyOffsets();
    }
  }

});
