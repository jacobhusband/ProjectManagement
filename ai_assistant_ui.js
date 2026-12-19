(() => {
  "use strict";

  // ACIES Project Management — Local AI Assistant UI
  // Integrates Claude Code, Codex CLI, and Antigravity CLI with live context
  // of all projects, deliverables, due dates, notes, and timesheets.

  const STORAGE_AGENT_KEY = "acies_ai_assistant_agent_v1";

  // What a chat can attach as context. Mirrors CONTEXT_SOURCES in local_agent_service.py.
  const CONTEXT_SOURCE_DEFS = [
    { key: "deliverables", icon: "📋", label: "Deliverables & notes", hint: "Deliverables, tasks, project notes, and pages" },
    { key: "emails", icon: "✉️", label: "Emails", hint: "Recent Outlook emails: the project's last 30 days, or your last 7 days" },
    { key: "folder", icon: "📂", label: "Project folder", hint: "Lets the agent read files in the project's folder", needsFolder: true },
    { key: "timesheets", icon: "⏱️", label: "Timesheets", hint: "Recent timesheet hours" },
    { key: "notes", icon: "🗒️", label: "Global notes", hint: "Your pages and scratchpad" },
  ];
  const CONTEXT_PRESETS = [
    { id: "message", label: "💬 Message only", sources: [] },
    { id: "deliverables_emails", label: "📋 Deliverables + emails", sources: ["deliverables", "emails"] },
    { id: "folder", label: "📂 Folder only", sources: ["folder"], needsFolder: true },
    { id: "folder_emails", label: "📂 Folder + emails", sources: ["folder", "emails"], needsFolder: true },
    { id: "everything", label: "🧠 Everything", sources: ["deliverables", "emails", "folder", "timesheets", "notes"] },
  ];
  // A chat starts with no extra context: just the selected project's folder, when
  // there is one. The user adds anything else from the + Context menu.
  const DEFAULT_CONTEXT_SOURCES = ["folder"];
  // What chats saved before per-source context attached when context was on.
  const LEGACY_CONTEXT_SOURCES = ["deliverables", "timesheets", "notes"];
  const STORAGE_WIDTH_KEY = "acies_ai_assistant_width_v1"; // legacy: width only
  const STORAGE_LAYOUT_KEY = "acies_ai_assistant_layout_v1";
  const STORAGE_POPOUT_GEOMETRY_KEY = "acies_ai_assistant_popout_geometry_v1";
  const POPOUT_HANDOFF_KEY = "acies_ai_assistant_popout_handoff_v1"; // browser fallback only
  const POPOUT_PAGE = "ai_assistant_popout.html";
  const POLL_INTERVAL_MS = 260;

  // True inside ai_assistant_popout.html, the assistant's own window.
  const IS_POPOUT = document.documentElement.classList.contains("ai-popout-root");

  // Panel layout (main window only). "dock" reserves the panel's width so the
  // page reflows beside it; "float" slides over the page. Docking needs room
  // for both, otherwise the panel floats until the window is wide enough.
  const MIN_PANEL_WIDTH = 320;
  const MIN_PAGE_WIDTH = 600;
  const WIDTH_PRESETS = [
    { id: "compact", label: "Compact", width: 380 },
    { id: "standard", label: "Standard", width: 460 },
    { id: "wide", label: "Wide", width: 680 },
  ];
  const layout = { mode: "dock", width: 460, expanded: false };

  const THINKING_PHRASES = [
    "Reading your project schedule…",
    "Checking deliverables & due dates…",
    "Scanning project notes & tasks…",
    "Reviewing recent timesheets…",
    "Connecting the dots…",
    "Drafting response…",
  ];

  const state = {
    open: false,
    initialized: false,
    agents: [],
    chosenAgentKind: "codex",
    needsSignIn: false,
    busy: false,
    activeRunId: null,
    pollTimer: null,
    thinkingTimer: null,
    thinkingIndex: 0,
    messages: [], // { role: 'user'|'assistant'|'system', text, agentDisplayName, tags, images, elapsedSeconds, proposals, isError, isAuthError, activity }
    focusProjectId: "",
    focusDeliverableId: "",
    focusDeliverableName: "",
    manualScopeOverride: false,
    manualContextOverride: false,
    // Context attached to the chat ({ deliverables, emails, folder, timesheets, notes }).
    // All off = message only: just the message and attachments, fewest input tokens.
    contextSources: defaultContextSources(),
    emailAccess: null, // { desktopOutlook, agents: { codex|claude|antigravity: { available, via, message } } }
    emailAccessLoading: false,
    pendingImages: [], // { id, path, name, dataUrl }
    pendingFiles: [], // { id, path, name, size, uploading } — emails, PDFs, Office docs, text
    historyViewOpen: false,
    integrationsViewOpen: false,
    integrationsStatus: null,
    integrationsLoading: false,
    historySessions: [],
    historyQuery: "",
    scopeMenuOpen: false, // header menu: project, deliverable, and context
    agentMenuOpen: false,
    moreMenuOpen: false,
    layoutMenuOpen: false,
    lastContextInfo: null,
    lastQuickCommand: "",
    chats: new Map(), // chatId -> ChatThread
    activeChatId: "",
    // Main window: the chats currently live in the pop-out window.
    poppedOut: false,
    remoteStatus: null, // { running, unread } reported by the pop-out
    // Pop-out window: keep-on-top pin, and whether it is handing chats back.
    popoutOnTop: false,
    dockingBack: false,
  };

  let popoutProjects = []; // pop-out window: read-only copy of tasks.json
  let popoutWindowRef = null; // main window, browser fallback: the window.open() handle

  let activeAssistantNodes = null;
  let activeAssistantChatId = "";

  function makeContextSources(keys) {
    const set = new Set(Array.isArray(keys) ? keys : []);
    const out = {};
    for (const def of CONTEXT_SOURCE_DEFS) out[def.key] = set.has(def.key);
    return out;
  }

  function normalizeContextSources(value) {
    if (Array.isArray(value)) return makeContextSources(value);
    if (value && typeof value === "object") {
      return makeContextSources(CONTEXT_SOURCE_DEFS.map((d) => d.key).filter((k) => value[k]));
    }
    return null;
  }

  // Chats saved before per-source context only had an on/off flag and a folder flag.
  function contextSourcesFromLegacy(seed) {
    if (seed && seed.includeWorkspaceContext === false) return makeContextSources([]);
    const keys = LEGACY_CONTEXT_SOURCES.slice();
    if (seed?.includeProjectFolder) keys.push("folder");
    return makeContextSources(keys);
  }

  function defaultContextSources() {
    return makeContextSources(DEFAULT_CONTEXT_SOURCES);
  }

  function focusedProjectFolder(project) {
    if (!project) return "";
    return String((project.workLocally && project.localProjectPath) || project.path || project.localProjectPath || "").trim();
  }

  // The sources that actually apply right now (folder needs a focused project with a
  // folder; emails need a way for the selected agent to read Outlook).
  function activeContextSourceKeys(sources = state.contextSources, focused = getFocusedProject()) {
    const hasFolder = Boolean(focusedProjectFolder(focused));
    return CONTEXT_SOURCE_DEFS.filter(
      (d) => sources?.[d.key] && (!d.needsFolder || hasFolder) && (d.key !== "emails" || !emailsBlockedForAgent())
    ).map((d) => d.key);
  }

  // Email access per agent, from ai_agent_get_email_access: { available, via, message }.
  // Unknown (not checked yet) counts as allowed; the app re-checks when the menu opens.
  function emailAccessFor(kind = state.chosenAgentKind) {
    return state.emailAccess?.agents?.[kind] || null;
  }

  function emailsBlockedForAgent(kind = state.chosenAgentKind) {
    const access = emailAccessFor(kind);
    return Boolean(access && !access.available);
  }

  function agentDisplayNameFor(kind) {
    const found = state.agents.find((a) => a.kind === kind);
    if (found?.displayName) return found.displayName;
    return { codex: "Codex CLI", claude: "Claude Code", antigravity: "Antigravity" }[kind] || "This model";
  }

  function emailSourceHint(kind = state.chosenAgentKind) {
    const access = emailAccessFor(kind);
    if (!access) {
      return state.emailAccessLoading ? "Checking Outlook access…" : CONTEXT_SOURCE_DEFS.find((d) => d.key === "emails").hint;
    }
    if (access.available) {
      return access.via === "codex_connector"
        ? "Read through Codex's Outlook connector (desktop Outlook isn't reachable)"
        : CONTEXT_SOURCE_DEFS.find((d) => d.key === "emails").hint;
    }
    const others = Object.entries(state.emailAccess?.agents || {})
      .filter(([k, a]) => k !== kind && a?.available)
      .map(([k]) => agentDisplayNameFor(k));
    const reason = String(access.message || "Desktop Outlook isn't reachable.").replace(/\.$/, "");
    return `${agentDisplayNameFor(kind)} can't read your Outlook here: ${reason}.${
      others.length ? ` Switch to ${others.join(" or ")} for emails.` : ""
    }`;
  }

  // Quick actions that are about reading the user's mail: no point running them
  // with a model that can't see Outlook. (Drafting an email doesn't need to read any.)
  const EMAIL_READING_COMMANDS = new Set(["check_email_deliverables", "fill_timesheet_today"]);

  function quickCommandBlockedReason(commandId, kind = state.chosenAgentKind) {
    return EMAIL_READING_COMMANDS.has(commandId) && emailsBlockedForAgent(kind) ? emailSourceHint(kind) : "";
  }

  let emailAccessPromise = null;

  function refreshEmailAccess({ force = false } = {}) {
    const bridge = api();
    if (!bridge?.ai_agent_get_email_access) return Promise.resolve();
    if (emailAccessPromise) return emailAccessPromise;
    state.emailAccessLoading = true;
    if (state.scopeMenuOpen) renderScopeMenuSections();
    emailAccessPromise = (async () => {
      try {
        const res = await bridge.ai_agent_get_email_access(Boolean(force));
        if (res?.status === "ok") state.emailAccess = res;
      } catch (err) {
        console.error("[ai-assistant] email access check failed", err);
      } finally {
        state.emailAccessLoading = false;
        emailAccessPromise = null;
        refreshScopeHeader();
        if (state.messages.length === 0) renderEmptyState();
      }
    })();
    return emailAccessPromise;
  }

  function makeChatId() {
    return `chat_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  }

  function createChatThread(seed = {}) {
    const id = seed.id || makeChatId();
    const focusProjectId = seed.focusProjectId || "";
    const focusDeliverableId = focusProjectId ? seed.focusDeliverableId || "" : "";
    const focusDeliverableName = focusDeliverableId ? seed.focusDeliverableName || "" : "";
    const explicitSources =
      normalizeContextSources(seed.contextSources) ||
      ("includeWorkspaceContext" in seed || "includeProjectFolder" in seed
        ? contextSourcesFromLegacy(seed)
        : null);
    const chat = {
      id,
      title: seed.title || "New chat",
      agentKind: seed.agentKind || state.chosenAgentKind || "codex",
      agentDisplayName: seed.agentDisplayName || "",
      focusProjectId,
      focusDeliverableId,
      focusDeliverableName,
      contextSources: explicitSources || defaultContextSources(),
      allowOutputWrites: Boolean(seed.allowOutputWrites),
      manualScopeOverride: Boolean(seed.manualScopeOverride),
      manualContextOverride: Boolean(seed.manualContextOverride),
      messages: Array.isArray(seed.messages) ? seed.messages : [],
      busy: false,
      cancelRequested: false,
      activeRunId: null,
      streamText: "",
      activity: [],
      elapsedSeconds: 0,
      thinkingIndex: 0,
      lastQuickCommand: seed.lastQuickCommand || "",
      unread: false,
      hasError: false,
    };
    state.chats.set(id, chat);
    return chat;
  }

  function getActiveChat() {
    if (state.activeChatId && state.chats.has(state.activeChatId)) {
      return state.chats.get(state.activeChatId);
    }
    const created = createChatThread({
      focusProjectId: state.focusProjectId,
      focusDeliverableId: state.focusDeliverableId,
      focusDeliverableName: state.focusDeliverableName,
      contextSources: { ...state.contextSources },
      manualScopeOverride: state.manualScopeOverride,
      manualContextOverride: state.manualContextOverride,
    });
    state.activeChatId = created.id;
    syncViewStateFromChat(created);
    return created;
  }

  function syncViewStateFromChat(chat) {
    if (!chat) return;
    state.messages = chat.messages;
    state.busy = chat.busy;
    state.activeRunId = chat.activeRunId;
    state.focusProjectId = chat.focusProjectId;
    state.focusDeliverableId = chat.focusDeliverableId;
    state.focusDeliverableName = chat.focusDeliverableName;
    state.contextSources = { ...(chat.contextSources || defaultContextSources()) };
    state.manualScopeOverride = chat.manualScopeOverride;
    state.manualContextOverride = Boolean(chat.manualContextOverride);
    state.lastQuickCommand = chat.lastQuickCommand || "";
  }

  function syncActiveChatScopeFromView() {
    const chat = state.chats.get(state.activeChatId);
    if (!chat) return;
    chat.focusProjectId = state.focusProjectId;
    chat.focusDeliverableId = state.focusDeliverableId;
    chat.focusDeliverableName = state.focusDeliverableName;
    chat.contextSources = { ...state.contextSources };
    chat.manualScopeOverride = state.manualScopeOverride;
    chat.manualContextOverride = state.manualContextOverride;
  }

  function getRunningChats() {
    const out = [];
    for (const c of state.chats.values()) {
      if (c.busy) out.push(c);
    }
    return out;
  }

  function getUnreadChats() {
    const out = [];
    for (const c of state.chats.values()) {
      if (c.unread) out.push(c);
    }
    return out;
  }

  function renderActiveChatsBar() {
    const bar = byId("aiActiveChatsBar");
    if (!bar) return;

    const chats = Array.from(state.chats.values());
    const runningCount = chats.filter((c) => c.busy).length;
    const show = chats.length > 1 || runningCount > 0;
    bar.hidden = !show;
    if (!show) {
      bar.textContent = "";
      return;
    }

    bar.textContent = "";
    for (const chat of chats) {
      const isCurrent = chat.id === state.activeChatId && !state.historyViewOpen && !state.integrationsViewOpen;
      const dotClass = chat.busy
        ? "ai-chat-tab-dot is-running"
        : chat.hasError
          ? "ai-chat-tab-dot is-error"
          : chat.unread
            ? "ai-chat-tab-dot is-unread"
            : "ai-chat-tab-dot";

      const children = [
        el("span", { className: dotClass }),
        el("span", { className: "ai-chat-tab-title", textContent: chat.title || "New chat" }),
      ];

      if (chat.busy && chat.elapsedSeconds > 0) {
        children.push(
          el("span", {
            className: "ai-chat-tab-time",
            textContent: `${chat.elapsedSeconds.toFixed(0)}s`,
          })
        );
      }

      if (!chat.busy && chats.length > 1) {
        const closeBtn = el("button", {
          type: "button",
          className: "ai-chat-tab-close",
          title: "Close tab (saved in history)",
          "aria-label": "Close chat tab",
          textContent: "✕",
        });
        closeBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          closeChatTab(chat.id);
        });
        children.push(closeBtn);
      }

      const pill = el(
        "div",
        {
          role: "tab",
          tabindex: "0",
          className: `ai-chat-tab-pill${isCurrent ? " is-active" : ""}`,
          title: chat.busy
            ? `${chat.title} — running in background (${chat.agentDisplayName || "AI"})`
            : `${chat.title} (${chat.messages.length} msgs)`,
        },
        children
      );
      pill.addEventListener("click", () => switchToChat(chat.id));
      pill.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          switchToChat(chat.id);
        }
      });
      bar.appendChild(pill);
    }

    const newBtn = el("button", {
      type: "button",
      className: "ai-chat-tab-new",
      title: "Start another chat in parallel",
      "aria-label": "New parallel chat",
      textContent: "+",
    });
    newBtn.addEventListener("click", () => void startNewChat());
    bar.appendChild(newBtn);
  }

  function switchToChat(chatId) {
    const chat = state.chats.get(chatId);
    if (!chat) return;
    state.activeChatId = chat.id;
    chat.unread = false;
    state.historyViewOpen = false;
    state.integrationsViewOpen = false;
    byId("aiHistoryBtn")?.classList.remove("is-active");
    byId("aiIntegrationsBtn")?.classList.remove("is-active");
    syncViewStateFromChat(chat);

    if (chat.busy) {
      activeAssistantNodes = createLiveAssistantRow(chat.agentDisplayName || getSelectedAgent().displayName, chat);
      activeAssistantChatId = chat.id;
    } else {
      activeAssistantNodes = null;
      activeAssistantChatId = "";
    }

    refreshScopeHeader();
    updateAgentHeader();
    updateSendButton();
    renderActiveChatsBar();
    renderTranscript();
    scrollTranscriptToBottom(true);
    if (!chat.busy) byId("aiChatInput")?.focus();
  }

  function closeChatTab(chatId) {
    const chat = state.chats.get(chatId);
    if (!chat || chat.busy) return;
    state.chats.delete(chatId);
    if (state.activeChatId === chatId) {
      const remaining = Array.from(state.chats.values());
      if (remaining.length) {
        switchToChat(remaining[remaining.length - 1].id);
      } else {
        const fresh = createChatThread();
        switchToChat(fresh.id);
      }
    } else {
      renderActiveChatsBar();
      updateAgentHeader();
    }
  }

  const byId = (id) => document.getElementById(id);

  function api() {
    return window.pywebview?.api || null;
  }

  function getProjectsDb() {
    if (IS_POPOUT) return popoutProjects;
    if (typeof db !== "undefined" && Array.isArray(db)) return db;
    if (Array.isArray(window.__aiAssistantTestDb)) return window.__aiAssistantTestDb;
    return [];
  }

  function notify(msg, duration = 3800) {
    if (typeof toast === "function") {
      toast(msg, duration);
      return;
    }
    if (typeof window.toast === "function") {
      window.toast(msg, duration);
      return;
    }
    if (IS_POPOUT) {
      showPopoutToast(msg, duration);
      return;
    }
    console.info("[ai-assistant]", msg);
  }

  // The pop-out window has no app toast, so it gets a small one of its own.
  function showPopoutToast(msg, duration) {
    let host = byId("aiPopoutToast");
    if (!host) {
      host = el("div", { id: "aiPopoutToast", className: "ai-popout-toast", role: "status", "aria-live": "polite" });
      document.body.appendChild(host);
    }
    host.textContent = String(msg || "");
    host.classList.add("is-visible");
    window.clearTimeout(showPopoutToast.timer);
    showPopoutToast.timer = window.setTimeout(() => host.classList.remove("is-visible"), duration);
  }

  // Intake proposals and timesheets live in the main window. From the pop-out,
  // these requests are passed across instead.
  function openIntakeProposals() {
    if (IS_POPOUT) {
      void sendToMainWindow("openIntakeProposals");
      return;
    }
    window.aciesIntakeProposals?.open?.();
  }

  async function refreshIntakeProposals() {
    if (IS_POPOUT) {
      void sendToMainWindow("refreshIntakeProposals");
      return;
    }
    await window.aciesIntakeProposals?.refresh?.({ silent: true });
  }

  function openTimesheetsTab() {
    if (IS_POPOUT) {
      void sendToMainWindow("openTimesheets");
      return;
    }
    document.querySelector('.main-tab-btn[data-tab="timesheets"]')?.click();
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null) continue;
      if (k === "className") node.className = v;
      else if (k === "textContent") node.textContent = v;
      else if (k === "hidden") node.hidden = Boolean(v);
      else if (k === "disabled") node.disabled = Boolean(v);
      else if (k.startsWith("data-")) node.setAttribute(k, String(v));
      else if (k === "title" || k === "type" || k === "placeholder" || k === "src" || k === "alt" || k === "href" || k === "target" || k === "rel" || k === "role") {
        node.setAttribute(k, String(v));
      } else if (k.startsWith("aria-")) {
        node.setAttribute(k, String(v));
      } else {
        node[k] = v;
      }
    }
    for (const child of Array.isArray(children) ? children : [children]) {
      if (child === undefined || child === null || child === false) continue;
      if (typeof child === "string") node.appendChild(document.createTextNode(child));
      else node.appendChild(child);
    }
    return node;
  }

  function getSelectedAgent() {
    const found = state.agents.find((a) => a.kind === state.chosenAgentKind);
    if (found) return found;
    if (state.agents.length) return state.agents[0];
    return {
      kind: "codex",
      displayName: "Codex CLI",
      executablePath: "",
      isInstalled: false,
      isCliHeadless: true,
      loginHint: "codex login",
    };
  }

  function getFocusedProject() {
    if (!state.focusProjectId) return null;
    const target = String(state.focusProjectId).trim().toLowerCase();
    return getProjectsDb().find((p) => String(p?.id || "").trim().toLowerCase() === target) || null;
  }

  function formatProjectShortLabel(proj) {
    if (!proj) return "";
    const id = String(proj.id || "").trim();
    const nick = String(proj.nick || "").trim();
    const name = String(proj.name || "").trim();
    return [id, nick || name].filter(Boolean).join(" · ");
  }

  function formatRelativeTime(iso) {
    if (!iso) return "";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return "";
    const diffMs = Date.now() - dt.getTime();
    const mins = Math.floor(diffMs / 60000);
    if (mins < 1) return "just now";
    if (mins < 60) return `${mins}m ago`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return `${hrs}h ago`;
    const days = Math.floor(hrs / 24);
    if (days < 7) return `${days}d ago`;
    return dt.toLocaleDateString();
  }

  function copyToClipboard(text) {
    if (!text) return Promise.resolve(false);
    if (navigator.clipboard?.writeText) {
      return navigator.clipboard.writeText(text).then(() => true).catch(() => false);
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return Promise.resolve(ok);
    } catch {
      return Promise.resolve(false);
    }
  }

  // =========================================================================
  //  Safe DOM-based Markdown Renderer (CSP & XSS safe)
  // =========================================================================

  // file:///P:/Folder%20Name/file.xlsx#L10-L20 -> P:\Folder Name\file.xlsx
  // file://server/share/x                      -> \\server\share\x
  function isLocalFilesystemPath(str) {
    const s = String(str || "").trim();
    return /^[A-Za-z]:[\\/]/.test(s) || /^\\\\[^\\\s]+\\[^\\\s]/.test(s);
  }

  function fileUrlToLocalPath(url) {
    const raw = String(url || "").trim();
    if (isLocalFilesystemPath(raw)) {
      return raw.replace(/\//g, "\\");
    }
    let rest = raw.replace(/^file:/i, "");
    const hashIdx = rest.indexOf("#");
    if (hashIdx >= 0) rest = rest.slice(0, hashIdx);
    let decoded;
    try {
      decoded = decodeURIComponent(rest);
    } catch {
      decoded = rest;
    }
    if (/^\/\/\/[A-Za-z]:/.test(decoded)) decoded = decoded.slice(3);
    else if (/^\/\/[^/]/.test(decoded)) decoded = "\\\\" + decoded.slice(2);
    else if (/^\/[A-Za-z]:/.test(decoded)) decoded = decoded.slice(1);
    return decoded.replace(/\//g, "\\");
  }

  function makeLocalFileLink(label, url) {
    const localPath = fileUrlToLocalPath(url);
    const link = el("a", {
      href: "#",
      className: "ai-md-file-link",
      title: localPath,
    });
    appendInlineMarkdown(link, label, { inLink: true });
    link.addEventListener("click", async (event) => {
      event.preventDefault();
      const bridge = api();
      if (!bridge?.open_path) {
        notify("Opening files works only in the desktop app.");
        return;
      }
      try {
        const res = await bridge.open_path(localPath);
        if (res?.status === "error") notify(`Could not open ${localPath}: ${res.message || "unknown error"}`);
      } catch (err) {
        notify(`Could not open ${localPath}: ${err?.message || err}`);
      }
    });
    return link;
  }

  function findInlineClose(str, fromIdx, marker) {
    const len = str.length;
    const mLen = marker.length;
    let i = fromIdx;
    while (i <= len - mLen) {
      const ch = str[i];
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "`") {
        const endCode = str.indexOf("`", i + 1);
        if (endCode > i) {
          i = endCode + 1;
          continue;
        }
      }
      if (marker === "*" && str.startsWith("**", i)) {
        const endBold = findInlineClose(str, i + 2, "**");
        if (endBold >= 0) {
          i = endBold + 2;
          continue;
        }
      }
      if (str.startsWith(marker, i)) {
        if (marker === "*" && str.startsWith("**", i)) {
          i += 1;
          continue;
        }
        if (i > fromIdx && !/\s/.test(str[i - 1])) {
          return i;
        }
      }
      i += 1;
    }
    return -1;
  }

  function parseMarkdownLinkAt(str, startIdx) {
    if (str[startIdx] !== "[") return null;
    let i = startIdx + 1;
    let bracketDepth = 1;
    while (i < str.length && bracketDepth > 0) {
      const ch = str[i];
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "`") {
        const endCode = str.indexOf("`", i + 1);
        if (endCode > i) {
          i = endCode + 1;
          continue;
        }
      }
      if (ch === "[") bracketDepth += 1;
      else if (ch === "]") bracketDepth -= 1;
      if (bracketDepth > 0) i += 1;
    }
    if (bracketDepth !== 0 || str[i] !== "]") return null;
    const label = str.slice(startIdx + 1, i);
    if (!label || str[i + 1] !== "(") return null;

    const urlStart = i + 2;
    let url = "";
    let endIdx = -1;

    if (str[urlStart] === "<") {
      const gtIdx = str.indexOf(">", urlStart + 1);
      if (gtIdx > urlStart && str[gtIdx + 1] === ")") {
        url = str.slice(urlStart + 1, gtIdx).trim();
        endIdx = gtIdx + 2;
      } else {
        return null;
      }
    } else {
      const tail = str.slice(urlStart);
      const isFileUrl = /^file:\/\//i.test(tail);
      const allowsSpaces = isFileUrl || isLocalFilesystemPath(tail);
      if (!allowsSpaces && !/^(?:https?:\/\/|mailto:)/i.test(tail)) return null;

      let j = urlStart;
      let parenDepth = 1;
      while (j < str.length && parenDepth > 0) {
        const ch = str[j];
        if (ch === "\n" || ch === "\r") return null;
        if (!allowsSpaces && /\s/.test(ch)) return null;
        if (ch === "(") parenDepth += 1;
        else if (ch === ")") parenDepth -= 1;
        if (parenDepth > 0) j += 1;
      }
      if (parenDepth !== 0 || str[j] !== ")") return null;
      url = str.slice(urlStart, j).trim();
      endIdx = j + 1;
    }

    const isLocalFile = /^file:\/\//i.test(url) || isLocalFilesystemPath(url);
    if (!isLocalFile && !/^(?:https?:\/\/|mailto:)/i.test(url)) return null;
    return { label, url, isLocalFile, endIdx };
  }

  function appendInlineMarkdown(parent, text, opts = {}) {
    const str = String(text || "");
    // Agents often put <br> inside table cells to break lines; honor it
    // without parsing any other HTML.
    if (/<br\s*\/?>/i.test(str)) {
      str.split(/<br\s*\/?>/i).forEach((part, idx) => {
        if (idx > 0) parent.appendChild(document.createElement("br"));
        appendInlineMarkdown(parent, part, opts);
      });
      return;
    }

    let i = 0;
    let plainBuf = "";
    const flushPlain = () => {
      if (plainBuf) {
        parent.appendChild(document.createTextNode(plainBuf));
        plainBuf = "";
      }
    };

    while (i < str.length) {
      const ch = str[i];

      // Backslash-escaped markdown punctuation (e.g. \* in footnotes)
      if (ch === "\\" && i + 1 < str.length && /[\\`*_{}[\]()#+\-.!~|]/.test(str[i + 1])) {
        plainBuf += str[i + 1];
        i += 2;
        continue;
      }

      // Inline code (`code`)
      if (ch === "`") {
        const endCode = str.indexOf("`", i + 1);
        if (endCode > i + 1 && !str.slice(i + 1, endCode).includes("\n")) {
          flushPlain();
          parent.appendChild(el("code", { textContent: str.slice(i + 1, endCode) }));
          i = endCode + 1;
          continue;
        }
      }

      // Links: [label](url) with balanced parentheses & optional <url>
      if (ch === "[" && !opts.inLink) {
        const parsed = parseMarkdownLinkAt(str, i);
        if (parsed) {
          flushPlain();
          if (parsed.isLocalFile) {
            parent.appendChild(makeLocalFileLink(parsed.label, parsed.url));
          } else {
            const attrs = /^mailto:/i.test(parsed.url)
              ? { href: parsed.url }
              : { href: parsed.url, target: "_blank", rel: "noopener noreferrer" };
            const link = el("a", attrs);
            appendInlineMarkdown(link, parsed.label, { inLink: true });
            parent.appendChild(link);
          }
          i = parsed.endIdx;
          continue;
        }
      }

      // Bold + italic (***text***)
      if (str.startsWith("***", i) && i + 3 < str.length && !/\s/.test(str[i + 3])) {
        const endIdx = findInlineClose(str, i + 3, "***");
        if (endIdx > i + 3) {
          flushPlain();
          const strong = el("strong");
          const em = el("em");
          appendInlineMarkdown(em, str.slice(i + 3, endIdx), opts);
          strong.appendChild(em);
          parent.appendChild(strong);
          i = endIdx + 3;
          continue;
        }
      }

      // Bold (**text**) — supports nested inline code, links, italic
      if (str.startsWith("**", i) && i + 2 < str.length && !/\s/.test(str[i + 2])) {
        const endIdx = findInlineClose(str, i + 2, "**");
        if (endIdx > i + 2) {
          flushPlain();
          const strong = el("strong");
          appendInlineMarkdown(strong, str.slice(i + 2, endIdx), opts);
          parent.appendChild(strong);
          i = endIdx + 2;
          continue;
        }
      }

      // Strikethrough (~~text~~)
      if (str.startsWith("~~", i) && i + 2 < str.length && !/\s/.test(str[i + 2])) {
        const endIdx = findInlineClose(str, i + 2, "~~");
        if (endIdx > i + 2) {
          flushPlain();
          const del = el("del");
          appendInlineMarkdown(del, str.slice(i + 2, endIdx), opts);
          parent.appendChild(del);
          i = endIdx + 2;
          continue;
        }
      }

      // Italic (*text*) — supports nested bold, inline code, links
      if (ch === "*" && !str.startsWith("**", i) && i + 1 < str.length && !/\s/.test(str[i + 1])) {
        const endIdx = findInlineClose(str, i + 1, "*");
        if (endIdx > i + 1) {
          flushPlain();
          const em = el("em");
          appendInlineMarkdown(em, str.slice(i + 1, endIdx), opts);
          parent.appendChild(em);
          i = endIdx + 1;
          continue;
        }
      }

      plainBuf += ch;
      i += 1;
    }

    flushPlain();
  }

  function matchListLine(line) {
    const ulMatch = line.match(/^([ \t]*)[-*•]\s+(.*)$/);
    if (ulMatch) return { type: "ul", indent: ulMatch[1].replace(/\t/g, "  ").length, content: ulMatch[2] };
    const olMatch = line.match(/^([ \t]*)\d+\.\s+(.*)$/);
    if (olMatch) return { type: "ol", indent: olMatch[1].replace(/\t/g, "  ").length, content: olMatch[2] };
    return null;
  }

  function renderListBlock(lines, startIdx) {
    const first = matchListLine(lines[startIdx]);
    if (!first) return { node: null, nextIndex: startIdx };
    const listEl = el(first.type);
    const baseIndent = first.indent;
    let i = startIdx;

    while (i < lines.length) {
      const item = matchListLine(lines[i]);
      if (!item || item.type !== first.type || item.indent !== baseIndent) break;

      const li = el("li");
      appendInlineMarkdown(li, item.content);
      i += 1;

      // Consume nested sub-lists and indented continuation lines belonging to this list item.
      while (i < lines.length) {
        const nextLine = lines[i];
        if (!nextLine.trim()) break;
        const nextIndent = nextLine.match(/^([ \t]*)/)[1].replace(/\t/g, "  ").length;
        const nextList = matchListLine(nextLine);
        if (nextList) {
          if (nextList.indent > baseIndent) {
            const nested = renderListBlock(lines, i);
            if (nested.node) li.appendChild(nested.node);
            i = nested.nextIndex;
            continue;
          }
          break;
        }
        if (nextIndent > baseIndent) {
          li.appendChild(document.createElement("br"));
          appendInlineMarkdown(li, nextLine.trim());
          i += 1;
          continue;
        }
        break;
      }

      listEl.appendChild(li);
    }

    return { node: listEl, nextIndex: i };
  }

  function renderMarkdownDom(markdownText) {
    const root = el("div", { className: "ai-markdown" });
    const lines = String(markdownText || "").replace(/\r\n/g, "\n").split("\n");
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      // Fenced code block
      const fenceMatch = line.match(/^```([A-Za-z0-9_+-]*)\s*$/);
      if (fenceMatch) {
        const lang = fenceMatch[1] || "code";
        const codeLines = [];
        i += 1;
        while (i < lines.length && !lines[i].startsWith("```")) {
          codeLines.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1; // skip closing fence
        const codeStr = codeLines.join("\n");
        const copyBtn = el("button", {
          type: "button",
          className: "ai-copy-reply-btn",
          textContent: "Copy",
        });
        copyBtn.addEventListener("click", () => {
          void copyToClipboard(codeStr).then((ok) => {
            if (ok) {
              copyBtn.textContent = "Copied";
              window.setTimeout(() => { copyBtn.textContent = "Copy"; }, 1600);
            }
          });
        });
        const block = el("div", { className: "ai-markdown-codeblock" }, [
          el("div", { className: "ai-codeblock-head" }, [
            el("span", { textContent: lang }),
            copyBtn,
          ]),
          el("pre", {}, [el("code", { textContent: codeStr })]),
        ]);
        root.appendChild(block);
        continue;
      }

      // Blank line
      if (!line.trim()) {
        i += 1;
        continue;
      }

      // Headings
      const hMatch = line.match(/^(#{1,6})\s+(.+)$/);
      if (hMatch) {
        const level = Math.min(4, hMatch[1].length);
        const hNode = el(`h${level}`);
        appendInlineMarkdown(hNode, hMatch[2].trim());
        root.appendChild(hNode);
        i += 1;
        continue;
      }

      // Markdown table (header | sep | rows)
      if (
        line.includes("|") &&
        i + 1 < lines.length &&
        /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
      ) {
        const parseRow = (r) =>
          r
            .trim()
            .replace(/^\|/, "")
            .replace(/\|$/, "")
            .split("|")
            .map((c) => c.trim());
        const headers = parseRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
          rows.push(parseRow(lines[i]));
          i += 1;
        }
        // Columns holding prose get a minimum width so they stay readable;
        // short columns (IDs, priorities, sheet numbers) size to their words.
        // When the panel is too narrow for both, the table scrolls sideways
        // instead of crushing short columns to one letter per line.
        const cellLen = (c) => String(c || "").replace(/[`*]/g, "").length;
        const colClass = headers.map((_, idx) => {
          if (rows.some((cells) => cellLen(cells[idx]) > 48)) return "ai-md-col-wide";
          if (rows.every((cells) => cellLen(cells[idx]) <= 12)) return "ai-md-col-short";
          return "";
        });
        const wideCols = colClass.map((c) => c === "ai-md-col-wide");
        const tbody = el("tbody");
        rows.forEach((cells) => {
          const tr = el("tr");
          headers.forEach((_, idx) => {
            const td = el("td", colClass[idx] ? { className: colClass[idx] } : {});
            appendInlineMarkdown(td, cells[idx] || "");
            tr.appendChild(td);
          });
          tbody.appendChild(tr);
        });
        const theadRow = el("tr");
        headers.forEach((h, idx) => {
          const th = el("th", wideCols[idx] ? { className: "ai-md-col-wide" } : {});
          appendInlineMarkdown(th, h);
          theadRow.appendChild(th);
        });
        root.appendChild(
          el("div", { className: "ai-markdown-table-wrap" }, [
            el("table", {}, [el("thead", {}, [theadRow]), tbody]),
          ])
        );
        continue;
      }

      // Horizontal rule (---, ***, ___)
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
        root.appendChild(el("hr"));
        i += 1;
        continue;
      }

      // Blockquote
      if (/^\s*>\s?/.test(line)) {
        const qLines = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          qLines.push(lines[i].replace(/^\s*>\s?/, ""));
          i += 1;
        }
        const bq = el("blockquote");
        const inner = renderMarkdownDom(qLines.join("\n"));
        for (const child of Array.from(inner.childNodes || inner.children || [])) {
          bq.appendChild(child);
        }
        root.appendChild(bq);
        continue;
      }

      // Unordered or ordered list (with nested sub-lists and indented continuations)
      if (matchListLine(line)) {
        const { node: listNode, nextIndex } = renderListBlock(lines, i);
        if (listNode) root.appendChild(listNode);
        i = nextIndex;
        continue;
      }

      // Paragraph
      const paraLines = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !lines[i].startsWith("```") &&
        !/^(#{1,6})\s+/.test(lines[i]) &&
        !matchListLine(lines[i]) &&
        !/^\s*>\s?/.test(lines[i]) &&
        !/^\s*([-*_])(\s*\1){2,}\s*$/.test(lines[i]) &&
        !(
          lines[i].includes("|") &&
          i + 1 < lines.length &&
          /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
        )
      ) {
        paraLines.push(lines[i]);
        i += 1;
      }
      const p = el("p");
      paraLines.forEach((pLine, idx) => {
        if (idx > 0) p.appendChild(document.createElement("br"));
        appendInlineMarkdown(p, pLine);
      });
      root.appendChild(p);
    }

    return root;
  }

  // =========================================================================
  //  Agent Detection & Header Rendering
  // =========================================================================

  async function detectAgents({ silent = true } = {}) {
    const bridge = api();
    if (!bridge?.ai_agent_detect) {
      updateAgentHeader();
      return;
    }
    try {
      const res = await bridge.ai_agent_detect();
      if (res?.status === "ok" && Array.isArray(res.agents)) {
        state.agents = res.agents;
        const saved = window.localStorage?.getItem(STORAGE_AGENT_KEY) || "";
        const preferred = state.agents.find((a) => a.kind === saved && a.isInstalled);
        const codexInstalled = state.agents.find((a) => a.kind === "codex" && a.isInstalled);
        const current = state.agents.find((a) => a.kind === state.chosenAgentKind && a.isInstalled);
        if (preferred) {
          state.chosenAgentKind = preferred.kind;
        } else if (current) {
          state.chosenAgentKind = current.kind;
        } else if (codexInstalled) {
          state.chosenAgentKind = "codex";
        } else {
          const firstInstalled = state.agents.find((a) => a.isInstalled);
          state.chosenAgentKind = firstInstalled ? firstInstalled.kind : "codex";
        }
        updateAgentHeader();
        renderAgentMenu();
        if (state.messages.length === 0) renderEmptyState();
        if (!silent) {
          const names = state.agents.filter((a) => a.isInstalled).map((a) => a.displayName);
          addSystemNote(
            names.length
              ? `Detected local AI CLIs: ${names.join(", ")}.`
              : "No local AI CLIs found yet. Install Claude Code, Codex CLI, or Antigravity CLI."
          );
        }
      }
    } catch (err) {
      console.error("[ai-assistant] detectAgents failed", err);
    }
  }

  function updateAgentHeader() {
    const agent = getSelectedAgent();
    const nameEl = byId("aiAgentName");
    const statusEl = byId("aiAgentStatus");
    const dotEl = byId("aiAgentStatusDot");
    const pickerBtn = byId("aiAgentPickerBtn");
    const runningDot = byId("aiAssistantRunningDot");
    const countBadge = byId("aiAssistantCountBadge");

    const runningCount = getRunningChats().length;
    const unreadCount = getUnreadChats().length;

    if (nameEl) nameEl.textContent = agent.displayName;
    if (dotEl) {
      dotEl.className = "ai-agent-status-dot";
      if (!agent.isInstalled) dotEl.classList.add("is-missing");
      else if (state.busy || runningCount > 0) dotEl.classList.add("is-busy");
      else if (state.needsSignIn) dotEl.classList.add("is-signin");
    }
    if (statusEl) {
      statusEl.textContent = !agent.isInstalled
        ? "· not installed"
        : state.busy
          ? runningCount > 1
            ? `· thinking… (${runningCount} running)`
            : "· thinking…"
          : runningCount > 0
            ? `· ${runningCount} running`
            : state.needsSignIn
              ? "· sign-in needed"
              : "· ready";
    }
    if (pickerBtn) {
      pickerBtn.title = agent.isInstalled
        ? `Using ${agent.displayName} (${agent.executablePath}). Click to switch.`
        : `${agent.displayName} is not installed. Click to choose another agent.`;
    }
    // Popped out, the header button mirrors the pop-out window's chats.
    const badgeRunning = state.poppedOut ? Number(state.remoteStatus?.running || 0) : runningCount;
    const badgeUnread = state.poppedOut ? Number(state.remoteStatus?.unread || 0) : unreadCount;
    if (runningDot) {
      runningDot.hidden = badgeRunning === 0 || badgeRunning > 1;
    }
    if (countBadge) {
      if (badgeRunning > 1) {
        countBadge.hidden = false;
        countBadge.classList.remove("is-done");
        countBadge.textContent = String(badgeRunning);
      } else if (badgeRunning === 0 && badgeUnread > 0 && !state.open) {
        countBadge.hidden = false;
        countBadge.classList.add("is-done");
        countBadge.textContent = String(badgeUnread);
      } else {
        countBadge.hidden = true;
      }
    }
  }

  function closeAllPopovers() {
    state.agentMenuOpen = false;
    state.moreMenuOpen = false;
    state.layoutMenuOpen = false;
    state.scopeMenuOpen = false;
    const scopeMenu = byId("aiScopeMenu");
    if (scopeMenu) scopeMenu.hidden = true;
    byId("aiScopeBtn")?.setAttribute("aria-expanded", "false");
    const agentMenu = byId("aiAgentMenu");
    const moreMenu = byId("aiMoreMenu");
    if (agentMenu) agentMenu.hidden = true;
    if (moreMenu) moreMenu.hidden = true;
    const layoutMenu = byId("aiLayoutMenu");
    if (layoutMenu) layoutMenu.hidden = true;
  }

  function renderAgentMenu() {
    const menu = byId("aiAgentMenu");
    if (!menu) return;
    menu.textContent = "";
    menu.appendChild(el("div", { className: "ai-popover-section-label", textContent: "Local AI Agents" }));

    const list = state.agents.length
      ? state.agents
      : [
          { kind: "codex", displayName: "Codex CLI", isInstalled: false, isCliHeadless: true },
          { kind: "claude", displayName: "Claude Code", isInstalled: false, isCliHeadless: true },
          { kind: "antigravity", displayName: "Antigravity CLI", isInstalled: false, isCliHeadless: true },
        ];

    for (const agent of list) {
      const selected = agent.kind === state.chosenAgentKind;
      const btn = el(
        "button",
        {
          type: "button",
          className: `ai-popover-item${selected ? " is-selected" : ""}`,
          disabled: !agent.isInstalled || state.busy,
          title: agent.isInstalled ? agent.executablePath : "Not found on PATH or standard install folders",
        },
        [
          el("span", { textContent: `${selected ? "✓ " : ""}${agent.displayName}` }),
          el("span", {
            className: "ai-popover-item-meta",
            textContent: agent.isInstalled ? (agent.isCliHeadless ? "CLI" : "Desktop") : "not found",
          }),
        ]
      );
      btn.addEventListener("click", () => {
        switchAgent(agent.kind);
        closeAllPopovers();
      });
      menu.appendChild(btn);
    }

    menu.appendChild(el("div", { className: "ai-popover-divider" }));

    const rescanBtn = el("button", { type: "button", className: "ai-popover-item" }, [
      el("span", { textContent: "Re-scan installed AIs" }),
    ]);
    rescanBtn.addEventListener("click", () => {
      closeAllPopovers();
      void detectAgents({ silent: false });
    });
    menu.appendChild(rescanBtn);

    const active = getSelectedAgent();
    const signInBtn = el(
      "button",
      {
        type: "button",
        className: "ai-popover-item",
        disabled: !active.isInstalled,
      },
      [
        el("span", { textContent: `Sign in to ${active.displayName}…` }),
        el("span", { className: "ai-popover-item-meta", textContent: active.loginHint || "" }),
      ]
    );
    signInBtn.addEventListener("click", () => {
      closeAllPopovers();
      void signInSelectedAgent();
    });
    menu.appendChild(signInBtn);
  }

  function switchAgent(kind) {
    if (state.chosenAgentKind === kind) return;
    state.chosenAgentKind = kind;
    state.needsSignIn = false;
    try {
      window.localStorage?.setItem(STORAGE_AGENT_KEY, kind);
    } catch {}
    updateAgentHeader();
    renderAgentMenu();
    refreshScopeHeader(); // email context and email actions depend on the agent
    if (state.messages.length === 0) {
      renderEmptyState();
    } else {
      addSystemNote(`Switched to ${getSelectedAgent().displayName} — it will pick up from your next message.`);
    }
  }

  async function signInSelectedAgent() {
    const agent = getSelectedAgent();
    if (!agent.isInstalled) return;
    const bridge = api();
    if (!bridge?.ai_agent_sign_in) return;
    const res = await bridge.ai_agent_sign_in(agent.kind);
    if (res?.status === "ok") {
      state.needsSignIn = false;
      updateAgentHeader();
      addSystemNote(
        `Opened a terminal for \`${res.loginHint || agent.loginHint}\`. Finish signing in there, then send your message again.`
      );
    } else {
      addSystemNote(`Could not launch sign-in terminal: ${res?.message || "unknown error"}`);
    }
  }

  // =========================================================================
  //  Chat Scope Menu (project, deliverable, context)
  // =========================================================================

  // The chat's project, deliverable, and context live in the header: its title
  // names what the chat is about, and clicking it opens one menu to change them.
  function refreshScopeHeader() {
    const focused = getFocusedProject();
    const activeKeys = activeContextSourceKeys(state.contextSources, focused);
    const withContext = activeKeys.length > 0;
    const projects = getProjectsDb();

    const btn = byId("aiScopeBtn");
    if (btn) {
      btn.textContent = "";
      const activeDefs = CONTEXT_SOURCE_DEFS.filter((d) => activeKeys.includes(d.key));
      const contextLine = activeDefs.length
        ? `Context: ${activeDefs.map((d) => d.label).join(", ")}.`
        : "No context attached beyond your message.";
      const scopeLine = focused
        ? `${formatProjectShortLabel(focused)}${state.focusDeliverableName ? ` · ${state.focusDeliverableName}` : ""}`
        : `All projects (${projects.length})`;
      btn.title = `${scopeLine}. ${contextLine} Click to change the project or context.`;
      btn.setAttribute("aria-expanded", state.scopeMenuOpen ? "true" : "false");
      btn.appendChild(
        el("span", {
          className: "ai-scope-project",
          textContent: focused ? formatProjectShortLabel(focused) : "All projects",
        })
      );
      if (focused && state.focusDeliverableName) {
        btn.appendChild(el("span", { className: "ai-scope-sep", textContent: "›", "aria-hidden": "true" }));
        btn.appendChild(el("span", { className: "ai-scope-dlv", textContent: state.focusDeliverableName }));
      }
      btn.appendChild(el("span", { className: "ai-scope-caret", textContent: "▾", "aria-hidden": "true" }));
    }

    if (state.scopeMenuOpen) renderScopeMenuSections();

    const input = byId("aiChatInput");
    if (input && !withContext) {
      input.placeholder = "Ask anything…";
    } else if (input) {
      input.placeholder = focused
        ? state.focusDeliverableName
          ? `Ask about ${state.focusDeliverableName} (${formatProjectShortLabel(focused)})…`
          : `Ask about ${formatProjectShortLabel(focused)}…`
        : "Ask anything across all your projects…";
    }
  }

  function toggleScopeMenu() {
    const willOpen = !state.scopeMenuOpen;
    closeAllPopovers();
    if (willOpen) {
      state.scopeMenuOpen = true;
      renderScopeMenu();
      void refreshEmailAccess();
      window.setTimeout(() => byId("aiProjectPickerSearch")?.focus(), 20);
    }
    refreshScopeHeader();
  }

  // Builds the menu: a project search, the selected deliverable, then the context
  // sources. Ticking a source re-renders only the lower sections, so a search in
  // progress is kept.
  function renderScopeMenu() {
    const pop = byId("aiScopeMenu");
    if (!pop) return;
    pop.textContent = "";
    pop.hidden = false;

    pop.appendChild(el("div", { className: "ai-popover-section-label", textContent: "Project" }));
    const search = el("input", {
      id: "aiProjectPickerSearch",
      className: "ai-project-picker-search",
      type: "search",
      placeholder: "Filter by project number, name, or nickname…",
      "aria-label": "Filter projects",
    });
    search.addEventListener("input", () => renderProjectPicker(search.value || ""));
    pop.appendChild(el("div", { className: "ai-project-picker-search-wrap" }, [search]));
    pop.appendChild(el("div", { id: "aiProjectPickerList", className: "ai-project-picker-list" }));
    pop.appendChild(el("div", { id: "aiScopeMenuSections" }));

    renderProjectPicker("");
    renderScopeMenuSections();
  }

  function renderScopeMenuSections() {
    const host = byId("aiScopeMenuSections");
    if (!host) return;
    host.textContent = "";

    const focused = getFocusedProject();
    if (focused && state.focusDeliverableId && state.focusDeliverableName) {
      host.appendChild(el("div", { className: "ai-popover-section-label", textContent: "Deliverable" }));
      const remove = el("button", {
        type: "button",
        className: "ai-scope-remove-dlv",
        textContent: "Remove",
        title: "Keep this project but stop focusing on this deliverable",
      });
      remove.addEventListener("click", (e) => {
        e.stopPropagation();
        setFocusProject(state.focusProjectId, { deliverableId: "", deliverableName: "", manual: true });
      });
      host.appendChild(
        el("div", { className: "ai-scope-dlv-row" }, [
          el("span", { className: "ai-scope-dlv-name", textContent: `📌 ${state.focusDeliverableName}` }),
          remove,
        ])
      );
    }

    appendContextSections(host, focused);
  }

  function setContextSources(sources) {
    state.contextSources = makeContextSources(CONTEXT_SOURCE_DEFS.map((d) => d.key).filter((k) => sources[k]));
    state.manualContextOverride = true;
    syncActiveChatScopeFromView();
    refreshScopeHeader();
    if (state.messages.length === 0) renderEmptyState();
  }

  function appendContextSections(pop, focused) {
    const hasFolder = Boolean(focusedProjectFolder(focused));
    const current = activeContextSourceKeys(state.contextSources, focused);
    const emailsBlocked = emailsBlockedForAgent();

    pop.appendChild(el("div", { className: "ai-popover-section-label", textContent: "Context" }));
    const presetRow = el("div", { className: "ai-context-presets" });
    for (const preset of CONTEXT_PRESETS) {
      const needsEmails = preset.sources.includes("emails");
      const applies = (!preset.needsFolder || hasFolder) && !(needsEmails && emailsBlocked);
      const usable = preset.sources.filter((k) => k !== "folder" || hasFolder);
      const isCurrent =
        applies && usable.length === current.length && usable.every((k) => current.includes(k));
      const btn = el("button", {
        type: "button",
        className: `ai-context-preset${isCurrent ? " is-active" : ""}`,
        textContent: preset.label,
        title: applies
          ? ""
          : needsEmails && emailsBlocked
            ? emailSourceHint()
            : "Focus on a project that has a folder first.",
      });
      btn.disabled = !applies;
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        setContextSources(makeContextSources(preset.sources));
      });
      presetRow.appendChild(btn);
    }
    pop.appendChild(presetRow);

    const list = el("div", { className: "ai-context-source-list" });
    for (const def of CONTEXT_SOURCE_DEFS) {
      const isEmails = def.key === "emails";
      const unavailable = (def.needsFolder && !hasFolder) || (isEmails && emailsBlocked);
      const box = el("input", { type: "checkbox" });
      box.checked = Boolean(state.contextSources[def.key]) && !unavailable;
      box.disabled = unavailable;
      box.addEventListener("change", () => {
        setContextSources({ ...state.contextSources, [def.key]: box.checked });
      });
      list.appendChild(
        el("label", { className: `ai-context-source${unavailable ? " is-disabled" : ""}` }, [
          box,
          el("span", { className: "ai-context-source-icon", textContent: def.icon }),
          el("span", { className: "ai-context-source-text" }, [
            el("span", { className: "ai-context-source-label", textContent: def.label }),
            el("span", {
              className: "ai-context-source-hint",
              textContent: isEmails
                ? emailSourceHint()
                : unavailable
                  ? focused
                    ? "This project has no folder set."
                    : "Focus on a project to include its folder."
                  : def.hint,
            }),
          ]),
        ])
      );
    }
    pop.appendChild(list);
    pop.appendChild(
      el("div", {
        className: "ai-context-menu-foot",
        textContent: "New chats start with just the project's folder. Quick actions bring their own context.",
      })
    );
  }

  function setFocusProject(projectId, { deliverableId = "", deliverableName = "", manual = false, announce = false } = {}) {
    const normalized = String(projectId || "").trim();
    const normDlvId = normalized ? String(deliverableId || "").trim() : "";
    const normDlvName = normalized && normDlvId ? String(deliverableName || "").trim() : "";
    const projectChanged = state.focusProjectId.toLowerCase() !== normalized.toLowerCase();
    const dlvChanged = state.focusDeliverableId !== normDlvId || state.focusDeliverableName !== normDlvName;
    if (manual) state.manualScopeOverride = true;
    if (!projectChanged && !dlvChanged) return;

    state.focusProjectId = normalized;
    state.focusDeliverableId = normDlvId;
    state.focusDeliverableName = normDlvName;
    syncActiveChatScopeFromView();

    refreshScopeHeader();
    if (state.messages.length === 0) {
      renderEmptyState();
    } else if (announce && projectChanged && state.open && !state.busy) {
      const focused = getFocusedProject();
      addSystemNote(
        focused
          ? `📁 Switched focus to just ${formatProjectShortLabel(focused)}${normDlvName ? ` · ${normDlvName}` : ""}.`
          : `🌐 Switched focus back to all ${getProjectsDb().length} projects.`
      );
    }
  }

  function syncFromSelection({ project = null, deliverable = null } = {}) {
    if (state.busy) return;
    // Never silently jump scope in the middle of an active conversation.
    if (state.messages.length > 0) return;
    const pid = String(project?.id || "").trim();
    const dlvId = pid ? String(deliverable?.id || "").trim() : "";
    const dlvName = pid && dlvId ? String(deliverable?.name || "Deliverable").trim() : "";

    if (pid) {
      state.manualScopeOverride = false;
      setFocusProject(pid, {
        deliverableId: dlvId,
        deliverableName: dlvName,
        manual: false,
        announce: true,
      });
    } else if (!state.manualScopeOverride) {
      setFocusProject("", { manual: false, announce: false });
    }
  }

  function renderProjectPicker(query = "") {
    const listEl = byId("aiProjectPickerList");
    if (!listEl) return;
    listEl.textContent = "";

    const q = String(query || "").trim().toLowerCase();
    const projects = getProjectsDb();

    // Option 0: All Projects
    if (!q || "all projects".includes(q)) {
      const allBtn = el(
        "button",
        {
          type: "button",
          className: `ai-project-picker-option${!state.focusProjectId ? " is-selected" : ""}`,
        },
        [
          el("span", { className: "ai-project-picker-name", textContent: "🌐 All Projects (full workspace)" }),
          el("span", { className: "ai-project-picker-sub", textContent: `${projects.length} projects` }),
        ]
      );
      allBtn.addEventListener("click", () => {
        setFocusProject("", { manual: true, announce: true });
        closeAllPopovers();
      });
      listEl.appendChild(allBtn);
    }

    // Sort best search matches first when querying, then pinned first, then by id descending
    const useSmart = typeof window.scoreProjectForPicker === "function" && typeof window.parseProjectSearchQuery === "function";
    const parsedTerms = useSmart && q ? window.parseProjectSearchQuery(query) : null;
    const normFallback = (value) =>
      String(value || "")
        .toLowerCase()
        .normalize("NFD")
        .replace(/\p{M}/gu, "")
        .replace(/['’ʼ`′]/g, "")
        .replace(/[^\p{L}\p{N}]+/gu, " ")
        .trim();
    const fallbackTokens = !useSmart && q ? normFallback(q).split(" ").filter(Boolean) : [];

    const filtered = projects
      .filter((p) => Boolean(p))
      .map((p) => {
        let score = 0;
        if (q) {
          if (useSmart) {
            score = window.scoreProjectForPicker(p, parsedTerms);
          } else {
            const hay = normFallback(`${p.id || ""} ${p.name || ""} ${p.nick || ""}`);
            score = fallbackTokens.every((t) => hay.includes(t)) ? 0 : Infinity;
          }
        }
        return { p, score };
      })
      .filter(({ score }) => Number.isFinite(score))
      .sort((a, b) => {
        if (q && a.score !== b.score) {
          // Keep direct/alias matches above fuzzy-only matches, and exact matches first
          const tierA = Math.floor(a.score);
          const tierB = Math.floor(b.score);
          if (tierA !== tierB) return tierA - tierB;
        }
        const pinDiff = (b.p.pinned ? 1 : 0) - (a.p.pinned ? 1 : 0);
        if (pinDiff !== 0) return pinDiff;
        if (q && a.score !== b.score) return a.score - b.score;
        return String(b.p.id || "").localeCompare(String(a.p.id || ""));
      })
      .slice(0, 60)
      .map(({ p }) => p);

    for (const proj of filtered) {
      const pid = String(proj.id || "").trim();
      const selected = pid && pid.toLowerCase() === state.focusProjectId.toLowerCase();
      const dlvCount = Array.isArray(proj.deliverables) ? proj.deliverables.length : 0;
      const btn = el(
        "button",
        {
          type: "button",
          className: `ai-project-picker-option${selected ? " is-selected" : ""}`,
        },
        [
          el("span", {
            className: "ai-project-picker-name",
            textContent: `${proj.pinned ? "📌 " : ""}${formatProjectShortLabel(proj)}`,
          }),
          el("span", {
            className: "ai-project-picker-sub",
            textContent: `${dlvCount} dlv`,
          }),
        ]
      );
      btn.addEventListener("click", () => {
        setFocusProject(pid, { manual: true, announce: true });
        closeAllPopovers();
      });
      listEl.appendChild(btn);
    }

    if (!listEl.children.length) {
      listEl.appendChild(
        el("div", {
          className: "ai-popover-section-label",
          textContent: "No matching projects found",
        })
      );
    }
  }

  // =========================================================================
  //  Quick Commands
  // =========================================================================

  // The AI Intake inbox's one action: Codex reads the whole Outlook inbox (not just the
  // focused project) and its proposals are staged in the inbox for review.
  async function reviewOutlookForIntake() {
    if (!IS_POPOUT) openDrawer();
    if (!state.agents.length) await detectAgents({ silent: true });
    const codex = state.agents.find((a) => a.kind === "codex");
    if (!codex?.isInstalled) {
      notify("Codex CLI isn't installed. Set it up in AI integrations, then try again.");
      if (!IS_POPOUT) void toggleIntegrationsView(true);
      return { status: "unavailable" };
    }
    const chat = getActiveChat();
    if (chat.busy || chat.messages.length) await startNewChat();
    switchAgent("codex");
    setFocusProject("", { manual: true });
    await runQuickCommand("check_email_deliverables");
    return { status: "started" };
  }

  async function runQuickCommand(commandId, { extraNote = "" } = {}) {
    if (state.busy) return;
    if (EMAIL_READING_COMMANDS.has(commandId)) {
      if (!state.emailAccess) await refreshEmailAccess();
      const blocked = quickCommandBlockedReason(commandId);
      if (blocked) {
        notify(blocked);
        return;
      }
    }
    const focused = getFocusedProject();
    const dlvName = state.focusDeliverableName || "";
    const projLabel = focused ? `${focused.id} (${focused.name})` : "";
    const bridge = api();

    if (commandId === "open_pdf_editor") {
      if (!bridge?.ai_agent_open_in_pdf_editor) {
        notify("AciesPDFEditor launcher is unavailable.");
        return;
      }
      const res = await bridge.ai_agent_open_in_pdf_editor("", true);
      if (res?.status === "ok") {
        notify("Opened in AciesPDFEditor.");
      } else if (res?.status !== "cancelled") {
        notify(res?.message || "Could not launch AciesPDFEditor.");
      }
      return;
    }

    if (commandId === "check_email_deliverables") {
      const prompt = focused
        ? `Check my recent Outlook emails in OUTLOOK_INBOX_RECENT.json for project ${projLabel} and identify any new deliverables, revised deadlines, submittals, RFIs, or status updates. Output ONLY ONE \`\`\`json block with \`{"proposals": [...]}\` per INTAKE_PROPOSALS_SCHEMA.md so the app can stage them automatically into the AI Intake inbox (if none are found, reply in one short sentence).`
        : `Check my recent Outlook emails in OUTLOOK_INBOX_RECENT.json against my existing projects in PROJECTS_INDEX.json for any new projects, new deliverables, revised deadlines, or deliverable updates. Output ONLY ONE \`\`\`json block with \`{"proposals": [...]}\` per INTAKE_PROPOSALS_SCHEMA.md so the app can stage them automatically into the AI Intake inbox (if none are found, reply in one short sentence).`;
      await sendMessage(prompt, [], { quickCommand: "check_email_deliverables", displayTag: "📧 Outlook Inbox" });
      return;
    }

    if (commandId === "fill_timesheet_today") {
      const todayIso = new Date().toISOString().slice(0, 10);
      const scopeHint = focused
        ? `Focus on project ${projLabel}${dlvName ? ` (${dlvName})` : ""}, plus any other projects evidenced in today's emails.`
        : "Match each item to my existing projects and deliverables.";
      const prompt = `Based on what I completed, worked on, and emailed today (${todayIso}), check TODAY_WORK_AND_EMAILS.json (my sent/received Outlook emails and app activity today) and recent timesheets, then propose how to fill out my timesheet for today. ${scopeHint} Summarize the evidence clearly and include ONE \`\`\`json block with \`{"timesheetEntries": [...]}\` per INTAKE_PROPOSALS_SCHEMA.md so I can apply the hours to my Timesheet with one click.`;
      await sendMessage(prompt, [], { quickCommand: "fill_timesheet_today", displayTag: "⏱️ Today's Work & Emails" });
      return;
    }

    if (commandId === "deliverable_briefing") {
      if (!focused) {
        notify("Select a project or deliverable first to run a deliverable briefing.");
        return;
      }
      const targetDesc = dlvName
        ? `the selected deliverable "${dlvName}" on project ${projLabel}`
        : `project ${projLabel}`;
      const prompt = `Look into ${targetDesc} using ACTIVE_PROJECT_CONTEXT.md, PROJECT_DATA.json, PROJECT_EMAILS_RECENT.json, and PROJECT_SUBMITTALS.json (if present). Give me a clear, actionable engineering briefing:\n1. **What I need to do next** (prioritized action checklist & open tasks)\n2. **What I need to be aware of** (blockers, waiting items, deadlines, recent email context, coordination/code watch-outs)\n3. **Relevant files / submittals / linked emails** found for this project.`;
      await sendMessage(prompt, [], { quickCommand: "deliverable_briefing", displayTag: "🎯 Deliverable Briefing" });
      return;
    }

    if (commandId === "review_submittal") {
      if (!focused) {
        await runQuickCommand("open_pdf_editor");
        return;
      }
      state.contextSources = { ...state.contextSources, folder: true };
      syncActiveChatScopeFromView();
      refreshScopeHeader();

      let autoOpenedNote = "";
      let topPdf = null;
      if (bridge?.ai_agent_list_project_submittals) {
        try {
          const listRes = await bridge.ai_agent_list_project_submittals(String(focused.id || ""));
          if (listRes?.status === "ok" && Array.isArray(listRes.submittals) && listRes.submittals.length > 0) {
            topPdf = listRes.submittals[0];
            if (listRes.pdfEditorInstalled && bridge.ai_agent_open_in_pdf_editor) {
              const launchRes = await bridge.ai_agent_open_in_pdf_editor(topPdf.path, false);
              if (launchRes?.status === "ok") {
                autoOpenedNote = `Opened "${topPdf.name}" in AciesPDFEditor.`;
                notify(autoOpenedNote);
              }
            }
          }
        } catch {}
      }

      const targetLine = topPdf
        ? `I just opened the latest submittal PDF ("${topPdf.name}" at \`${topPdf.path}\`) in AciesPDFEditor.`
        : `Check PROJECT_SUBMITTALS.json and the project's Submittals folder to find the submittal PDF(s).`;
      const prompt = `Review the submittal for project ${projLabel}${dlvName ? ` (deliverable: "${dlvName}")` : ""}. ${targetLine} Read PROJECT_SUBMITTALS.json and ACTIVE_PROJECT_CONTEXT.md (and inspect the submittal/electrical plans in the project folder as needed). Summarize:\n1. Which submittal PDF(s) are present and what equipment/scope they cover\n2. Key items to verify against the electrical plans, schedules, notes, and codes\n3. Any immediate red flags or follow-ups.\nAlso include ONE \`\`\`json block with \`{"pdfEditorActions": [...]}\` per INTAKE_PROPOSALS_SCHEMA.md listing the submittal PDF path(s) so I can open or re-open them directly in AciesPDFEditor.`;
      await sendMessage(prompt, [], { quickCommand: "review_submittal", displayTag: "📄 Submittal → AciesPDFEditor" });
      return;
    }

    if (commandId === "draft_email") {
      if (extraNote) {
        const prompt = focused
          ? `Draft a clear, concise, professional ACIES electrical engineering email for project ${projLabel}${dlvName ? ` (${dlvName})` : ""}: ${extraNote}. Use PROJECT_EMAILS_RECENT.json and ACTIVE_PROJECT_CONTEXT.md for accurate recipients, project number, and context. Include ONE \`\`\`json block with \`{"emailDraft": {"to": "...", "cc": "...", "subject": "...", "body": "..."}}\` per INTAKE_PROPOSALS_SCHEMA.md so I can open it directly in Outlook.`
          : `Draft a clear, concise, professional ACIES electrical engineering email: ${extraNote}. Include ONE \`\`\`json block with \`{"emailDraft": {"to": "...", "cc": "...", "subject": "...", "body": "..."}}\` per INTAKE_PROPOSALS_SCHEMA.md so I can open it directly in Outlook.`;
        await sendMessage(prompt, [], { quickCommand: "draft_email", displayTag: "✉️ Email Draft" });
        return;
      }
      if (state.messages.length > 0 || focused) {
        const prompt = focused
          ? `Draft a clear, concise, professional email for project ${projLabel}${dlvName ? ` regarding "${dlvName}"` : ""} based on our current context, open tasks/blockers, and PROJECT_EMAILS_RECENT.json. Include ONE \`\`\`json block with \`{"emailDraft": {"to": "...", "cc": "...", "subject": "...", "body": "..."}}\` per INTAKE_PROPOSALS_SCHEMA.md so I can open it directly in Outlook with one click.`
          : `Draft a clear, concise, professional email based on our conversation above. Include ONE \`\`\`json block with \`{"emailDraft": {"to": "...", "cc": "...", "subject": "...", "body": "..."}}\` per INTAKE_PROPOSALS_SCHEMA.md so I can open it directly in Outlook with one click.`;
        await sendMessage(prompt, [], { quickCommand: "draft_email", displayTag: "✉️ Email Draft" });
        return;
      }
      prefillInput(
        "Draft a professional email (and include an emailDraft JSON block so I can open it in Outlook) about:\n"
      );
      return;
    }

    if (commandId === "whats_due_week") {
      await sendMessage(
        "Give me a prioritized briefing of all overdue deliverables and everything due in the next 7–14 days across all my projects, grouped by urgency.",
        [],
        { quickCommand: "whats_due_week" }
      );
    }
  }

  // =========================================================================
  //  Empty State & Suggestions
  // =========================================================================

  function renderEmptyState() {
    const emptyEl = byId("aiEmptyState");
    const scrollEl = byId("aiChatScroll");
    const historyEl = byId("aiHistoryView");
    const intEl = byId("aiIntegrationsView");
    if (!emptyEl || !scrollEl) return;

    if (state.integrationsViewOpen) {
      emptyEl.hidden = true;
      scrollEl.hidden = true;
      if (historyEl) historyEl.hidden = true;
      if (intEl) intEl.hidden = false;
      return;
    }
    if (intEl) intEl.hidden = true;

    if (state.historyViewOpen) {
      emptyEl.hidden = true;
      scrollEl.hidden = true;
      if (historyEl) historyEl.hidden = false;
      return;
    }
    if (historyEl) historyEl.hidden = true;

    const isEmpty = state.messages.length === 0;
    emptyEl.hidden = !isEmpty;
    scrollEl.hidden = isEmpty;
    if (!isEmpty) return;

    const hour = new Date().getHours();
    const greeting = hour < 12 ? "Good morning ☀️" : hour < 17 ? "Good afternoon 👋" : "Good evening 🌙";
    const greetingEl = byId("aiEmptyGreeting");
    const subEl = byId("aiEmptySub");
    const suggHost = byId("aiSuggestionsList");

    if (greetingEl) greetingEl.textContent = greeting;

    const focused = getFocusedProject();
    const installedCount = state.agents.filter((a) => a.isInstalled).length;
    const projectCount = getProjectsDb().length;

    if (subEl) {
      if (state.agents.length > 0 && installedCount === 0) {
        subEl.textContent =
          "I couldn't find Claude Code, Codex CLI, or Antigravity CLI on this PC. Install one of them and click Re-scan under the agent picker.";
      } else {
        const attached = CONTEXT_SOURCE_DEFS.filter((d) => activeContextSourceKeys(state.contextSources, focused).includes(d.key))
          .map((d) => d.label.toLowerCase());
        const scope = focused
          ? `Focused on ${formatProjectShortLabel(focused)}${state.focusDeliverableName ? ` · ${state.focusDeliverableName}` : ""}.`
          : `Working across all ${projectCount} projects.`;
        const context = attached.length
          ? `Context: ${attached.join(", ")}.`
          : "No context attached yet.";
        subEl.textContent = `${scope} ${context} Click the chat title above to change either, or start with a suggestion below.`;
      }
    }

    if (!suggHost) return;
    suggHost.textContent = "";

    const suggestions = focused
      ? [
          {
            emoji: "🎯",
            title: state.focusDeliverableName
              ? `Look into "${state.focusDeliverableName}"`
              : "What do I need to do & watch out for?",
            desc: "Action summary, open tasks, recent emails, deadlines & risks",
            action: () => void runQuickCommand("deliverable_briefing"),
          },
          {
            emoji: "📄",
            title: "Review submittal & open in AciesPDFEditor",
            desc: "Finds the submittal PDF, opens AciesPDFEditor & reviews key items",
            action: () => void runQuickCommand("review_submittal"),
          },
          {
            emoji: "📧",
            title: "Check emails for this project",
            desc: "Scan Outlook inbox for updates or new deliverables to stage",
            cmd: "check_email_deliverables",
            action: () => void runQuickCommand("check_email_deliverables"),
          },
          {
            emoji: "✉️",
            title: "Draft me an email",
            desc: "Compose a project update or follow-up & open directly in Outlook",
            action: () => void runQuickCommand("draft_email"),
          },
          {
            emoji: "⏱️",
            title: "Fill out my timesheet for today",
            desc: "Use today's completed work & emails to log hours with 1 click",
            cmd: "fill_timesheet_today",
            action: () => void runQuickCommand("fill_timesheet_today"),
          },
        ]
      : [
          {
            emoji: "📧",
            title: "Check my email for new deliverables",
            desc: "Scan recent Outlook emails & stage new deliverables in AI Intake",
            cmd: "check_email_deliverables",
            action: () => void runQuickCommand("check_email_deliverables"),
          },
          {
            emoji: "⏱️",
            title: "Fill out my timesheet for today",
            desc: "Summarize what I completed & emailed today and apply hours",
            cmd: "fill_timesheet_today",
            action: () => void runQuickCommand("fill_timesheet_today"),
          },
          {
            emoji: "📅",
            title: "What's due this week?",
            desc: "Overdue & upcoming deliverables across all projects",
            action: () => void runQuickCommand("whats_due_week"),
          },
          {
            emoji: "✉️",
            title: "Draft me an email",
            desc: "Draft a client/architect email with one-click Open in Outlook",
            action: () => void runQuickCommand("draft_email"),
          },
          {
            emoji: "📄",
            title: "Open AciesPDFEditor",
            desc: "Pick a submittal PDF and open it directly in AciesPDFEditor",
            action: () => void runQuickCommand("open_pdf_editor"),
          },
        ];

    for (const s of suggestions) {
      const blocked = s.cmd ? quickCommandBlockedReason(s.cmd) : "";
      const card = el(
        "button",
        {
          type: "button",
          className: "ai-suggestion-card",
          disabled: state.busy || Boolean(blocked),
          title: blocked,
        },
        [
          el("span", { className: "ai-suggestion-emoji", textContent: s.emoji }),
          el("span", { className: "ai-suggestion-copy" }, [
            el("span", { className: "ai-suggestion-title", textContent: s.title }),
            el("span", { className: "ai-suggestion-desc", textContent: blocked || s.desc }),
          ]),
        ]
      );
      card.addEventListener("click", s.action);
      suggHost.appendChild(card);
    }

    const setupBtn = el("button", { type: "button", className: "ai-empty-setup-link" }, [
      el("span", { textContent: "🔌 Activate Codex Outlook & AI workflow integrations" }),
      el("span", { textContent: "→" }),
    ]);
    setupBtn.addEventListener("click", () => void toggleIntegrationsView(true));
    suggHost.appendChild(setupBtn);
  }

  function prefillInput(text) {
    const input = byId("aiChatInput");
    if (!input) return;
    input.value = text;
    autoResizeInput();
    updateSendButton();
    input.focus();
    input.setSelectionRange(text.length, text.length);
  }

  // =========================================================================
  //  Pending Attachments: images and files (Pick / Paste / Drag & Drop)
  // =========================================================================

  const MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024;

  function attachmentIcon(name) {
    const ext = String(name || "").split(".").pop().toLowerCase();
    if (ext === "msg" || ext === "eml") return "✉️";
    if (ext === "pdf") return "📕";
    if (ext === "docx" || ext === "doc") return "📝";
    if (ext === "xlsx" || ext === "xlsm" || ext === "xls" || ext === "csv") return "📊";
    return "📄";
  }

  function hasPendingAttachments() {
    return state.pendingImages.length > 0 || state.pendingFiles.some((f) => !f.uploading && f.path);
  }

  function isUploadingAttachments() {
    return state.pendingFiles.some((f) => f.uploading);
  }

  function renderPendingImages() {
    const host = byId("aiPendingImages");
    if (!host) return;
    host.textContent = "";
    if (!state.pendingImages.length && !state.pendingFiles.length) {
      host.hidden = true;
      updateSendButton();
      return;
    }
    host.hidden = false;
    for (const item of state.pendingFiles) {
      const removeBtn = el("button", {
        type: "button",
        className: "ai-pending-file-remove",
        title: "Remove attachment",
        "aria-label": `Remove ${item.name}`,
        textContent: "✕",
      });
      removeBtn.addEventListener("click", () => {
        state.pendingFiles = state.pendingFiles.filter((x) => x.id !== item.id);
        renderPendingImages();
      });
      host.appendChild(
        el("div", { className: `ai-pending-file${item.uploading ? " is-uploading" : ""}`, title: item.name }, [
          el("span", { className: "ai-pending-file-icon", textContent: item.uploading ? "⏳" : attachmentIcon(item.name) }),
          el("span", { className: "ai-pending-file-name", textContent: item.name }),
          removeBtn,
        ])
      );
    }
    for (const item of state.pendingImages) {
      const removeBtn = el("button", {
        type: "button",
        className: "ai-pending-img-remove",
        title: "Remove image",
        "aria-label": "Remove image",
        textContent: "✕",
      });
      removeBtn.addEventListener("click", () => {
        state.pendingImages = state.pendingImages.filter((x) => x.id !== item.id);
        renderPendingImages();
      });
      const wrap = el("div", { className: "ai-pending-img-wrap", title: item.name }, [
        el("img", { src: item.dataUrl, alt: item.name }),
        removeBtn,
      ]);
      host.appendChild(wrap);
    }
    updateSendButton();
  }

  function attachImageFile(file) {
    if (!file || !file.type?.startsWith("image/")) return;
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        state.pendingImages.push({
          id: `img_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
          path: "",
          name: file.name || "screenshot.png",
          dataUrl: reader.result,
        });
        renderPendingImages();
      }
    };
    reader.readAsDataURL(file);
  }

  function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "");
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
  }

  // Any dropped/pasted file: images preview inline; everything else is saved by
  // the backend so the agent can read it (emails and documents get a text copy).
  async function attachAnyFile(file) {
    if (!file) return;
    if (file.type?.startsWith("image/")) {
      attachImageFile(file);
      return;
    }
    const name = file.name || "attachment";
    if (file.size > MAX_ATTACHMENT_BYTES) {
      notify(`${name} is over 25 MB and was not attached.`);
      return;
    }
    const bridge = api();
    if (!bridge?.ai_agent_save_attachment) {
      notify("File attachments need the desktop app.");
      return;
    }
    const item = {
      id: `file_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      path: "",
      name,
      size: file.size || 0,
      uploading: true,
    };
    state.pendingFiles.push(item);
    renderPendingImages();
    try {
      const dataUrl = await readFileAsDataUrl(file);
      const res = await bridge.ai_agent_save_attachment({ name, dataUrl });
      if (res?.status !== "ok" || !res.file?.path) throw new Error(res?.message || "save failed");
      item.path = res.file.path;
      item.uploading = false;
    } catch (err) {
      state.pendingFiles = state.pendingFiles.filter((x) => x.id !== item.id);
      notify(`Could not attach ${name}: ${err?.message || err}`);
    }
    renderPendingImages();
  }

  async function pickAttachmentsViaDialog() {
    if (state.busy) return;
    const bridge = api();
    if (!bridge?.ai_agent_pick_attachments) {
      await pickImagesViaDialog();
      return;
    }
    const res = await bridge.ai_agent_pick_attachments();
    if (res?.status !== "ok") return;
    for (const img of res.images || []) {
      if (img?.dataUrl) {
        state.pendingImages.push({
          id: `img_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
          path: img.path || "",
          name: img.name || "image.png",
          dataUrl: img.dataUrl,
        });
      }
    }
    for (const f of res.files || []) {
      if (f?.path) {
        state.pendingFiles.push({
          id: `file_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
          path: f.path,
          name: f.name || "attachment",
          size: f.size || 0,
          uploading: false,
        });
      }
    }
    if (Array.isArray(res.skipped) && res.skipped.length) {
      notify(`Over 25 MB, not attached: ${res.skipped.join(", ")}`);
    }
    renderPendingImages();
    byId("aiChatInput")?.focus();
  }

  async function pickImagesViaDialog() {
    if (state.busy) return;
    const bridge = api();
    if (!bridge?.ai_agent_pick_images) return;
    const res = await bridge.ai_agent_pick_images();
    if (res?.status === "ok" && Array.isArray(res.images)) {
      for (const img of res.images) {
        if (img?.dataUrl) {
          state.pendingImages.push({
            id: `img_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
            path: img.path || "",
            name: img.name || "image.png",
            dataUrl: img.dataUrl,
          });
        }
      }
      renderPendingImages();
      byId("aiChatInput")?.focus();
    }
  }

  // =========================================================================
  //  Transcript Rendering
  // =========================================================================

  function scrollTranscriptToBottom(force = false) {
    const scroller = byId("aiChatScroll");
    if (!scroller) return;
    const nearBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 90;
    if (force || nearBottom) {
      scroller.scrollTop = scroller.scrollHeight;
    }
  }

  function addSystemNote(text) {
    state.messages.push({ role: "system", text });
    renderTranscript();
    scrollTranscriptToBottom(true);
  }

  function sanitizeLiveStreamPreview(rawText) {
    const str = String(rawText || "");
    if (!str.trim()) return "";
    // Hide raw action JSON fences while streaming so .json never flashes in the chat
    const placeholder = (json) => {
      if (/"panelScheduleExport"/i.test(json)) return "Preparing Panel Schedule export action…";
      if (/"emailSaves"/i.test(json)) return "Preparing emails to file…";
      return "Staging proposals into your AI Intake inbox…";
    };
    const fenceIdx = str.search(/```(?:json)?\s*\{[\s\S]*?"(?:proposals|timesheetEntries|emailDraft|pdfEditorActions|panelScheduleExport|emailSaves)"/i);
    if (fenceIdx >= 0) {
      const before = str.slice(0, fenceIdx).trim();
      if (before) return before;
      return placeholder(str.slice(fenceIdx));
    }
    const trimmed = str.trim();
    if (trimmed.startsWith("{") && /"(?:proposals|timesheetEntries|emailDraft|pdfEditorActions|panelScheduleExport|emailSaves)"/i.test(trimmed)) {
      return placeholder(trimmed);
    }
    return str;
  }

  function buildProposalActionCard(proposalsInfo, agentName) {
    if (!proposalsInfo) return null;
    if (proposalsInfo.autoStaged) {
      const pending = Number(proposalsInfo.pendingCount || proposalsInfo.addedCount || proposalsInfo.count || 0);
      const openBtn = el("button", {
        type: "button",
        className: "btn btn-primary tiny",
        textContent: pending > 0 ? `📥 Open AI Intake Inbox (${pending})` : "📥 Open AI Intake Inbox",
      });
      openBtn.addEventListener("click", () => openIntakeProposals());
      return el("div", { className: "ai-reply-action-btns ai-auto-staged-row" }, [openBtn]);
    }

    if (!proposalsInfo.count || !proposalsInfo.rawJson) return null;
    const count = proposalsInfo.count;
    const plural = count === 1 ? "" : "s";

    const stageBtn = el("button", {
      type: "button",
      className: "btn btn-primary tiny",
      textContent: `Stage ${count} proposal${plural} in AI Intake`,
    });
    const openBtn = el("button", {
      type: "button",
      className: "btn ghost tiny",
      textContent: "Open AI Intake",
    });

    stageBtn.addEventListener("click", async () => {
      const bridge = api();
      if (!bridge?.import_intake_proposals) {
        notify("AI Intake Proposals API is unavailable.");
        return;
      }
      stageBtn.disabled = true;
      stageBtn.textContent = "Staging…";
      try {
        const res = await bridge.import_intake_proposals(
          proposalsInfo.rawJson,
          `AI Assistant (${agentName || "Local Agent"})`
        );
        if (res?.status === "error") {
          stageBtn.disabled = false;
          stageBtn.textContent = `Stage ${count} proposal${plural} in AI Intake`;
          notify(`Could not stage proposals: ${res.message || "unknown error"}`);
          return;
        }
        stageBtn.textContent = "✓ Staged in AI Intake";
        await refreshIntakeProposals();
        notify(`Staged ${count} proposal${plural} in AI Intake Proposals.`);
      } catch (err) {
        stageBtn.disabled = false;
        stageBtn.textContent = `Stage ${count} proposal${plural} in AI Intake`;
        notify(`Failed to stage proposals: ${err?.message || err}`);
      }
    });

    openBtn.addEventListener("click", () => openIntakeProposals());

    return el("div", { className: "ai-reply-action-card" }, [
      el("div", {
        className: "ai-reply-action-title",
        textContent: `📥 ${count} project/deliverable proposal${plural} ready for review`,
      }),
      el("div", {
        className: "ai-reply-action-sub",
        textContent: "Stage into AI Intake Proposals to review and confirm before saving to tasks.json.",
      }),
      el("div", { className: "ai-reply-action-btns" }, [stageBtn, openBtn]),
    ]);
  }

  function parseLocalDateIso(isoStr) {
    const raw = String(isoStr || "").trim();
    const m = raw.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
    if (m) return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    const us = raw.match(/^(\d{1,2})\/(\d{1,2})\/(\d{2,4})/);
    if (us) {
      let y = Number(us[3]);
      if (y < 100) y += 2000;
      return new Date(y, Number(us[1]) - 1, Number(us[2]));
    }
    return new Date();
  }

  function matchProjectAndDeliverable(entry) {
    const projects = getProjectsDb();
    const pid = String(entry?.projectId || "").trim().toLowerCase();
    const pname = String(entry?.projectName || "").trim().toLowerCase();
    let project = projects.find((p) => pid && String(p?.id || "").trim().toLowerCase() === pid) || null;
    if (!project && pname) {
      project = projects.find((p) => {
        const hay = `${p?.id || ""} ${p?.name || ""} ${p?.nick || ""}`.toLowerCase();
        return hay.includes(pname) || (p?.nick && pname.includes(String(p.nick).toLowerCase()));
      }) || null;
    }
    if (!project) return { project: null, deliverable: null };

    const dname = String(entry?.deliverableName || "").trim().toLowerCase();
    const dlvs = Array.isArray(project.deliverables) ? project.deliverables : [];
    let deliverable =
      dlvs.find((d) => dname && String(d?.name || "").trim().toLowerCase() === dname) ||
      dlvs.find((d) => dname && String(d?.name || "").trim().toLowerCase().includes(dname)) ||
      dlvs[0] ||
      { id: "", name: entry?.deliverableName || "Deliverable" };
    return { project, deliverable };
  }

  function buildTimesheetActionCard(tsInfo) {
    if (!tsInfo || !Array.isArray(tsInfo.entries) || !tsInfo.entries.length) return null;
    const rowsEl = el("div", { className: "ai-reply-action-list" });
    for (const item of tsInfo.entries) {
      const label = [item.projectId, item.projectName || item.deliverableName].filter(Boolean).join(" · ");
      rowsEl.appendChild(
        el("div", { className: "ai-reply-action-row" }, [
          el("span", { textContent: `${label}${item.deliverableName ? ` — ${item.deliverableName}` : ""}` }),
          el("span", { className: "ai-reply-action-row-hours", textContent: `${Number(item.hours).toFixed(1)}h` }),
        ])
      );
    }

    const applyBtn = el("button", {
      type: "button",
      className: "btn btn-primary tiny",
      textContent: `Apply ${Number(tsInfo.totalHours || 0).toFixed(1)} hrs to Timesheet`,
    });
    const openTabBtn = el("button", {
      type: "button",
      className: "btn ghost tiny",
      textContent: "Open Timesheets",
    });

    applyBtn.addEventListener("click", async () => {
      const resetLabel = `Apply ${Number(tsInfo.totalHours || 0).toFixed(1)} hrs to Timesheet`;
      if (IS_POPOUT) {
        // Timesheets are saved by the main window; hand the entries over.
        applyBtn.disabled = true;
        applyBtn.textContent = "Sending to main window…";
        const res = await sendToMainWindow("applyTimesheet", {
          entries: tsInfo.entries,
          totalHours: tsInfo.totalHours,
        });
        if (res?.status === "ok") {
          applyBtn.textContent = "✓ Sent to Timesheet";
        } else {
          applyBtn.disabled = false;
          applyBtn.textContent = resetLabel;
          notify(res?.message || "Could not reach the main window.");
        }
        return;
      }
      if (typeof addDeliverableHoursToTimesheet !== "function") {
        notify("Timesheet helper is unavailable.");
        return;
      }
      applyBtn.disabled = true;
      applyBtn.textContent = "Applying…";
      const { applied, message } = await applyTimesheetEntries(tsInfo);
      notify(message);
      if (applied > 0) {
        applyBtn.textContent = `✓ Applied ${applied} entr${applied === 1 ? "y" : "ies"}`;
      } else {
        applyBtn.disabled = false;
        applyBtn.textContent = resetLabel;
      }
    });

    openTabBtn.addEventListener("click", () => openTimesheetsTab());

    return el("div", { className: "ai-reply-action-card" }, [
      el("div", {
        className: "ai-reply-action-title",
        textContent: `⏱️ ${tsInfo.count} timesheet entr${tsInfo.count === 1 ? "y" : "ies"} ready (${Number(tsInfo.totalHours || 0).toFixed(1)} hrs total)`,
      }),
      rowsEl,
      el("div", { className: "ai-reply-action-btns" }, [applyBtn, openTabBtn]),
    ]);
  }

  // Main window only: adds AI-suggested hours to the timesheet and saves them.
  async function applyTimesheetEntries(tsInfo) {
    const entries = Array.isArray(tsInfo?.entries) ? tsInfo.entries : [];
    const totalHours = Number(tsInfo?.totalHours || 0).toFixed(1);
    if (typeof addDeliverableHoursToTimesheet !== "function") {
      return { applied: 0, message: "Timesheet helper is unavailable." };
    }
    let applied = 0;
    const skipped = [];
    for (const item of entries) {
      const { project, deliverable } = matchProjectAndDeliverable(item);
      if (!project) {
        skipped.push(item.projectId || item.projectName || "unknown project");
        continue;
      }
      try {
        await addDeliverableHoursToTimesheet(project, deliverable, item.hours, parseLocalDateIso(item.date));
        applied += 1;
      } catch (err) {
        skipped.push(`${item.projectId || item.projectName}: ${err?.message || err}`);
      }
    }
    if (applied > 0 && typeof renderTimesheets === "function") {
      try { renderTimesheets(); } catch {}
    }
    let message;
    if (applied > 0) {
      message = skipped.length
        ? `Applied ${applied} timesheet entry(s); skipped ${skipped.length} (${skipped[0]}).`
        : `Applied ${applied} entry(s) (${totalHours} hrs) to your Timesheet.`;
    } else {
      message = `Could not match projects for timesheet entries (${skipped.join("; ")}).`;
    }
    return { applied, skipped, message };
  }

  // Opens the draft in Outlook (the new Outlook when installed, else classic).
  // Falls back to copying it to the clipboard.
  async function openEmailDraftInOutlook(draft) {
    const bridge = api();
    if (!bridge?.ai_agent_create_outlook_draft) {
      notify("Outlook draft integration is unavailable.");
      return false;
    }
    const res = await bridge.ai_agent_create_outlook_draft(draft);
    if (res?.status === "ok") {
      notify(res.client === "new" ? "Opened the draft in Outlook." : "Opened the draft in classic Outlook.");
      return true;
    }
    notify(`Outlook unavailable (${res?.message || "copied to clipboard instead"}).`);
    void copyToClipboard(`Subject: ${draft.subject}\n\n${draft.body}`);
    return false;
  }

  function buildEmailDraftActionCard(draft) {
    if (!draft || (!draft.subject && !draft.body)) return null;
    const openBtn = el("button", {
      type: "button",
      className: "btn btn-primary tiny",
      textContent: "✉️ Open Draft in Outlook",
    });
    const copyBtn = el("button", {
      type: "button",
      className: "btn ghost tiny",
      textContent: "Copy Email",
    });

    openBtn.addEventListener("click", async () => {
      openBtn.disabled = true;
      openBtn.textContent = "Opening Outlook…";
      const ok = await openEmailDraftInOutlook(draft);
      openBtn.disabled = false;
      openBtn.textContent = ok ? "✓ Opened in Outlook" : "✉️ Open Draft in Outlook";
    });

    copyBtn.addEventListener("click", () => {
      const full = [
        draft.to ? `To: ${draft.to}` : "",
        draft.cc ? `CC: ${draft.cc}` : "",
        draft.subject ? `Subject: ${draft.subject}` : "",
        "",
        draft.body || "",
      ]
        .filter((l, i, arr) => l || (i > 0 && arr[i - 1]))
        .join("\n");
      void copyToClipboard(full).then((ok) => {
        if (ok) {
          copyBtn.textContent = "Copied";
          window.setTimeout(() => { copyBtn.textContent = "Copy Email"; }, 1600);
        }
      });
    });

    return el("div", { className: "ai-reply-action-card" }, [
      el("div", { className: "ai-reply-action-title", textContent: "✉️ Email draft ready" }),
      el("div", {
        className: "ai-email-draft-meta",
        textContent: [draft.to ? `To: ${draft.to}` : "", draft.subject ? `Subject: ${draft.subject}` : ""]
          .filter(Boolean)
          .join(" · "),
      }),
      el("div", { className: "ai-reply-action-btns" }, [openBtn, copyBtn]),
    ]);
  }

  // Chats are read-only until the agent asks to save something: the reply carries
  // a writeAccessRequest, and allowing it turns on file writing for this chat and
  // tells the agent to go ahead.
  function buildWriteAccessCard(msg, request) {
    const chat = getActiveChat();
    const granted = Boolean(msg.writeAccessGranted);
    const canWrite = getSelectedAgent().isCliHeadless !== false;
    const btn = el("button", {
      type: "button",
      className: "btn btn-primary tiny",
      textContent: granted ? "✓ File writing allowed" : "Allow file writing",
      title: canWrite ? "" : `${getSelectedAgent().displayName} can't save files from the app.`,
      disabled: granted || !canWrite || Boolean(chat.busy),
    });
    btn.addEventListener("click", () => void grantWriteAccess(msg));
    return el("div", { className: "ai-reply-action-card" }, [
      el("div", { className: "ai-reply-action-title", textContent: "📝 Needs permission to save files" }),
      el("div", {
        className: "ai-reply-action-sub",
        textContent: `${request?.reason ? `${request.reason} ` : ""}Files go to this chat's own output folder; your project files and records aren't changed.`,
      }),
      el("div", { className: "ai-reply-action-btns" }, [btn]),
    ]);
  }

  async function grantWriteAccess(msg) {
    const chat = getActiveChat();
    if (chat.busy || msg.writeAccessGranted) return;
    chat.allowOutputWrites = true;
    msg.writeAccessGranted = true;
    refreshWriteAccessChip();
    renderTranscript();
    await sendMessage("File writing is allowed now. Go ahead and save the files.");
  }

  function refreshWriteAccessChip() {
    const chip = byId("aiWriteAccessChip");
    if (!chip) return;
    const chat = getActiveChat();
    chip.hidden = !chat?.allowOutputWrites;
  }

  function revokeWriteAccess() {
    const chat = getActiveChat();
    if (!chat || !chat.allowOutputWrites) return;
    chat.allowOutputWrites = false;
    refreshWriteAccessChip();
    notify("File writing turned off for this chat.", 2500);
  }

  function buildPdfEditorActionCard(pdfActions) {
    if (!Array.isArray(pdfActions) || !pdfActions.length) return null;
    const btns = el("div", { className: "ai-reply-action-btns" });
    for (const act of pdfActions.slice(0, 6)) {
      const btn = el("button", {
        type: "button",
        className: "btn btn-primary tiny",
        textContent: `📄 ${act.label || "Open in AciesPDFEditor"}`,
        title: act.path,
      });
      btn.addEventListener("click", async () => {
        const bridge = api();
        if (!bridge?.ai_agent_open_in_pdf_editor) return;
        const res = await bridge.ai_agent_open_in_pdf_editor(act.path, false);
        if (res?.status === "ok") {
          notify(`Opened ${act.label || "PDF"} in AciesPDFEditor.`);
        } else {
          notify(res?.message || "Could not launch AciesPDFEditor.");
        }
      });
      btns.appendChild(btn);
    }
    return el("div", { className: "ai-reply-action-card" }, [
      el("div", { className: "ai-reply-action-title", textContent: "📄 AciesPDFEditor" }),
      btns,
    ]);
  }

  // The agent can't reach project folders, so it proposes emails to file and the
  // engineer confirms each one; the app then saves the email and its attachments
  // from classic Outlook. The saved folder is kept on the item (saved with the
  // chat's actions), so a saved row stays saved when the chat is reopened.
  function buildEmailSavesActionCard(savesInfo) {
    const items = Array.isArray(savesInfo?.items) ? savesInfo.items : [];
    if (!items.length) return null;

    const rowsEl = el("div", { className: "ai-reply-action-list" });
    items.forEach((item) => {
      const saved = item.savedFolder ? { folder: item.savedFolder } : null;
      const project = [item.projectId, item.projectName].filter(Boolean).join(" ");
      const received = String(item.receivedAt || "").slice(0, 10);
      const attachments = Array.isArray(item.attachments) && item.attachments.length
        ? ` · ${item.attachments.length} attachment${item.attachments.length === 1 ? "" : "s"}`
        : "";
      const whereEl = el("div", {
        className: "ai-email-save-where",
        textContent: saved?.folder ? `Saved to ${saved.folder}` : `${project} › ${item.destination}`,
        title: item.reason || "",
      });
      const saveBtn = el("button", {
        type: "button",
        className: saved?.folder ? "btn ghost tiny" : "btn btn-primary tiny",
        textContent: saved?.folder ? "Open folder" : "Save",
        title: saved?.folder || `Save this email and its attachments to ${item.destination}`,
      });
      saveBtn.addEventListener("click", async () => {
        const bridge = api();
        if (item.savedFolder) {
          await bridge?.open_path?.(item.savedFolder);
          return;
        }
        if (!bridge?.ai_agent_save_email_to_project) {
          notify("Email filing is unavailable in this window.");
          return;
        }
        saveBtn.disabled = true;
        saveBtn.textContent = "Saving…";
        const res = await bridge.ai_agent_save_email_to_project(item);
        if (res?.status === "success") {
          item.savedFolder = res.folder;
          const count = Number(res.attachmentCount || 0);
          notify(`Saved the email${count ? ` and ${count} attachment${count === 1 ? "" : "s"}` : ""}.`);
          renderTranscript();
          void saveChatToHistory(getActiveChat());
        } else {
          saveBtn.disabled = false;
          saveBtn.textContent = "Save";
          notify(res?.message || "Could not save the email.");
        }
      });
      rowsEl.appendChild(
        el("div", { className: "ai-email-save-row" }, [
          el("div", { className: "ai-email-save-text" }, [
            el("div", {
              className: "ai-email-save-subject",
              textContent: item.subject || item.description,
            }),
            el("div", {
              className: "ai-email-save-meta",
              textContent: [item.sender, received].filter(Boolean).join(" · ") + attachments,
            }),
            whereEl,
          ]),
          saveBtn,
        ])
      );
    });

    const count = items.length;
    return el("div", { className: "ai-reply-action-card" }, [
      el("div", {
        className: "ai-reply-action-title",
        textContent: `📁 ${count} email${count === 1 ? "" : "s"} to file in project folders`,
      }),
      el("div", {
        className: "ai-reply-action-sub",
        textContent: "Nothing is saved until you click Save. Each saves the email and all its attachments from classic Outlook.",
      }),
      rowsEl,
    ]);
  }

  function resolveClientPanelScheduleTarget(psInfo) {
    const projectId = String(psInfo?.projectId || state.focusProjectId || "").trim();
    const explicit = String(psInfo?.outputPath || "").trim();
    const proj = projectId
      ? getProjectsDb().find((p) => String(p?.id || "").trim() === projectId) || null
      : getFocusedProject();
    const projectFolder = proj ? focusedProjectFolder(proj) : "";
    const electricalDir = projectFolder ? `${projectFolder.replace(/[\\/]+$/, "")}\\Electrical` : "";
    let outputPath = explicit ? explicit.replace(/\//g, "\\") : "";
    if (!outputPath && electricalDir) {
      const defaultFile = projectId
        ? `${projectId} Panels.xlsx`
        : psInfo?.panels?.length === 1 && psInfo.panels[0]?.panelName
        ? `Panel ${psInfo.panels[0].panelName}.xlsx`
        : "Panel Schedules.xlsx";
      outputPath = `${electricalDir}\\${defaultFile}`;
    }
    const parts = outputPath.split(/[\\/]/).filter(Boolean);
    const fileName = parts.length ? parts[parts.length - 1] : "";
    return {
      projectId,
      projectFolder,
      electricalDir,
      outputPath,
      fileName,
      exists: false,
      suggestedMode: psInfo?.mode === "existing" ? "existing" : "new",
    };
  }

  function openPanelScheduleStudioWithPayload(panels, launchContext) {
    if (IS_POPOUT) {
      void sendToMainWindow("openPanelScheduleStudio", { panels, launchContext });
      return;
    }
    if (typeof window.openPanelScheduleStudio === "function") {
      window.openPanelScheduleStudio({
        ...(launchContext || {}),
        preloadPanels: panels,
      });
    } else {
      notify("Panel Schedule AI Studio is unavailable.");
    }
  }

  function buildPanelScheduleActionCard(psInfo) {
    if (!psInfo || !Array.isArray(psInfo.panels) || !psInfo.panels.length) return null;
    const panels = psInfo.panels;
    const panelNames = panels.map((p) => p.panelName || "Panel").join(", ");
    const targetState = resolveClientPanelScheduleTarget(psInfo);

    const rowsEl = el("div", { className: "ai-reply-action-list" });
    for (const pnl of panels) {
      const leftMeta = [
        `Panel ${pnl.panelName || "Panel"}`,
        pnl.condition || "",
        pnl.voltage || "",
        pnl.mainRequirement || pnl.busRating || "",
      ]
        .filter(Boolean)
        .join(" · ");
      const cktCount = Number.isFinite(Number(pnl.activeCircuitCount))
        ? Number(pnl.activeCircuitCount)
        : Array.isArray(pnl.circuits)
        ? pnl.circuits.length
        : 0;
      const kvaVal = Number(pnl.connectedKva || 0);
      const rightMeta = [
        `${cktCount} ckt${cktCount === 1 ? "" : "s"}`,
        kvaVal > 0 ? `${kvaVal.toFixed(2)} kVA` : "",
      ]
        .filter(Boolean)
        .join(" · ");
      rowsEl.appendChild(
        el("div", { className: "ai-reply-action-row" }, [
          el("span", { textContent: leftMeta }),
          el("span", { className: "ai-reply-action-row-hours", textContent: rightMeta }),
        ])
      );
    }

    const pathEl = el("div", {
      className: "ai-panel-export-path",
      textContent: targetState.outputPath
        ? `Target: ${targetState.outputPath}`
        : "Choose destination workbook on save",
      title: targetState.outputPath || "",
    });
    const resultEl = el("div", { className: "ai-panel-export-result", hidden: true });

    const saveBtn = el("button", {
      type: "button",
      className: "btn btn-primary tiny",
      textContent: targetState.fileName ? `💾 Save ${targetState.fileName}` : "💾 Save Excel Workbook…",
    });
    const saveAsBtn = el("button", {
      type: "button",
      className: "btn ghost tiny",
      textContent: "Save As…",
    });
    const studioBtn = el("button", {
      type: "button",
      className: "btn ghost tiny",
      textContent: "Open in Panel Schedule Studio",
    });
    const openExcelBtn = el("button", {
      type: "button",
      className: "btn ghost tiny",
      textContent: "Open Excel",
      hidden: true,
    });
    const showFolderBtn = el("button", {
      type: "button",
      className: "btn ghost tiny",
      textContent: "Show in Folder",
      hidden: true,
    });

    let lastSavedPath = "";

    const refreshSaveLabel = () => {
      if (targetState.fileName) {
        saveBtn.textContent = targetState.exists
          ? `💾 Add to ${targetState.fileName}`
          : `💾 Save ${targetState.fileName}`;
      } else {
        saveBtn.textContent = "💾 Save Excel Workbook…";
      }
      pathEl.textContent = targetState.outputPath
        ? `${targetState.exists ? "Append to existing" : "Target"}: ${targetState.outputPath}`
        : "Choose destination workbook on save";
      pathEl.title = targetState.outputPath || "";
    };

    const bridge = api();
    if (bridge?.ai_agent_resolve_panel_schedule_target) {
      void bridge
        .ai_agent_resolve_panel_schedule_target({
          projectId: targetState.projectId,
          outputPath: psInfo.outputPath || "",
          panels,
        })
        .then((res) => {
          if (res?.status !== "ok") return;
          if (res.outputPath) targetState.outputPath = res.outputPath;
          if (res.fileName) targetState.fileName = res.fileName;
          if (res.electricalDir) targetState.electricalDir = res.electricalDir;
          if (res.projectFolder) targetState.projectFolder = res.projectFolder;
          targetState.exists = Boolean(res.exists);
          targetState.suggestedMode = res.suggestedMode || targetState.suggestedMode;
          if (!lastSavedPath) refreshSaveLabel();
        })
        .catch(() => {});
    }

    const runExport = async (choosePathFirst = false) => {
      const activeBridge = api();
      if (!activeBridge?.ai_agent_export_panel_schedule) {
        notify("Panel schedule export works only in the desktop app.");
        return;
      }

      let destPath = targetState.outputPath;
      let exportMode = psInfo.mode || "auto";

      if (choosePathFirst || !destPath) {
        if (!activeBridge.panel_studio_choose_save_path) {
          notify("Save dialog is unavailable.");
          return;
        }
        const defaultName =
          targetState.fileName ||
          (targetState.projectId
            ? `${targetState.projectId} Panels.xlsx`
            : panels.length === 1
            ? `Panel ${panels[0].panelName || "Schedule"}.xlsx`
            : "Panel Schedules.xlsx");
        const fmt = defaultName.toLowerCase().endsWith(".xls") ? "xls" : "xlsx";
        const picked = await activeBridge.panel_studio_choose_save_path(
          defaultName,
          fmt,
          targetState.electricalDir || targetState.projectFolder || null
        );
        if (!picked || picked.status === "cancelled") return;
        if (picked.status === "error" || !picked.path) {
          notify(picked?.message || "Could not choose a save path.");
          return;
        }
        destPath = picked.path;
        targetState.outputPath = destPath;
        const pParts = destPath.split(/[\\/]/).filter(Boolean);
        targetState.fileName = pParts.length ? pParts[pParts.length - 1] : defaultName;
        exportMode = "auto";
      }

      saveBtn.disabled = true;
      saveAsBtn.disabled = true;
      saveBtn.textContent = "Saving…";
      try {
        const res = await activeBridge.ai_agent_export_panel_schedule({
          projectId: targetState.projectId,
          outputPath: destPath,
          mode: exportMode,
          replaceExistingSheets: Boolean(psInfo.replaceExistingSheets),
          panels,
        });
        if (res?.status !== "success") {
          saveBtn.disabled = false;
          saveAsBtn.disabled = false;
          refreshSaveLabel();
          notify(`Panel schedule export failed: ${res?.message || "unknown error"}`);
          return;
        }
        lastSavedPath = res.path || destPath;
        targetState.outputPath = lastSavedPath;
        targetState.exists = true;
        const sheetsLabel = Array.isArray(res.sheets) && res.sheets.length ? res.sheets.join(", ") : panelNames;
        const backupNote = res.backupPath ? " (backup saved)" : "";
        saveBtn.disabled = false;
        saveAsBtn.disabled = false;
        saveBtn.textContent = `✓ Saved ${targetState.fileName || "Workbook"}`;
        pathEl.textContent = `Saved: ${lastSavedPath}`;
        pathEl.title = lastSavedPath;
        resultEl.hidden = false;
        resultEl.textContent = `Exported sheet${Array.isArray(res.sheets) && res.sheets.length === 1 ? "" : "s"}: ${sheetsLabel}${backupNote}`;
        openExcelBtn.hidden = false;
        showFolderBtn.hidden = false;
        notify(`Saved panel schedule (${sheetsLabel}) to ${targetState.fileName || lastSavedPath}.`);
      } catch (err) {
        saveBtn.disabled = false;
        saveAsBtn.disabled = false;
        refreshSaveLabel();
        notify(`Panel schedule export failed: ${err?.message || err}`);
      }
    };

    saveBtn.addEventListener("click", () => void runExport(false));
    saveAsBtn.addEventListener("click", () => void runExport(true));
    studioBtn.addEventListener("click", () => {
      openPanelScheduleStudioWithPayload(panels, {
        projectId: targetState.projectId,
        projectPath: targetState.projectFolder,
        electricalDir: targetState.electricalDir,
        outputPath: targetState.outputPath,
        mode: targetState.exists ? "existing" : "new",
        replaceExistingSheets: Boolean(psInfo.replaceExistingSheets),
      });
    });
    openExcelBtn.addEventListener("click", async () => {
      if (!lastSavedPath) return;
      const activeBridge = api();
      const res = activeBridge?.panel_studio_open_path
        ? await activeBridge.panel_studio_open_path(lastSavedPath, false)
        : await activeBridge?.open_path?.(lastSavedPath);
      if (res?.status === "error") notify(res.message || "Could not open Excel file.");
    });
    showFolderBtn.addEventListener("click", async () => {
      if (!lastSavedPath) return;
      const activeBridge = api();
      const res = await activeBridge?.panel_studio_open_path?.(lastSavedPath, true);
      if (res?.status === "error") notify(res.message || "Could not open folder.");
    });

    return el("div", { className: "ai-reply-action-card" }, [
      el("div", {
        className: "ai-reply-action-title",
        textContent:
          panels.length === 1
            ? `⚡ Panel Schedule ready — ${panels[0].panelName || "Panel"}`
            : `⚡ ${panels.length} Panel Schedules ready (${panelNames})`,
      }),
      rowsEl,
      pathEl,
      resultEl,
      el("div", { className: "ai-reply-action-btns" }, [
        saveBtn,
        saveAsBtn,
        studioBtn,
        openExcelBtn,
        showFolderBtn,
      ]),
    ]);
  }

  function findPreviousUserMessage(msgIndex) {
    if (!Number.isInteger(msgIndex) || msgIndex <= 0) return null;
    for (let i = msgIndex - 1; i >= 0; i -= 1) {
      if (state.messages[i]?.role === "user" && state.messages[i]?.text) {
        return state.messages[i];
      }
    }
    return null;
  }

  function renderMessageNode(msg, msgIndex = -1) {
    if (msg.role === "system") {
      return el("div", { className: "ai-msg-row is-system" }, [
        el("div", { className: "ai-system-pill", textContent: msg.text }),
      ]);
    }

    if (msg.role === "user") {
      const children = [];
      if (Array.isArray(msg.images) && msg.images.length) {
        const thumbs = el("div", { className: "ai-user-thumbs" });
        for (const img of msg.images) {
          if (img?.dataUrl) {
            thumbs.appendChild(
              el("img", {
                className: "ai-user-thumb",
                src: img.dataUrl,
                alt: img.name || "Screenshot",
                title: img.name || "Screenshot",
              })
            );
          }
        }
        if (thumbs.children.length) children.push(thumbs);
      }
      if (Array.isArray(msg.files) && msg.files.length) {
        children.push(
          el(
            "div",
            { className: "ai-user-files" },
            msg.files.map((f) =>
              el("span", { className: "ai-user-file", title: f.name }, [
                el("span", { textContent: attachmentIcon(f.name) }),
                el("span", { className: "ai-pending-file-name", textContent: f.name }),
              ])
            )
          )
        );
      }
      children.push(el("div", { className: "ai-user-bubble", textContent: msg.text }));
      if (Array.isArray(msg.tags) && msg.tags.length) {
        children.push(el("div", { className: "ai-user-tags", textContent: `with ${msg.tags.join(" · ")}` }));
      }
      return el("div", { className: "ai-msg-row is-user" }, children);
    }

    // Assistant message
    const copyBtn = el("button", {
      type: "button",
      className: "ai-copy-reply-btn",
      textContent: "Copy",
      title: "Copy response Markdown",
    });
    copyBtn.addEventListener("click", () => {
      void copyToClipboard(msg.text || "").then((ok) => {
        if (ok) {
          copyBtn.textContent = "Copied";
          window.setTimeout(() => { copyBtn.textContent = "Copy"; }, 1600);
        }
      });
    });

    const elapsedStr = msg.elapsedSeconds ? `${Number(msg.elapsedSeconds).toFixed(1)}s` : "";
    const head = el("div", { className: "ai-assistant-head" }, [
      el("span", { className: "ai-assistant-label" }, [
        el("span", { className: "ai-assistant-badge-dot" }),
        el("span", { textContent: msg.agentDisplayName || "Assistant" }),
      ]),
      el("span", { className: "ai-assistant-meta-right" }, [
        elapsedStr ? el("span", { textContent: elapsedStr }) : null,
        msg.text ? copyBtn : null,
      ]),
    ]);

    const card = el("div", {
      className: `ai-assistant-card${msg.isError ? " is-error" : ""}`,
    });

    if (msg.text) {
      card.appendChild(renderMarkdownDom(msg.text));
    }

    if (Array.isArray(msg.activity) && msg.activity.length) {
      const details = el("details", { className: "ai-activity-details" }, [
        el("summary", { textContent: `Activity (${msg.activity.length} step${msg.activity.length === 1 ? "" : "s"})` }),
        el("pre", { className: "ai-activity-log", textContent: msg.activity.join("\n") }),
      ]);
      card.appendChild(details);
    }

    if (msg.isAuthError) {
      const signInBtn = el("button", {
        type: "button",
        className: "btn btn-primary tiny",
        textContent: `🔑 Sign in to ${msg.agentDisplayName || "Agent"}`,
      });
      signInBtn.addEventListener("click", () => void signInSelectedAgent());
      card.appendChild(
        el("div", { className: "ai-reply-action-card is-warning" }, [
          el("div", { className: "ai-reply-action-title", textContent: "Authentication required" }),
          el("div", { className: "ai-reply-action-btns" }, [signInBtn]),
        ])
      );
    }

    if ((msg.isError || msg.isCancelled) && !msg.isAuthError) {
      const prevUser = findPreviousUserMessage(msgIndex);
      if (prevUser) {
        const retryBtn = el("button", {
          type: "button",
          className: "btn tiny",
          textContent: "↻ Retry prompt",
          disabled: Boolean(state.busy),
        });
        retryBtn.addEventListener("click", () => {
          if (state.busy) return;
          void sendMessage(prevUser.text, prevUser.images || [], {
            quickCommand: prevUser.quickCommand || "",
            files: prevUser.files || [],
          });
        });
        card.appendChild(el("div", { className: "ai-retry-row" }, [retryBtn]));
      }
    }

    const actions = msg.actions || {};
    const proposalsPayload = actions.proposals || msg.proposals;
    if (proposalsPayload) {
      const cardEl = buildProposalActionCard(proposalsPayload, msg.agentDisplayName);
      if (cardEl) card.appendChild(cardEl);
    }
    if (actions.timesheetEntries) {
      const tsEl = buildTimesheetActionCard(actions.timesheetEntries);
      if (tsEl) card.appendChild(tsEl);
    }
    if (actions.emailDraft) {
      const emailEl = buildEmailDraftActionCard(actions.emailDraft);
      if (emailEl) card.appendChild(emailEl);
    }
    if (actions.pdfEditorActions) {
      const pdfEl = buildPdfEditorActionCard(actions.pdfEditorActions);
      if (pdfEl) card.appendChild(pdfEl);
    }
    if (actions.panelScheduleExport) {
      const psEl = buildPanelScheduleActionCard(actions.panelScheduleExport);
      if (psEl) card.appendChild(psEl);
    }
    if (actions.emailSaves) {
      const saveEl = buildEmailSavesActionCard(actions.emailSaves);
      if (saveEl) card.appendChild(saveEl);
    }
    if (actions.writeAccessRequest) {
      card.appendChild(buildWriteAccessCard(msg, actions.writeAccessRequest));
    }

    return el("div", { className: "ai-msg-row is-assistant" }, [head, card]);
  }

  function renderTranscript() {
    renderEmptyState();
    const host = byId("aiMessagesHost");
    if (!host) return;
    host.textContent = "";
    state.messages.forEach((msg, idx) => {
      host.appendChild(renderMessageNode(msg, idx));
    });
    if (activeAssistantNodes?.row) {
      host.appendChild(activeAssistantNodes.row);
    }
  }

  function updateLiveStreamPreview(nodes, rawText) {
    if (!nodes?.streamPre) return;
    const cleanPreview = sanitizeLiveStreamPreview(rawText || "");
    if (!cleanPreview || !cleanPreview.trim()) {
      if (nodes.lastRenderedPreview) {
        nodes.lastRenderedPreview = "";
        nodes.streamPre.textContent = "";
      }
      nodes.streamPre.hidden = true;
      return false;
    }
    nodes.streamPre.hidden = false;
    if (cleanPreview === nodes.lastRenderedPreview) return false;
    nodes.lastRenderedPreview = cleanPreview;
    nodes.streamPre.textContent = "";
    nodes.streamPre.appendChild(renderMarkdownDom(cleanPreview));
    return true;
  }

  function createLiveAssistantRow(agentName, chat = null) {
    const elapsedText = chat && chat.elapsedSeconds ? `${chat.elapsedSeconds.toFixed(1)}s` : "0.0s";
    const timerSpan = el("span", { textContent: elapsedText });
    const head = el("div", { className: "ai-assistant-head" }, [
      el("span", { className: "ai-assistant-label" }, [
        el("span", { className: "ai-assistant-badge-dot" }),
        el("span", { textContent: agentName }),
      ]),
      el("span", { className: "ai-assistant-meta-right" }, [timerSpan]),
    ]);

    const phraseIdx = chat ? chat.thinkingIndex % THINKING_PHRASES.length : 0;
    const phraseSpan = el("span", { textContent: THINKING_PHRASES[phraseIdx] });
    const thinkingRow = el("div", { className: "ai-thinking-row" }, [
      el("span", { className: "ai-spinner" }),
      phraseSpan,
    ]);
    const streamPre = el("div", {
      className: "ai-stream-preview",
      hidden: true,
    });
    const actList = Array.isArray(chat?.activity) ? chat.activity : [];
    const activitySummary = el("summary", {
      textContent: actList.length ? `Live activity (${actList.length})` : "Live activity",
    });
    const activityPre = el("pre", {
      className: "ai-activity-log",
      textContent: actList.join("\n"),
    });
    const activityDetails = el("details", { className: "ai-activity-details", hidden: !actList.length }, [
      activitySummary,
      activityPre,
    ]);

    const card = el("div", { className: "ai-assistant-card" }, [
      thinkingRow,
      streamPre,
      activityDetails,
    ]);

    const row = el("div", { className: "ai-msg-row is-assistant" }, [head, card]);
    const nodes = {
      row,
      timerSpan,
      phraseSpan,
      streamPre,
      activityDetails,
      activitySummary,
      activityPre,
      lastRenderedPreview: "",
    };
    updateLiveStreamPreview(nodes, chat?.streamText || "");
    return nodes;
  }

  // =========================================================================
  //  Sending, Parallel Background Polling, Stopping & Persisting History
  // =========================================================================

  function refreshComposerBusyUi() {
    const active = getActiveChat();
    state.busy = Boolean(active.busy);
    state.activeRunId = active.activeRunId || null;
    updateAgentHeader();
    updateSendButton();
    refreshWriteAccessChip();
    const attachBtn = byId("aiAttachImageBtn");
    if (attachBtn) attachBtn.disabled = state.busy;
    document.querySelectorAll(".ai-suggestion-card").forEach((b) => {
      b.disabled = state.busy;
    });
  }

  function updateSendButton() {
    const sendBtn = byId("aiSendBtn");
    const sendIcon = byId("aiSendIcon");
    const stopIcon = byId("aiStopIcon");
    const input = byId("aiChatInput");
    if (!sendBtn) return;

    const active = getActiveChat();
    const stopping = Boolean(state.busy && active?.cancelRequested);
    if (sendIcon) sendIcon.hidden = state.busy;
    if (stopIcon) stopIcon.hidden = !state.busy;
    const hasContent = Boolean(input?.value.trim()) || hasPendingAttachments();
    const uploading = isUploadingAttachments();
    sendBtn.disabled = stopping || (!state.busy && (!hasContent || uploading));
    sendBtn.title = stopping ? "Stopping…" : state.busy ? "Stop this chat (Esc)" : uploading ? "Attaching files…" : "Send (Enter)";
    sendBtn.setAttribute("aria-label", stopping ? "Stopping response" : state.busy ? "Stop response" : "Send message");
  }

  function autoResizeInput() {
    const input = byId("aiChatInput");
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(150, Math.max(30, input.scrollHeight))}px`;
  }

  function updateDictationButton() {
    const button = byId("aiDictateBtn");
    if (button) {
      button.hidden = window.pywebview?.platform !== "edgechromium" || !api()?.ai_assistant_start_dictation;
    }
  }

  async function startDictation() {
    const button = byId("aiDictateBtn");
    const input = byId("aiChatInput");
    const bridge = api();
    if (!input || !button || button.hidden || button.disabled || !bridge?.ai_assistant_start_dictation) return;

    input.focus({ preventScroll: true });
    if (document.activeElement !== input) return;

    button.disabled = true;
    const fallback = "With the message field selected, press Win+H to start Windows voice typing.";
    try {
      const result = await bridge.ai_assistant_start_dictation(IS_POPOUT);
      if (result?.status !== "ok") notify(result?.message || fallback);
    } catch {
      notify(fallback);
    } finally {
      button.disabled = false;
    }
  }

  async function saveChatToHistory(chat) {
    const bridge = api();
    if (!bridge?.ai_agent_save_history || !chat || !chat.messages.length) return;
    const focused = chat.focusProjectId
      ? getProjectsDb().find((p) => String(p?.id || "").trim().toLowerCase() === chat.focusProjectId.toLowerCase()) || null
      : null;
    const firstUser = chat.messages.find((m) => m.role === "user")?.text || chat.title || "Chat";
    const session = {
      id: chat.id,
      title: firstUser.split("\n")[0].slice(0, 72),
      agentKind: chat.agentKind || state.chosenAgentKind,
      agentDisplayName: chat.agentDisplayName || getSelectedAgent().displayName,
      scope: focused ? "project" : "all",
      projectId: focused ? String(focused.id || "") : chat.focusProjectId || "",
      projectName: focused ? String(focused.name || "") : "",
      focusDeliverableId: chat.focusDeliverableId,
      focusDeliverableName: chat.focusDeliverableName,
      contextSources: { ...chat.contextSources },
      manualContextOverride: chat.manualContextOverride,
      messages: chat.messages.map((m) => ({
        role: m.role,
        text: m.text || "",
        agentDisplayName: m.agentDisplayName || "",
        tags: m.tags || [],
        elapsedSeconds: m.elapsedSeconds || 0,
        proposals: m.proposals || null,
        actions: m.actions || null,
        quickCommand: m.quickCommand || "",
        isError: Boolean(m.isError),
        isAuthError: Boolean(m.isAuthError),
        activity: Array.isArray(m.activity) ? m.activity.slice(-20) : [],
      })),
    };
    try {
      await bridge.ai_agent_save_history(session);
    } catch (err) {
      console.warn("[ai-assistant] save history failed", err);
    }
  }

  function ensureGlobalTimers() {
    if (!state.pollTimer) {
      state.pollTimer = window.setInterval(() => void pollAllRunningChats(), POLL_INTERVAL_MS);
    }
    if (!state.thinkingTimer) {
      state.thinkingTimer = window.setInterval(() => {
        for (const chat of getRunningChats()) {
          chat.thinkingIndex = (chat.thinkingIndex + 1) % THINKING_PHRASES.length;
          if (chat.id === state.activeChatId && activeAssistantNodes?.phraseSpan) {
            activeAssistantNodes.phraseSpan.textContent = THINKING_PHRASES[chat.thinkingIndex];
          }
        }
      }, 2400);
    }
  }

  function stopTimersIfIdle() {
    if (getRunningChats().length > 0) return;
    if (state.pollTimer) {
      window.clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.thinkingTimer) {
      window.clearInterval(state.thinkingTimer);
      state.thinkingTimer = null;
    }
  }

  async function sendTypedMessage() {
    const input = byId("aiChatInput");
    const text = (input?.value || "").trim();
    if (state.busy || isUploadingAttachments() || (!text && !hasPendingAttachments())) return;

    const images = state.pendingImages.slice();
    const files = state.pendingFiles.filter((f) => f.path && !f.uploading);
    if (input) {
      input.value = "";
      autoResizeInput();
    }
    state.pendingImages = [];
    state.pendingFiles = [];
    renderPendingImages();

    const count = images.length + files.length;
    const finalText = text || (count === 1 ? "Please review this attachment." : "Please review these attachments.");
    await sendMessage(finalText, images, { files });
  }

  async function sendMessage(userText, images = [], { quickCommand = "", displayTag = "", files = [] } = {}) {
    const chat = getActiveChat();
    if (chat.busy || !userText?.trim()) return;

    // Emails ticked but never checked for this session: find out before attaching them.
    if (!quickCommand && state.contextSources.emails && !state.emailAccess) {
      await refreshEmailAccess();
      if (chat.busy) return;
    }

    const agent = getSelectedAgent();
    const focused = getFocusedProject();
    const allowOutputWrites = chat.allowOutputWrites && agent.isCliHeadless !== false;
    // Quick commands are built on the full project snapshots; the backend gives them the defaults.
    const sourceKeys = activeContextSourceKeys(state.contextSources, focused);
    const withContext = sourceKeys.length > 0 || Boolean(quickCommand);
    const tags = [];
    if (!withContext) {
      tags.push("💬 Message only");
    } else {
      tags.push(focused ? `📁 ${formatProjectShortLabel(focused)}` : `🌐 All projects (${getProjectsDb().length})`);
      if (focused && state.focusDeliverableName) tags.push(`📌 ${state.focusDeliverableName}`);
      if (!quickCommand) {
        tags.push(
          CONTEXT_SOURCE_DEFS.filter((d) => sourceKeys.includes(d.key))
            .map((d) => `${d.icon} ${d.label}`)
            .join(", ")
        );
      }
    }
    if (displayTag) tags.push(displayTag);
    if (allowOutputWrites) tags.push("File writing enabled");
    if (images.length) tags.push(images.length === 1 ? "🖼 1 image" : `🖼 ${images.length} images`);
    if (files.length) tags.push(files.length === 1 ? "📎 1 file" : `📎 ${files.length} files`);

    chat.agentKind = agent.kind;
    chat.agentDisplayName = agent.displayName;
    chat.lastQuickCommand = quickCommand || "";
    chat.hasError = false;
    chat.unread = false;
    syncActiveChatScopeFromView();
    if (chat.messages.length === 0) {
      const shortTitle = displayTag
        ? displayTag.replace(/^[^\w]+/, "").trim()
        : userText.trim().split("\n")[0];
      chat.title = shortTitle.slice(0, 36) || "Chat";
    }

    state.historyViewOpen = false;
    state.integrationsViewOpen = false;
    byId("aiIntegrationsBtn")?.classList.remove("is-active");
    byId("aiHistoryBtn")?.classList.remove("is-active");

    const conversationHistory = chat.messages
      .filter((m) => (m.role === "user" || m.role === "assistant") && !m.isError && m.text)
      .map(({ role, text }) => ({ role, text }));
    chat.messages.push({
      role: "user",
      text: userText.trim(),
      tags,
      images: images.map((i) => ({ name: i.name, dataUrl: i.dataUrl })),
      files: files.map((f) => ({ name: f.name })),
    });
    syncViewStateFromChat(chat);
    renderActiveChatsBar();
    renderTranscript();
    scrollTranscriptToBottom(true);

    if (!agent.isInstalled) {
      chat.messages.push({
        role: "system",
        text: `${agent.displayName} is not installed on this PC. Click the agent name at the top to switch or re-scan.`,
      });
      renderTranscript();
      scrollTranscriptToBottom(true);
      return;
    }

    const bridge = api();
    if (!bridge?.ai_agent_start_run) {
      chat.messages.push({ role: "system", text: "Desktop backend bridge is unavailable." });
      renderTranscript();
      scrollTranscriptToBottom(true);
      return;
    }

    chat.busy = true;
    chat.streamText = "";
    chat.activity = [];
    chat.elapsedSeconds = 0;
    chat.thinkingIndex = 0;

    if (chat.id === state.activeChatId) {
      activeAssistantNodes = createLiveAssistantRow(agent.displayName, chat);
      activeAssistantChatId = chat.id;
      refreshComposerBusyUi();
      renderTranscript();
      scrollTranscriptToBottom(true);
    }
    renderActiveChatsBar();
    ensureGlobalTimers();

    try {
      const attachedPaths = images.filter((i) => i.path).map((i) => i.path);
      const attachedDataUrls = images
        .filter((i) => !i.path && i.dataUrl)
        .map((i) => ({ name: i.name, dataUrl: i.dataUrl }));

      const startRes = await bridge.ai_agent_start_run({
        agentKind: agent.kind,
        message: userText.trim(),
        conversationHistory,
        sessionId: chat.id,
        focusProjectId: chat.focusProjectId || "",
        focusDeliverableId: chat.focusDeliverableId || "",
        includeProjectFolder: Boolean(withContext && chat.focusProjectId && sourceKeys.includes("folder")),
        includeWorkspaceContext: withContext,
        contextSources: sourceKeys,
        allowOutputWrites,
        quickCommand: quickCommand || "",
        attachedImagePaths: attachedPaths,
        attachedImageDataUrls: attachedDataUrls,
        attachedFilePaths: files.map((f) => f.path),
      });

      if (startRes?.context) state.lastContextInfo = startRes.context;
      // e.g. the model can't read Outlook, so an email-sounding message ran without the inbox.
      if (startRes?.notice) {
        chat.messages.push({ role: "system", text: startRes.notice });
        if (chat.id === state.activeChatId) {
          renderTranscript();
          scrollTranscriptToBottom(true);
        }
      }

      if (startRes?.status === "desktop_handoff") {
        chat.busy = false;
        chat.activeRunId = null;
        if (chat.id === state.activeChatId) {
          activeAssistantNodes = null;
          activeAssistantChatId = "";
        }
        await copyToClipboard(startRes.promptText || "");
        chat.messages.push({
          role: "system",
          text: "Opened Antigravity Desktop with your project context staged. Your prompt has been copied to the clipboard — press Ctrl+V in Antigravity.",
        });
        stopTimersIfIdle();
        refreshComposerBusyUi();
        renderActiveChatsBar();
        if (chat.id === state.activeChatId) {
          renderTranscript();
          scrollTranscriptToBottom(true);
        }
        void saveChatToHistory(chat);
        return;
      }

      if (startRes?.status !== "started" || !startRes?.runId) {
        chat.busy = false;
        chat.activeRunId = null;
        chat.hasError = true;
        if (chat.id === state.activeChatId) {
          activeAssistantNodes = null;
          activeAssistantChatId = "";
        } else {
          chat.unread = true;
        }
        chat.messages.push({
          role: "assistant",
          agentDisplayName: agent.displayName,
          text: startRes?.message || `Failed to start ${agent.displayName}.`,
          isError: true,
        });
        stopTimersIfIdle();
        refreshComposerBusyUi();
        renderActiveChatsBar();
        if (chat.id === state.activeChatId) {
          renderTranscript();
          scrollTranscriptToBottom(true);
        }
        return;
      }

      chat.activeRunId = startRes.runId;
      if (chat.id === state.activeChatId) {
        state.activeRunId = startRes.runId;
      }
      renderActiveChatsBar();
      ensureGlobalTimers();
    } catch (err) {
      chat.busy = false;
      chat.activeRunId = null;
      chat.hasError = true;
      if (chat.id === state.activeChatId) {
        activeAssistantNodes = null;
        activeAssistantChatId = "";
      } else {
        chat.unread = true;
      }
      chat.messages.push({
        role: "assistant",
        agentDisplayName: agent.displayName,
        text: `Error launching ${agent.displayName}: ${err?.message || err}`,
        isError: true,
      });
      stopTimersIfIdle();
      refreshComposerBusyUi();
      renderActiveChatsBar();
      if (chat.id === state.activeChatId) {
        renderTranscript();
        scrollTranscriptToBottom(true);
      }
    }
  }

  async function pollAllRunningChats() {
    const running = getRunningChats().filter((c) => Boolean(c.activeRunId));
    if (!running.length) {
      stopTimersIfIdle();
      return;
    }
    const bridge = api();
    if (!bridge?.ai_agent_poll_runs && !bridge?.ai_agent_poll_run) return;

    let resultsByRunId = {};
    try {
      if (bridge.ai_agent_poll_runs) {
        const batch = await bridge.ai_agent_poll_runs(running.map((c) => c.activeRunId));
        resultsByRunId = batch?.runs || {};
      } else {
        for (const c of running) {
          const single = await bridge.ai_agent_poll_run(c.activeRunId);
          if (single) resultsByRunId[c.activeRunId] = single;
        }
      }
    } catch {
      return;
    }

    let tabsNeedRefresh = false;

    for (const chat of running) {
      const res = resultsByRunId[chat.activeRunId];
      if (!res) continue;

      const prevSec = Math.floor(chat.elapsedSeconds || 0);
      if (typeof res.elapsedSeconds === "number") {
        chat.elapsedSeconds = res.elapsedSeconds;
        if (Math.floor(res.elapsedSeconds) !== prevSec) tabsNeedRefresh = true;
      }
      if (typeof res.streamText === "string") chat.streamText = res.streamText;
      if (Array.isArray(res.activity)) chat.activity = res.activity;

      const isActiveView =
        chat.id === state.activeChatId &&
        activeAssistantChatId === chat.id &&
        activeAssistantNodes !== null;

      if (isActiveView) {
        if (typeof res.elapsedSeconds === "number") {
          activeAssistantNodes.timerSpan.textContent = `${res.elapsedSeconds.toFixed(1)}s`;
        }
        if (res.streamText && res.streamText.trim()) {
          if (updateLiveStreamPreview(activeAssistantNodes, res.streamText)) {
            scrollTranscriptToBottom(false);
          }
        }
        if (Array.isArray(res.activity) && res.activity.length) {
          activeAssistantNodes.activityDetails.hidden = false;
          activeAssistantNodes.activitySummary.textContent = `Live activity (${res.activity.length})`;
          activeAssistantNodes.activityPre.textContent = res.activity.join("\n");
          activeAssistantNodes.activityPre.scrollTop = activeAssistantNodes.activityPre.scrollHeight;
        }
      }

      if (res.status === "running") continue;

      // Terminal state for this chat (completed | error | cancelled)
      tabsNeedRefresh = true;
      chat.busy = false;
      chat.cancelRequested = false;
      chat.activeRunId = null;

      if (res.status === "cancelled") {
        const partial = (res.finalOutput || res.streamText || "").trim();
        chat.messages.push({
          role: "assistant",
          agentDisplayName: res.agentDisplayName || chat.agentDisplayName || "Assistant",
          text: partial ? `${partial}\n\n*(Stopped by user)*` : "*(Stopped by user)*",
          isCancelled: true,
          elapsedSeconds: res.elapsedSeconds || 0,
          activity: res.activity || [],
        });
      } else if (res.status === "completed") {
        if (chat.id === state.activeChatId) state.needsSignIn = false;
        chat.hasError = false;
        if (res.proposals?.autoStaged) {
          void refreshIntakeProposals();
        }
        // A freshly drafted email opens in Outlook right away; the card's button reopens it.
        const draft = res.actions?.emailDraft;
        if (draft && (draft.subject || draft.body)) {
          void openEmailDraftInOutlook(draft);
        }
        chat.messages.push({
          role: "assistant",
          agentDisplayName: res.agentDisplayName || chat.agentDisplayName || "Assistant",
          text: res.finalOutput || res.streamText || "*(Empty response)*",
          elapsedSeconds: res.elapsedSeconds || 0,
          proposals: res.proposals || null,
          actions: res.actions || null,
          quickCommand: chat.lastQuickCommand || "",
          activity: res.activity || [],
        });
      } else {
        chat.hasError = true;
        if (res.isAuthError && chat.id === state.activeChatId) {
          state.needsSignIn = true;
        }
        chat.messages.push({
          role: "assistant",
          agentDisplayName: res.agentDisplayName || chat.agentDisplayName || "Assistant",
          text: res.errorMessage || "The agent encountered an error.",
          elapsedSeconds: res.elapsedSeconds || 0,
          isError: true,
          isAuthError: Boolean(res.isAuthError),
          activity: res.activity || [],
        });
      }

      const viewingNow =
        chat.id === state.activeChatId &&
        state.open &&
        !state.historyViewOpen &&
        !state.integrationsViewOpen;

      if (chat.id === state.activeChatId) {
        activeAssistantNodes = null;
        activeAssistantChatId = "";
        syncViewStateFromChat(chat);
        refreshComposerBusyUi();
        renderTranscript();
        scrollTranscriptToBottom(true);
      }

      if (!viewingNow && res.status !== "cancelled") {
        chat.unread = true;
        const icon = res.status === "completed" ? "✓" : "!";
        notify(`${icon} ${chat.agentDisplayName || "AI"} finished: "${chat.title}"`);
      }

      void saveChatToHistory(chat);
    }

    stopTimersIfIdle();
    if (tabsNeedRefresh) {
      renderActiveChatsBar();
      updateAgentHeader();
    }
  }

  async function cancelActiveRun() {
    const chat = getActiveChat();
    if (!chat.busy || !chat.activeRunId || chat.cancelRequested) return;
    chat.cancelRequested = true;
    updateSendButton();
    const bridge = api();
    try {
      if (bridge?.ai_agent_cancel_run) {
        await bridge.ai_agent_cancel_run(chat.activeRunId);
      }
    } catch (err) {
      chat.cancelRequested = false;
      updateSendButton();
      notify(err?.message || "Could not stop the active run.", 3500);
    }
  }

  async function startNewChat() {
    // Keep any currently running chat alive in the background so the user can launch parallel tasks!
    const current = state.chats.get(state.activeChatId);
    if (current && !current.busy && current.messages.length === 0) {
      state.historyViewOpen = false;
      state.integrationsViewOpen = false;
      byId("aiHistoryBtn")?.classList.remove("is-active");
      byId("aiIntegrationsBtn")?.classList.remove("is-active");
      renderTranscript();
      byId("aiChatInput")?.focus();
      return;
    }

    // Inherit currently selected board project/deliverable if available
    let nextProjectId = "";
    let nextDlvId = "";
    let nextDlvName = "";
    if (typeof window.getAciesSelectedContext === "function") {
      const sel = window.getAciesSelectedContext();
      if (sel?.project?.id) {
        nextProjectId = String(sel.project.id);
        nextDlvId = String(sel.deliverable?.id || "");
        nextDlvName = String(sel.deliverable?.name || "");
      }
    }

    const fresh = createChatThread({
      focusProjectId: nextProjectId,
      focusDeliverableId: nextDlvId,
      focusDeliverableName: nextDlvName,
    });
    state.pendingImages = [];
    state.pendingFiles = [];
    renderPendingImages();
    switchToChat(fresh.id);
    if (current?.busy) {
      notify(`"${current.title}" is still running in the background.`);
    }
  }

  // =========================================================================
  //  History Browser
  // =========================================================================

  async function toggleHistoryView(forceOpen) {
    const next = typeof forceOpen === "boolean" ? forceOpen : !state.historyViewOpen;
    state.historyViewOpen = next;
    if (next) {
      state.integrationsViewOpen = false;
      byId("aiIntegrationsBtn")?.classList.remove("is-active");
    }
    const histBtn = byId("aiHistoryBtn");
    if (histBtn) histBtn.classList.toggle("is-active", next);
    renderEmptyState();
    if (next) {
      await loadHistoryList();
    }
  }

  // =========================================================================
  //  AI & Workflow Integrations Hub
  // =========================================================================

  async function toggleIntegrationsView(forceOpen) {
    const next = typeof forceOpen === "boolean" ? forceOpen : !state.integrationsViewOpen;
    state.integrationsViewOpen = next;
    if (next) {
      state.historyViewOpen = false;
      byId("aiHistoryBtn")?.classList.remove("is-active");
    }
    byId("aiIntegrationsBtn")?.classList.toggle("is-active", next);
    renderEmptyState();
    if (next) {
      await loadIntegrationsStatus();
    }
  }

  async function loadIntegrationsStatus() {
    const host = byId("aiIntegrationsHost");
    const bridge = api();
    if (!host) return;
    if (!bridge?.ai_agent_get_integrations_status) {
      host.textContent = "";
      host.appendChild(el("div", { className: "ai-empty-sub", textContent: "Desktop backend bridge is unavailable." }));
      return;
    }
    state.integrationsLoading = true;
    host.textContent = "";
    host.appendChild(
      el("div", { className: "ai-thinking-row" }, [
        el("span", { className: "ai-spinner" }),
        el("span", { textContent: "Checking Codex, Claude Code, Antigravity, Outlook & AciesPDFEditor…" }),
      ])
    );
    try {
      const res = await bridge.ai_agent_get_integrations_status();
      if (res?.status === "ok") {
        state.integrationsStatus = res;
        renderIntegrationsHub(res);
      } else {
        host.textContent = "";
        host.appendChild(el("div", { className: "ai-empty-sub", textContent: res?.message || "Could not load integration status." }));
      }
    } catch (err) {
      host.textContent = "";
      host.appendChild(el("div", { className: "ai-empty-sub", textContent: `Failed to check integrations: ${err?.message || err}` }));
    } finally {
      state.integrationsLoading = false;
    }
  }

  async function runIntegrationAction(actionId, payload = {}, { refreshAfter = false } = {}) {
    const bridge = api();
    if (!bridge?.ai_agent_run_integration_action) return null;
    const res = await bridge.ai_agent_run_integration_action(actionId, payload);
    if (res?.message) notify(res.message);
    if (refreshAfter) {
      await detectAgents({ silent: true });
      await loadIntegrationsStatus();
    }
    return res;
  }

  function makeIntegrationCard({ title, pillText, pillKind = "muted", desc = "", steps = [], actions = [], note = "" }) {
    const card = el("div", { className: "ai-int-card" }, [
      el("div", { className: "ai-int-card-head" }, [
        el("span", { className: "ai-int-card-title", textContent: title }),
        el("span", { className: `ai-int-pill is-${pillKind}`, textContent: pillText }),
      ]),
    ]);
    if (desc) card.appendChild(el("p", { className: "ai-int-desc", textContent: desc }));
    if (steps.length) {
      const ol = el("ol", { className: "ai-int-steps" });
      for (const s of steps) ol.appendChild(el("li", { textContent: s }));
      card.appendChild(ol);
    }
    if (actions.length) {
      const row = el("div", { className: "ai-int-actions" });
      for (const act of actions) {
        const btn = el("button", {
          type: "button",
          className: act.primary ? "btn btn-primary tiny" : "btn ghost tiny",
          disabled: Boolean(act.disabled),
          textContent: act.label,
        });
        btn.addEventListener("click", () => void act.onClick(btn));
        row.appendChild(btn);
      }
      card.appendChild(row);
    }
    if (note) card.appendChild(el("div", { className: "ai-int-note", textContent: note }));
    return card;
  }

  function renderIntegrationsHub(info) {
    const host = byId("aiIntegrationsHost");
    if (!host || !info) return;
    host.textContent = "";

    const codex = info.codex || {};
    const claude = info.claude || {};
    const agy = info.antigravity || {};
    const outlook = info.desktopOutlook || {};
    const pdfEd = info.pdfEditor || {};
    const skills = info.skills || {};
    const gemini = info.gemini || {};
    const queue = info.intakeQueue || {};

    // ---- Section 1: Email & Calendar Connectors ----
    host.appendChild(el("div", { className: "ai-int-section-title", textContent: "Email & Calendar Connectors" }));

    // 1a. Codex Outlook & Microsoft 365 Connector
    const codexReady = Boolean(codex.installed && codex.signedIn && codex.appsEnabled);
    const codexActions = [];
    if (!codex.installed) {
      codexActions.push({
        label: "Install Codex CLI",
        primary: true,
        onClick: () => runIntegrationAction("install_agent", { agentKind: "codex" }),
      });
    } else if (!codex.signedIn) {
      codexActions.push({
        label: "Sign in to Codex",
        primary: true,
        onClick: () => runIntegrationAction("sign_in", { agentKind: "codex" }),
      });
    }
    if (codex.installed && !codex.appsEnabled) {
      codexActions.push({
        label: "Enable Codex Apps",
        primary: true,
        onClick: () => runIntegrationAction("enable_codex_apps", {}, { refreshAfter: true }),
      });
    }
    codexActions.push({
      label: "Open Codex Connectors",
      primary: codexReady,
      onClick: () => runIntegrationAction("open_codex_connectors"),
    });
    if (codexReady) {
      codexActions.push({
        label: "Verify Outlook in Codex",
        onClick: async () => {
          switchAgent("codex");
          await toggleIntegrationsView(false);
          await sendMessage(
            "Check if my Outlook Email connector is connected and active in Codex. If it is, list the subjects and dates of my 3 most recent inbox emails (without modifying anything). If it is not connected yet, tell me the exact step to enable it in ChatGPT / Codex Connectors."
          );
        },
      });
    }

    host.appendChild(
      makeIntegrationCard({
        title: "Codex Outlook & M365 Connector",
        pillText: !codex.installed
          ? "Codex not installed"
          : !codex.signedIn
            ? "Sign-in needed"
            : codex.appsEnabled
              ? "Apps enabled · Connect in web"
              : "Apps disabled",
        pillKind: codexReady ? "ok" : "warn",
        desc: "Lets Codex CLI & scheduled Codex Automations read your Outlook Email and Calendar directly from Microsoft 365 (even when Outlook Desktop is closed).",
        steps: [
          codex.signedIn ? "✓ Signed in to Codex with ChatGPT." : "Sign in to Codex CLI (`codex login`).",
          codex.appsEnabled ? "✓ Codex `apps` connector feature is enabled." : "Click 'Enable Codex Apps' to turn on connectors in ~/.codex/config.toml.",
          "Click 'Open Codex Connectors' → connect Outlook Email & Outlook Calendar → then click 'Verify Outlook in Codex'.",
        ],
        actions: codexActions,
      })
    );

    // 1b. Claude Code Microsoft 365 Connector
    const m365 = claude.microsoft365Status || "unknown";
    const claudeActions = [];
    if (!claude.installed) {
      claudeActions.push({
        label: "Install Claude Code",
        primary: true,
        onClick: () => runIntegrationAction("install_agent", { agentKind: "claude" }),
      });
    } else if (!claude.signedIn) {
      claudeActions.push({
        label: "Sign in to Claude",
        primary: true,
        onClick: () => runIntegrationAction("sign_in", { agentKind: "claude" }),
      });
    } else {
      if (m365 !== "connected") {
        claudeActions.push({
          label: "Authenticate /mcp in Terminal",
          primary: true,
          onClick: () => runIntegrationAction("claude_mcp_auth"),
        });
      }
      claudeActions.push({
        label: "Open Claude Connectors",
        onClick: () => runIntegrationAction("open_claude_connectors"),
      });
    }
    host.appendChild(
      makeIntegrationCard({
        title: "Claude Code Microsoft 365 Connector",
        pillText: !claude.installed
          ? "Claude not installed"
          : !claude.signedIn
            ? "Sign-in needed"
            : m365 === "connected"
              ? "Connected"
              : m365 === "needs_auth"
                ? "Needs authentication"
                : "Not connected",
        pillKind: m365 === "connected" ? "ok" : "warn",
        desc: "Connects Claude Code to Outlook Email, Calendar, SharePoint, and OneDrive via Microsoft 365 MCP.",
        steps:
          claude.installed && claude.signedIn && m365 !== "connected"
            ? [
                "Click 'Authenticate /mcp in Terminal' (or 'Open Claude Connectors' in browser).",
                "In Claude Code, run `/mcp`, choose Microsoft 365, and complete Microsoft sign-in.",
              ]
            : [],
        actions: claudeActions,
        note: claude.email ? `Signed in as ${claude.email}${claude.plan ? ` (${claude.plan})` : ""}` : "",
      })
    );

    // 1c. Built-in Desktop Outlook Bridge
    host.appendChild(
      makeIntegrationCard({
        title: "Desktop Outlook Bridge (Built-in · All 3 Agents)",
        pillText: outlook.available ? "Ready" : "Not detected",
        pillKind: outlook.available ? "ok" : "warn",
        desc: "Automatically snapshots your Classic Desktop Outlook Inbox & Sent Items for Claude Code, Codex, and Antigravity—and opens one-click Outlook draft windows with zero extra OAuth.",
        actions: [
          {
            label: "Test Outlook Connection",
            primary: !outlook.available,
            onClick: async (btn) => {
              btn.disabled = true;
              btn.textContent = "Testing…";
              await runIntegrationAction("test_desktop_outlook");
              btn.disabled = false;
              btn.textContent = "Test Outlook Connection";
            },
          },
        ],
      })
    );

    // ---- Section 2: Local AI Engines ----
    host.appendChild(el("div", { className: "ai-int-section-title", textContent: "Local AI Engines" }));

    host.appendChild(
      makeIntegrationCard({
        title: "Antigravity CLI",
        pillText: agy.installed ? (agy.isCliHeadless ? "CLI ready" : "Desktop only") : "Not installed",
        pillKind: agy.installed ? "ok" : "muted",
        desc: "Google Antigravity agent with streaming tool activity and built-in workspace skills.",
        actions: agy.installed
          ? [{ label: "Sign in / Launch agy", onClick: () => runIntegrationAction("sign_in", { agentKind: "antigravity" }) }]
          : [{ label: "Get Antigravity", onClick: () => runIntegrationAction("open_antigravity_docs") }],
      })
    );

    // ---- Section 3: Workflow Automations ----
    host.appendChild(el("div", { className: "ai-int-section-title", textContent: "Workflow Automations" }));

    // 3a. AciesPDFEditor
    host.appendChild(
      makeIntegrationCard({
        title: "AciesPDFEditor (Submittal Review & Markups)",
        pillText: pdfEd.installed ? "Connected" : "Not found",
        pillKind: pdfEd.installed ? "ok" : "warn",
        desc: "Lets the assistant locate project submittal PDFs and launch them directly in AciesPDFEditor for Bluebeam-compatible markup review.",
        actions: pdfEd.installed
          ? [{ label: "Launch AciesPDFEditor", onClick: () => runIntegrationAction("launch_pdf_editor") }]
          : [],
        note: pdfEd.executablePath || "",
      })
    );

    // 3b. ACIES Engineering Skills Sync
    const totalSkills = Array.isArray(skills.allSkills) ? skills.allSkills.length : 0;
    const missingSlots = Number(skills.missingSlots || 0);
    host.appendChild(
      makeIntegrationCard({
        title: "ACIES Engineering Skills (Submittals, Surveys, Punchwalks)",
        pillText: totalSkills === 0 ? "None found" : missingSlots === 0 ? `Synced (${totalSkills})` : `${missingSlots} out of sync`,
        pillKind: totalSkills > 0 && missingSlots === 0 ? "ok" : "warn",
        desc:
          totalSkills > 0
            ? `Found ${totalSkills} ACIES skill(s): ${skills.allSkills.join(", ")}. Keep them synced across Claude Code, Codex CLI, and Antigravity.`
            : "No acies-* skills found in ~/.claude/skills, ~/.codex/skills, or ~/.gemini/config/skills yet.",
        actions:
          totalSkills > 0
            ? [
                {
                  label: missingSlots > 0 ? "Sync Skills to All 3 Agents" : "Re-sync Skills",
                  primary: missingSlots > 0,
                  onClick: () => runIntegrationAction("sync_acies_skills", {}, { refreshAfter: true }),
                },
              ]
            : [],
      })
    );

    // 3c. Scheduled Codex Daily Email -> AI Intake Queue
    host.appendChild(
      makeIntegrationCard({
        title: "Scheduled Email → AI Intake Queue",
        pillText: "Active",
        pillKind: "ok",
        desc: "Drop JSON proposals from scheduled Codex Automations into intake_queue/ so new deliverables appear automatically in your AI Intake review badge every morning.",
        actions: [
          {
            label: "Copy Codex Automation Prompt",
            primary: true,
            onClick: async (btn) => {
              const ok = await copyToClipboard(queue.codexAutomationPrompt || "");
              if (ok) {
                btn.textContent = "✓ Prompt Copied";
                notify("Copied daily Codex Automation prompt! Paste it into a Codex Automation.");
                window.setTimeout(() => { btn.textContent = "Copy Codex Automation Prompt"; }, 1800);
              }
            },
          },
          {
            label: "Open Queue Folder",
            onClick: () => runIntegrationAction("open_intake_queue"),
          },
        ],
        note: queue.queueDir || "",
      })
    );

    // 3d. Gemini API Key
    host.appendChild(
      makeIntegrationCard({
        title: "Google Gemini API Key (Outlook AI scans & project setup)",
        pillText: gemini.configured ? "Configured" : "Not set",
        pillKind: gemini.configured ? "ok" : "muted",
        desc: "Optional for Outlook AI scans and project setup. Chat uses your assistant sign-in.",
        actions: [
          {
            label: gemini.configured ? "Manage in Settings" : "Add Key in Settings",
            onClick: () => {
              byId("settingsBtn")?.click();
            },
          },
        ],
      })
    );
  }

  async function loadHistoryList() {
    const bridge = api();
    if (!bridge?.ai_agent_list_history) return;
    const res = await bridge.ai_agent_list_history();
    if (res?.status === "ok" && Array.isArray(res.sessions)) {
      state.historySessions = res.sessions;
      renderHistoryList();
    }
  }

  function renderHistoryList() {
    const host = byId("aiHistoryList");
    if (!host) return;
    host.textContent = "";

    const q = state.historyQuery.trim().toLowerCase();
    const filtered = state.historySessions.filter((s) => {
      if (!q) return true;
      return `${s.title || ""} ${s.preview || ""} ${s.projectId || ""} ${s.projectName || ""} ${s.agentDisplayName || ""}`
        .toLowerCase()
        .includes(q);
    });

    if (!filtered.length) {
      host.appendChild(
        el("div", {
          className: "ai-empty-sub",
          textContent: q ? "No matching past chats." : "No saved chats yet. Your conversations are saved automatically.",
        })
      );
      return;
    }

    for (const item of filtered) {
      const delBtn = el("button", {
        type: "button",
        className: "ai-history-del-btn",
        title: "Delete chat",
        "aria-label": "Delete chat",
        textContent: "✕",
      });
      delBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        if (typeof window.confirmAction === "function") {
          const ok = await window.confirmAction("This permanently removes the saved conversation from history.", {
            title: `Delete "${item.title || "Untitled chat"}"?`,
            confirmLabel: "Delete chat",
            danger: true,
          });
          if (!ok) return;
        }
        const bridge = api();
        if (bridge?.ai_agent_delete_history) {
          await bridge.ai_agent_delete_history(item.id);
          state.historySessions = state.historySessions.filter((s) => s.id !== item.id);
          renderHistoryList();
        }
      });

      const scopeLabel = item.projectId ? `📁 ${item.projectId}` : "🌐 All projects";
      const row = el("div", { className: "ai-history-item" }, [
        el("div", { className: "ai-history-item-main" }, [
          el("div", { className: "ai-history-item-title", textContent: item.title || "Untitled chat" }),
          el("div", { className: "ai-history-item-preview", textContent: item.preview || "" }),
          el("div", {
            className: "ai-history-item-meta",
            textContent: `${item.agentDisplayName || "AI"} · ${scopeLabel} · ${item.messageCount || 0} msgs · ${formatRelativeTime(item.updatedAt)}`,
          }),
        ]),
        delBtn,
      ]);
      row.addEventListener("click", () => void openHistorySession(item.id));
      host.appendChild(row);
    }
  }

  async function openHistorySession(sessionId) {
    // If this session is already open / running in memory, jump straight to the live tab!
    if (state.chats.has(sessionId)) {
      switchToChat(sessionId);
      return;
    }
    const bridge = api();
    if (!bridge?.ai_agent_load_history) return;
    const res = await bridge.ai_agent_load_history(sessionId);
    if (res?.status !== "ok" || !res.session) {
      notify("Could not load that chat session.");
      return;
    }
    const sess = res.session;
    const loaded = createChatThread({
      id: sess.id || sessionId,
      title: sess.title || "Chat",
      agentKind: sess.agentKind || state.chosenAgentKind,
      agentDisplayName: sess.agentDisplayName || "",
      focusProjectId: sess.projectId || "",
      focusDeliverableId: sess.focusDeliverableId,
      focusDeliverableName: sess.focusDeliverableName,
      contextSources: sess.contextSources,
      manualContextOverride: sess.manualContextOverride,
      messages: Array.isArray(sess.messages) ? sess.messages : [],
    });
    switchToChat(loaded.id);
  }

  // =========================================================================
  //  More Menu
  // =========================================================================

  function renderMoreMenu() {
    const menu = byId("aiMoreMenu");
    if (!menu) return;
    menu.textContent = "";

    const items = [
      {
        label: "New chat",
        action: () => void startNewChat(),
      },
      {
        label: "Refresh project context snapshot",
        action: async () => {
          const bridge = api();
          if (!bridge?.ai_agent_refresh_context) return;
          const res = await bridge.ai_agent_refresh_context(
            state.focusProjectId,
            Boolean(state.focusProjectId && state.contextSources.folder),
            state.focusDeliverableId || ""
          );
          if (res?.status === "ok") {
            state.lastContextInfo = res.context;
            const label = res.context?.focusedProject
              ? `Refreshed context for ${res.context.focusedProject.id}.`
              : `Refreshed context (${res.context?.projectCount || 0} projects synced).`;
            notify(label);
          }
        },
      },
      {
        label: "Open agent workspace folder",
        action: () => void api()?.ai_agent_open_workspace?.(),
      },
      {
        label: "Setup Codex Outlook & AI integrations…",
        action: () => void toggleIntegrationsView(true),
      },
      {
        label: "Open AI Intake Proposals",
        action: () => openIntakeProposals(),
      },
    ];

    items.splice(1, 0, {
      label: "Previous chats",
      action: () => void toggleHistoryView(true),
    });

    for (const it of items) {
      const btn = el("button", { type: "button", className: "ai-popover-item" }, [
        el("span", { textContent: it.label }),
      ]);
      btn.addEventListener("click", () => {
        closeAllPopovers();
        it.action();
      });
      menu.appendChild(btn);
    }
  }

  function makeCheckItem(label, checked, meta, onClick, { disabled = false } = {}) {
    const btn = el(
      "button",
      { type: "button", className: `ai-popover-item${checked ? " is-selected" : ""}`, role: "menuitemradio", disabled },
      [
        el("span", { className: "ai-popover-item-main" }, [
          el("span", { className: "ai-popover-item-check", textContent: checked ? "✓" : "" }),
          el("span", { textContent: label }),
        ]),
        meta ? el("span", { className: "ai-popover-item-meta", textContent: meta }) : null,
      ]
    );
    btn.setAttribute("aria-checked", checked ? "true" : "false");
    btn.addEventListener("click", () => {
      closeAllPopovers();
      onClick();
    });
    return btn;
  }

  // The header's Layout dropdown: dock or float, width, pop out (or, in the
  // pop-out window, keep on top and dock back).
  function renderLayoutMenu() {
    const menu = byId("aiLayoutMenu");
    if (!menu) return;
    menu.textContent = "";

    if (IS_POPOUT) {
      menu.appendChild(el("div", { className: "ai-popover-section-label", textContent: "Window" }));
      menu.appendChild(
        makeCheckItem("Keep window on top", state.popoutOnTop, "", () => void togglePopoutOnTop())
      );
      menu.appendChild(el("div", { className: "ai-popover-divider" }));
      menu.appendChild(
        makeCheckItem("Dock back into main window", false, "", () => void dockBackToMain({ open: true }))
      );
      return;
    }

    menu.appendChild(el("div", { className: "ai-popover-section-label", textContent: "Position" }));
    const docked = isEffectivelyDocked();
    menu.appendChild(
      makeCheckItem(
        "Dock beside the page",
        layout.mode === "dock",
        layout.mode === "dock" && !docked ? "window too narrow" : "page resizes",
        () => setLayoutMode("dock")
      )
    );
    menu.appendChild(
      makeCheckItem("Float over the page", layout.mode === "float", "", () => setLayoutMode("float"))
    );

    menu.appendChild(el("div", { className: "ai-popover-section-label", textContent: "Width" }));
    const row = el("div", { className: "ai-popover-width-row", role: "group", "aria-label": "Assistant width" });
    const current = currentPanelWidth();
    const presets = [...WIDTH_PRESETS, { id: "expanded", label: "Max", width: null }];
    for (const preset of presets) {
      const selected =
        preset.id === "expanded" ? layout.expanded : !layout.expanded && Math.abs(current - preset.width) <= 12;
      const btn = el("button", {
        type: "button",
        className: `ai-popover-width-btn${selected ? " is-selected" : ""}`,
        textContent: preset.label,
        title: preset.width ? `${preset.width}px` : "As wide as the window allows",
      });
      btn.setAttribute("aria-pressed", selected ? "true" : "false");
      btn.addEventListener("click", () => {
        closeAllPopovers();
        if (preset.id === "expanded") setExpanded(!layout.expanded); // Max again restores
        else setPanelWidth(preset.width);
      });
      row.appendChild(btn);
    }
    menu.appendChild(row);

    const popBtn = el("button", { type: "button", className: "ai-popover-item" }, [
      el("span", { textContent: "Pop out into its own window" }),
      el("span", { className: "ai-popover-item-meta", textContent: "↗" }),
    ]);
    popBtn.addEventListener("click", () => {
      closeAllPopovers();
      void popOutAssistant();
    });
    menu.appendChild(el("div", { className: "ai-popover-divider" }));
    menu.appendChild(popBtn);
  }

  // =========================================================================
  //  Drawer Open / Close / Resize & Global Shortcuts
  // =========================================================================

  // ---- Layout: dock / float, width, expand -------------------------------

  function clampNumber(value, low, high) {
    return Math.min(high, Math.max(low, value));
  }

  function loadLayout() {
    try {
      const raw = JSON.parse(window.localStorage?.getItem(STORAGE_LAYOUT_KEY) || "null");
      if (raw && typeof raw === "object") {
        if (raw.mode === "dock" || raw.mode === "float") layout.mode = raw.mode;
        if (Number.isFinite(raw.width) && raw.width >= MIN_PANEL_WIDTH) layout.width = Math.round(raw.width);
        layout.expanded = Boolean(raw.expanded);
        return;
      }
      // Older builds only remembered a width.
      const legacy = Number(window.localStorage?.getItem(STORAGE_WIDTH_KEY));
      if (Number.isFinite(legacy) && legacy >= MIN_PANEL_WIDTH) layout.width = Math.round(legacy);
    } catch {}
  }

  function saveLayout() {
    try {
      window.localStorage?.setItem(STORAGE_LAYOUT_KEY, JSON.stringify(layout));
    } catch {}
  }

  function viewportWidth() {
    return window.innerWidth || document.documentElement.clientWidth || 1280;
  }

  function activeScratchpadWidth() {
    return document.body.classList.contains("scratchpad-open")
      ? byId("scratchpadPanel")?.offsetWidth || 0
      : 0;
  }

  function dockFits() {
    return viewportWidth() >= MIN_PANEL_WIDTH + MIN_PAGE_WIDTH + activeScratchpadWidth();
  }

  function isEffectivelyDocked() {
    return layout.mode === "dock" && dockFits();
  }

  function maxPanelWidth(docked = isEffectivelyDocked()) {
    const vw = viewportWidth();
    const reserve = docked ? MIN_PAGE_WIDTH + activeScratchpadWidth() : 48;
    return Math.max(MIN_PANEL_WIDTH, vw - reserve);
  }

  // Expanded: docked, the page keeps a usable column; floating, the panel
  // covers most of the window.
  function expandedPanelWidth(docked) {
    if (docked) return maxPanelWidth(true);
    return Math.min(maxPanelWidth(false), Math.max(760, Math.round(viewportWidth() * 0.72)));
  }

  function currentPanelWidth() {
    const docked = isEffectivelyDocked();
    const wanted = layout.expanded ? expandedPanelWidth(docked) : layout.width;
    return Math.round(clampNumber(wanted, MIN_PANEL_WIDTH, maxPanelWidth(docked)));
  }

  function applyLayout() {
    if (IS_POPOUT) return;
    const drawer = byId("aiAssistantDrawer");
    const docked = isEffectivelyDocked();
    const width = currentPanelWidth();
    document.documentElement.style.setProperty("--ai-drawer-width", `${width}px`);
    document.body.classList.toggle("ai-assistant-docked", Boolean(state.open && docked));
    // Page CSS breakpoints are viewport media queries, which cannot see the
    // docked panel. Publish the width the page really has left so
    // ai_assistant.css can apply the same narrow-window rules.
    const tokens = [];
    if (state.open && docked) {
      const scratchpad = document.body.classList.contains("scratchpad-open")
        ? byId("scratchpadPanel")?.offsetWidth || 0
        : 0;
      const pageWidth = viewportWidth() - width - scratchpad;
      for (const bp of [1180, 960, 700]) if (pageWidth <= bp) tokens.push(`lt${bp}`);
    }
    if (tokens.length) document.body.dataset.aiPageWidth = tokens.join(" ");
    else delete document.body.dataset.aiPageWidth;
    if (drawer) {
      drawer.dataset.layout = docked ? "dock" : "float";
      drawer.dataset.expanded = layout.expanded ? "true" : "false";
      drawer.dataset.dockBlocked = layout.mode === "dock" && !docked ? "true" : "false";
    }

    const layoutBtn = byId("aiLayoutBtn");
    if (layoutBtn) {
      const where = docked ? "docked" : layout.mode === "dock" ? "floating (too narrow to dock)" : "floating";
      const label = `Layout: ${where}, ${layout.expanded ? "expanded" : `${width}px`}`;
      layoutBtn.title = label;
      layoutBtn.setAttribute("aria-label", label);
    }
    if (state.layoutMenuOpen) renderLayoutMenu();
    const resizer = byId("aiDrawerResizer");
    if (resizer) {
      resizer.setAttribute("aria-valuemin", String(MIN_PANEL_WIDTH));
      resizer.setAttribute("aria-valuemax", String(Math.round(maxPanelWidth(docked))));
      resizer.setAttribute("aria-valuenow", String(width));
    }
  }

  function setLayoutMode(mode) {
    if (mode !== "dock" && mode !== "float") return;
    layout.mode = mode;
    saveLayout();
    applyLayout();
    if (mode === "dock" && !dockFits()) {
      notify("The window is too narrow to dock the assistant — it floats until there is room.");
    }
  }

  function setExpanded(expanded) {
    layout.expanded = Boolean(expanded);
    saveLayout();
    applyLayout();
  }

  function toggleExpanded() {
    setExpanded(!layout.expanded);
  }

  function setPanelWidth(width) {
    layout.width = Math.round(clampNumber(width, MIN_PANEL_WIDTH, maxPanelWidth()));
    layout.expanded = false;
    saveLayout();
    applyLayout();
  }

  function setupResizer() {
    const resizer = byId("aiDrawerResizer");
    if (!resizer) return;

    let dragging = false;
    let pendingX = null;
    let frame = 0;

    const applyPending = () => {
      frame = 0;
      if (pendingX === null) return;
      const width = Math.round(clampNumber(viewportWidth() - pendingX, MIN_PANEL_WIDTH, maxPanelWidth()));
      pendingX = null;
      layout.width = width;
      applyLayout();
      resizer.dataset.widthLabel = `${width}px`;
    };

    const finish = () => {
      if (!dragging) return;
      dragging = false;
      if (frame) {
        window.cancelAnimationFrame(frame);
        applyPending();
      }
      resizer.classList.remove("is-dragging");
      document.body.classList.remove("ai-assistant-resizing");
      saveLayout();
    };

    resizer.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      dragging = true;
      try {
        resizer.setPointerCapture(e.pointerId);
      } catch {}
      // Dragging from expanded continues from the width on screen.
      if (layout.expanded) {
        layout.width = currentPanelWidth();
        layout.expanded = false;
        applyLayout();
      }
      resizer.dataset.widthLabel = `${currentPanelWidth()}px`;
      resizer.classList.add("is-dragging");
      document.body.classList.add("ai-assistant-resizing");
    });
    resizer.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      pendingX = e.clientX;
      // Docked, every width change reflows the page: once per frame is plenty.
      if (!frame) frame = window.requestAnimationFrame(applyPending);
    });
    resizer.addEventListener("pointerup", finish);
    resizer.addEventListener("pointercancel", finish);
    resizer.addEventListener("lostpointercapture", finish);
    resizer.addEventListener("dblclick", (e) => {
      e.preventDefault();
      toggleExpanded();
    });
    resizer.addEventListener("keydown", (e) => {
      const step = e.shiftKey ? 80 : 24;
      const current = currentPanelWidth();
      if (e.key === "ArrowLeft") setPanelWidth(current + step);
      else if (e.key === "ArrowRight") setPanelWidth(current - step);
      else if (e.key === "Home") setPanelWidth(MIN_PANEL_WIDTH);
      else if (e.key === "End") setPanelWidth(maxPanelWidth());
      else if (e.key === "Enter") toggleExpanded();
      else return;
      e.preventDefault();
    });

    let resizeFrame = 0;
    window.addEventListener("resize", () => {
      if (resizeFrame) return;
      resizeFrame = window.requestAnimationFrame(() => {
        resizeFrame = 0;
        applyLayout();
      });
    });
  }

  // ---- Pop-out window ------------------------------------------------------
  // The chats move between windows as a plain snapshot. Agent runs live in the
  // desktop service, so a run still in progress just keeps being polled by
  // whichever window holds the snapshot. In the desktop app the Python side
  // carries snapshots and messages between the two windows; in a plain browser
  // (tests, previews) window.open + localStorage do the same job.

  function serializeAssistantState() {
    syncActiveChatScopeFromView();
    const chats = Array.from(state.chats.values()).map((c) => ({
      id: c.id,
      title: c.title,
      agentKind: c.agentKind,
      agentDisplayName: c.agentDisplayName,
      focusProjectId: c.focusProjectId,
      focusDeliverableId: c.focusDeliverableId,
      focusDeliverableName: c.focusDeliverableName,
      contextSources: { ...(c.contextSources || {}) },
      allowOutputWrites: Boolean(c.allowOutputWrites),
      manualScopeOverride: c.manualScopeOverride,
      manualContextOverride: Boolean(c.manualContextOverride),
      messages: c.messages,
      busy: Boolean(c.busy && c.activeRunId),
      activeRunId: c.busy ? c.activeRunId || null : null,
      streamText: c.streamText || "",
      activity: Array.isArray(c.activity) ? c.activity : [],
      elapsedSeconds: c.elapsedSeconds || 0,
      thinkingIndex: c.thinkingIndex || 0,
      lastQuickCommand: c.lastQuickCommand || "",
      unread: Boolean(c.unread),
      hasError: Boolean(c.hasError),
    }));
    return {
      version: 1,
      chats,
      activeChatId: state.activeChatId,
      chosenAgentKind: state.chosenAgentKind,
      needsSignIn: Boolean(state.needsSignIn),
      draft: byId("aiChatInput")?.value || "",
      pendingImages: state.pendingImages.slice(),
      pendingFiles: state.pendingFiles.filter((f) => f.path && !f.uploading),
    };
  }

  function restoreAssistantState(snapshot) {
    if (!snapshot || typeof snapshot !== "object" || !Array.isArray(snapshot.chats)) return false;
    stopAllTimers();
    state.chats.clear();
    for (const saved of snapshot.chats) {
      if (!saved || typeof saved !== "object") continue;
      const chat = createChatThread(saved);
      chat.busy = Boolean(saved.busy && saved.activeRunId);
      chat.activeRunId = chat.busy ? String(saved.activeRunId) : null;
      chat.streamText = String(saved.streamText || "");
      chat.activity = Array.isArray(saved.activity) ? saved.activity : [];
      chat.elapsedSeconds = Number(saved.elapsedSeconds) || 0;
      chat.thinkingIndex = Number(saved.thinkingIndex) || 0;
      chat.unread = Boolean(saved.unread);
      chat.hasError = Boolean(saved.hasError);
    }
    if (snapshot.chosenAgentKind) state.chosenAgentKind = String(snapshot.chosenAgentKind);
    state.needsSignIn = Boolean(snapshot.needsSignIn);
    state.pendingImages = Array.isArray(snapshot.pendingImages) ? snapshot.pendingImages : [];
    state.pendingFiles = Array.isArray(snapshot.pendingFiles) ? snapshot.pendingFiles : [];
    state.historyViewOpen = false;
    state.integrationsViewOpen = false;
    const wanted = state.chats.has(snapshot.activeChatId) ? snapshot.activeChatId : "";
    state.activeChatId = wanted || (state.chats.size ? Array.from(state.chats.keys()).pop() : "");
    const input = byId("aiChatInput");
    if (input) input.value = String(snapshot.draft || "");
    switchToChat(getActiveChat().id);
    renderPendingImages();
    autoResizeInput();
    updateSendButton();
    if (getRunningChats().length) ensureGlobalTimers();
    return true;
  }

  function stopAllTimers() {
    if (state.pollTimer) window.clearInterval(state.pollTimer);
    if (state.thinkingTimer) window.clearInterval(state.thinkingTimer);
    state.pollTimer = null;
    state.thinkingTimer = null;
  }

  function loadPopoutGeometry() {
    try {
      const raw = JSON.parse(window.localStorage?.getItem(STORAGE_POPOUT_GEOMETRY_KEY) || "null");
      if (raw && typeof raw === "object") return raw;
    } catch {}
    return { width: 560, height: Math.min(900, Math.max(600, (window.screen?.availHeight || 900) - 80)) };
  }

  function savePopoutGeometry() {
    if (!IS_POPOUT) return;
    try {
      window.localStorage?.setItem(
        STORAGE_POPOUT_GEOMETRY_KEY,
        JSON.stringify({
          width: window.outerWidth,
          height: window.outerHeight,
          x: window.screenX,
          y: window.screenY,
        })
      );
    } catch {}
  }

  // Main window -> pop-out.
  async function popOutAssistant() {
    if (IS_POPOUT) return;
    if (state.poppedOut) {
      void sendToPopout("focus");
      return;
    }
    const startingRun = Array.from(state.chats.values()).some((c) => c.busy && !c.activeRunId);
    if (startingRun) {
      notify("Wait a moment for the agent to start, then pop out.");
      return;
    }
    closeAllPopovers();
    const snapshot = serializeAssistantState();
    const geometry = loadPopoutGeometry();
    const bridge = api();

    if (bridge?.ai_assistant_popout_open) {
      let res;
      try {
        res = await bridge.ai_assistant_popout_open(snapshot, geometry);
      } catch (err) {
        res = { status: "error", message: err?.message || String(err) };
      }
      if (res?.status !== "ok") {
        notify(res?.message || "Could not open the assistant window.");
        return;
      }
    } else {
      try {
        window.localStorage?.setItem(POPOUT_HANDOFF_KEY, JSON.stringify(snapshot));
      } catch {
        notify("Could not hand the chats to a new window.");
        return;
      }
      const features = [
        "popup=yes",
        `width=${Math.round(geometry.width || 560)}`,
        `height=${Math.round(geometry.height || 820)}`,
        Number.isFinite(geometry.x) ? `left=${Math.round(geometry.x)}` : "",
        Number.isFinite(geometry.y) ? `top=${Math.round(geometry.y)}` : "",
      ]
        .filter(Boolean)
        .join(",");
      const win = window.open(POPOUT_PAGE, "aciesAiAssistantPopout", features);
      if (!win) {
        try {
          window.localStorage?.removeItem(POPOUT_HANDOFF_KEY);
        } catch {}
        notify("The pop-out window was blocked.");
        return;
      }
      popoutWindowRef = win;
    }
    enterPoppedOutState();
  }

  function enterPoppedOutState() {
    stopAllTimers();
    state.poppedOut = true;
    state.remoteStatus = { running: getRunningChats().length, unread: 0 };
    closeDrawer();
    // The pop-out owns the chats now; keep a blank one here so nothing polls twice.
    state.chats.clear();
    state.activeChatId = "";
    state.pendingImages = [];
    state.pendingFiles = [];
    activeAssistantNodes = null;
    activeAssistantChatId = "";
    const input = byId("aiChatInput");
    if (input) input.value = "";
    syncViewStateFromChat(getActiveChat());
    const btn = byId("aiAssistantBtn");
    if (btn) {
      btn.classList.add("is-popped-out");
      btn.title = "The assistant is in its own window — click to bring it forward";
    }
    updateAgentHeader();
    notify("Assistant moved to its own window. Use Dock back there to return it.");
  }

  // Main window: the pop-out closed; take the chats back.
  async function receiveDockBack({ open = true, snapshotJson = "" } = {}) {
    if (IS_POPOUT) return;
    let snapshot = null;
    if (snapshotJson) {
      try {
        snapshot = JSON.parse(snapshotJson);
      } catch {}
    } else {
      const bridge = api();
      if (bridge?.ai_assistant_take_returned_state) {
        try {
          const res = await bridge.ai_assistant_take_returned_state();
          snapshot = res?.snapshot || null;
        } catch {}
      }
    }
    state.poppedOut = false;
    state.remoteStatus = null;
    popoutWindowRef = null;
    const btn = byId("aiAssistantBtn");
    if (btn) {
      btn.classList.remove("is-popped-out");
      btn.title = "AI Assistant (Ctrl+Shift+A)";
    }
    if (snapshot) restoreAssistantState(snapshot);
    if (open) openDrawer();
    else updateAgentHeader();
  }

  async function sendToPopout(action, payload = null) {
    const bridge = api();
    if (bridge?.ai_assistant_popout_command) {
      try {
        const res = await bridge.ai_assistant_popout_command(action, payload);
        if (res?.status === "closed") void receiveDockBack({ open: false });
        return res;
      } catch (err) {
        return { status: "error", message: err?.message || String(err) };
      }
    }
    const win = popoutWindowRef;
    if (!win || win.closed) {
      void receiveDockBack({ open: false });
      return { status: "closed" };
    }
    try {
      if (action !== "notify") win.focus();
      if (action !== "focus") win.aciesAiAssistant?.handleRemoteCommand?.(action, payload);
    } catch {}
    return { status: "ok" };
  }

  // Pop-out -> main window.
  async function sendToMainWindow(action, payload = null) {
    const bridge = api();
    if (bridge?.ai_assistant_popout_to_main) {
      try {
        return await bridge.ai_assistant_popout_to_main(action, payload);
      } catch (err) {
        return { status: "error", message: err?.message || String(err) };
      }
    }
    try {
      const main = window.opener;
      if (!main || main.closed || !main.aciesAiAssistant) {
        return { status: "error", message: "The main window is not available." };
      }
      main.aciesAiAssistant.handleFromPopout(action, payload);
      if (action === "openIntakeProposals" || action === "openTimesheets" || action === "openPanelScheduleStudio") main.focus();
      return { status: "ok" };
    } catch (err) {
      return { status: "error", message: err?.message || String(err) };
    }
  }

  // Main window: requests from the pop-out.
  async function handleFromPopout(action, payload) {
    if (IS_POPOUT) return;
    if (action === "status") {
      state.remoteStatus = {
        running: Number(payload?.running) || 0,
        unread: Number(payload?.unread) || 0,
      };
      updateAgentHeader();
    } else if (action === "openIntakeProposals") {
      window.aciesIntakeProposals?.open?.();
    } else if (action === "refreshIntakeProposals") {
      await window.aciesIntakeProposals?.refresh?.({ silent: true });
    } else if (action === "openTimesheets") {
      openTimesheetsTab();
    } else if (action === "applyTimesheet") {
      const { message } = await applyTimesheetEntries(payload || {});
      notify(message);
      void sendToPopout("notify", { message });
    } else if (action === "openPanelScheduleStudio") {
      openPanelScheduleStudioWithPayload(payload?.panels || [], payload?.launchContext || null);
    }
  }

  // Pop-out window: requests from the main window.
  function handleRemoteCommand(action, payload) {
    if (!IS_POPOUT) return;
    const data = payload && typeof payload === "object" ? payload : {};
    if (action === "open" || action === "prompt") {
      if (typeof data.focusProjectId === "string") {
        setFocusProject(data.focusProjectId, {
          deliverableId: data.deliverableId || "",
          deliverableName: data.deliverableName || "",
          manual: true,
        });
      }
      if (action === "prompt") prefillInput(String(data.promptText || ""));
      else byId("aiChatInput")?.focus();
    } else if (action === "syncFromSelection") {
      syncFromSelection(data);
    } else if (action === "openIntegrations") {
      void toggleIntegrationsView(true);
    } else if (action === "runQuickCommand") {
      void runQuickCommand(String(data.commandId || ""), { extraNote: data.extraNote || "" });
    } else if (action === "reviewOutlookForIntake") {
      void reviewOutlookForIntake();
    } else if (action === "notify") {
      if (data.message) notify(String(data.message));
    }
  }

  // Pop-out window -> back into the main window.
  async function dockBackToMain({ open = true } = {}) {
    if (!IS_POPOUT || state.dockingBack) return;
    state.dockingBack = true;
    stopAllTimers();
    const snapshot = serializeAssistantState();
    savePopoutGeometry();
    const bridge = api();
    if (bridge?.ai_assistant_popout_dock_back) {
      try {
        await bridge.ai_assistant_popout_dock_back(snapshot, open);
        return; // this window is closed by the desktop app
      } catch (err) {
        state.dockingBack = false;
        if (getRunningChats().length) ensureGlobalTimers();
        notify(`Could not dock back: ${err?.message || err}`);
        return;
      }
    }
    try {
      window.opener?.aciesAiAssistant?.receiveDockBack({ open, snapshotJson: JSON.stringify(snapshot) });
    } catch {}
    window.close();
  }

  async function togglePopoutOnTop() {
    const bridge = api();
    if (!bridge?.ai_assistant_popout_set_on_top) {
      notify("Keep on top is available in the desktop app.");
      return;
    }
    const next = !state.popoutOnTop;
    const res = await bridge.ai_assistant_popout_set_on_top(next);
    if (res?.status === "ok") {
      state.popoutOnTop = next;
      notify(next ? "Assistant window stays on top." : "Assistant window no longer stays on top.");
    }
  }

  function whenBridgeReady(timeoutMs = 5000) {
    if (window.pywebview?.api) return Promise.resolve(window.pywebview.api);
    // A plain browser window opened by the page (tests, previews): no bridge is coming.
    if (window.opener && !("pywebview" in window)) return Promise.resolve(null);
    return new Promise((resolve) => {
      const done = () => resolve(window.pywebview?.api || null);
      window.addEventListener("pywebviewready", done, { once: true });
      window.setTimeout(done, timeoutMs);
    });
  }

  async function loadPopoutProjects() {
    const bridge = api();
    if (!bridge?.get_tasks) return;
    try {
      const data = await bridge.get_tasks();
      if (Array.isArray(data)) {
        popoutProjects = data;
        refreshScopeHeader();
      }
    } catch {}
  }

  // The pop-out reuses the panel markup from index.html, so the two windows
  // can never drift apart.
  async function mountPopoutMarkup() {
    if (byId("aiAssistantDrawer")) return true;
    try {
      const res = await fetch("index.html", { cache: "no-store" });
      const html = await res.text();
      const doc = new DOMParser().parseFromString(html, "text/html");
      const drawer = doc.getElementById("aiAssistantDrawer");
      if (!drawer) return false;
      document.body.insertBefore(document.importNode(drawer, true), document.body.firstChild);
      return true;
    } catch (err) {
      console.error("[ai-assistant] could not load the panel markup", err);
      return false;
    }
  }

  let lastSyncedSnapshot = "";
  let lastReportedStatus = "";

  // Pop-out: keep the desktop app holding the newest chats (for the native X)
  // and keep the main window's header badge current.
  function syncPopoutState() {
    if (!IS_POPOUT || state.dockingBack) return;
    const snapshot = serializeAssistantState();
    const json = JSON.stringify(snapshot);
    if (json !== lastSyncedSnapshot) {
      lastSyncedSnapshot = json;
      const bridge = api();
      if (bridge?.ai_assistant_popout_sync_state) {
        void bridge.ai_assistant_popout_sync_state(snapshot);
      } else {
        try {
          window.localStorage?.setItem(POPOUT_HANDOFF_KEY, json);
        } catch {}
      }
    }
    const status = JSON.stringify({ running: getRunningChats().length, unread: getUnreadChats().length });
    if (status !== lastReportedStatus) {
      lastReportedStatus = status;
      void sendToMainWindow("status", JSON.parse(status));
    }
  }

  async function initPopout() {
    const drawer = byId("aiAssistantDrawer");
    byId("aiPopoutLoading")?.remove();
    if (!drawer) {
      document.body.appendChild(
        el("div", { className: "ai-popout-loading", textContent: "The assistant could not load. Close this window and try again." })
      );
      return;
    }
    drawer.classList.add("is-popout");
    drawer.hidden = false;
    state.open = true;

    const closeBtn = byId("aiCloseDrawerBtn");
    if (closeBtn) {
      closeBtn.title = "Close window (chats return to the main window)";
      closeBtn.setAttribute("aria-label", "Close assistant window");
    }
    const layoutBtn = byId("aiLayoutBtn");
    if (layoutBtn) {
      layoutBtn.title = "Window: keep on top, dock back";
      layoutBtn.setAttribute("aria-label", "Window options: keep on top, dock back");
    }

    const bridge = await whenBridgeReady();
    let snapshot = null;
    if (bridge?.ai_assistant_popout_take_state) {
      try {
        snapshot = (await bridge.ai_assistant_popout_take_state())?.snapshot || null;
      } catch {}
    } else {
      try {
        snapshot = JSON.parse(window.localStorage?.getItem(POPOUT_HANDOFF_KEY) || "null");
      } catch {}
    }
    await loadPopoutProjects();
    if (!restoreAssistantState(snapshot)) {
      switchToChat(getActiveChat().id);
    }
    renderEmptyState();
    if (!state.agents.length) void detectAgents({ silent: true });
    if (!state.emailAccess) void refreshEmailAccess();
    lastSyncedSnapshot = JSON.stringify(serializeAssistantState());
    window.setInterval(syncPopoutState, 1000);
    window.addEventListener("focus", () => void loadPopoutProjects());
    window.addEventListener("resize", () => {
      window.clearTimeout(initPopout.geometryTimer);
      initPopout.geometryTimer = window.setTimeout(savePopoutGeometry, 400);
    });
    // Browser fallback: closing the tab/window hands the chats back too.
    window.addEventListener("pagehide", () => {
      if (state.dockingBack || window.pywebview?.api) return;
      savePopoutGeometry();
      try {
        const json = JSON.stringify(serializeAssistantState());
        window.opener?.aciesAiAssistant?.receiveDockBack({ open: false, snapshotJson: json });
      } catch {}
    });
    // Follow theme changes made in the main window.
    window.addEventListener("storage", (e) => {
      if (e.key === "acies-theme" && e.newValue) {
        document.documentElement.setAttribute("data-theme", e.newValue);
      }
    });
    window.setTimeout(() => byId("aiChatInput")?.focus(), 60);
  }

  // ---- Open / close ----------------------------------------------------------

  function openDrawer({ focusProjectId, deliverableId, deliverableName } = {}) {
    if (IS_POPOUT) return;
    if (state.poppedOut) {
      void sendToPopout("open", { focusProjectId, deliverableId, deliverableName });
      return;
    }
    const drawer = byId("aiAssistantDrawer");
    const btn = byId("aiAssistantBtn");
    if (!drawer) return;
    state.open = true;
    drawer.hidden = false;
    // Lets the command dock (and other fixed bottom bars) stop at the drawer's edge.
    document.body.classList.add("ai-assistant-open");
    applyLayout();
    if (btn) {
      btn.classList.add("is-open");
      btn.setAttribute("aria-expanded", "true");
    }
    if (typeof focusProjectId === "string") {
      setFocusProject(focusProjectId, {
        deliverableId: deliverableId || "",
        deliverableName: deliverableName || "",
        manual: true,
      });
    } else if (!state.manualScopeOverride && typeof window.getAciesSelectedContext === "function") {
      const sel = window.getAciesSelectedContext();
      if (sel?.project?.id) {
        setFocusProject(String(sel.project.id), {
          deliverableId: String(sel.deliverable?.id || ""),
          deliverableName: String(sel.deliverable?.name || ""),
          manual: false,
        });
      }
    }
    const activeChat = getActiveChat();
    activeChat.unread = false;
    refreshScopeHeader();
    renderActiveChatsBar();
    updateAgentHeader();
    renderEmptyState();
    if (!state.agents.length) {
      void detectAgents({ silent: true });
    }
    // Which models can read Outlook decides the email actions and context source.
    if (!state.emailAccess) void refreshEmailAccess();
    window.setTimeout(() => byId("aiChatInput")?.focus(), 40);
  }

  function closeDrawer() {
    if (IS_POPOUT) {
      // Closing the pop-out returns the chats to the main window, panel closed.
      void dockBackToMain({ open: false });
      return;
    }
    const drawer = byId("aiAssistantDrawer");
    const btn = byId("aiAssistantBtn");
    closeAllPopovers();
    state.open = false;
    if (drawer) drawer.hidden = true;
    document.body.classList.remove("ai-assistant-open");
    applyLayout(); // releases the page width a docked panel was holding
    if (btn) {
      btn.classList.remove("is-open");
      btn.setAttribute("aria-expanded", "false");
    }
  }

  function toggleDrawer() {
    if (IS_POPOUT) return;
    if (state.poppedOut) {
      void sendToPopout("focus");
      return;
    }
    if (state.open) closeDrawer();
    else openDrawer();
  }

  function init() {
    if (state.initialized) return;
    state.initialized = true;

    if (!IS_POPOUT) {
      loadLayout();
      applyLayout();
      setupResizer();
    }

    byId("aiAssistantBtn")?.addEventListener("click", () => toggleDrawer());
    byId("aiCloseDrawerBtn")?.addEventListener("click", () => closeDrawer());
    byId("aiLayoutBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = !state.layoutMenuOpen;
      closeAllPopovers();
      if (willOpen) {
        state.layoutMenuOpen = true;
        renderLayoutMenu();
        const menu = byId("aiLayoutMenu");
        if (menu) menu.hidden = false;
      }
    });
    byId("aiNewChatBtn")?.addEventListener("click", () => void startNewChat());
    byId("aiIntegrationsBtn")?.addEventListener("click", () => void toggleIntegrationsView());
    byId("aiIntegrationsBackBtn")?.addEventListener("click", () => void toggleIntegrationsView(false));
    byId("aiIntegrationsRefreshBtn")?.addEventListener("click", () => void loadIntegrationsStatus());
    byId("aiHistoryBtn")?.addEventListener("click", () => void toggleHistoryView());
    byId("aiHistoryBackBtn")?.addEventListener("click", () => void toggleHistoryView(false));
    byId("aiHistoryRefreshBtn")?.addEventListener("click", () => void loadHistoryList());
    byId("aiHistorySearch")?.addEventListener("input", (e) => {
      state.historyQuery = e.target.value || "";
      renderHistoryList();
    });

    byId("aiAgentPickerBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = !state.agentMenuOpen;
      closeAllPopovers();
      if (willOpen) {
        state.agentMenuOpen = true;
        renderAgentMenu();
        const menu = byId("aiAgentMenu");
        if (menu) menu.hidden = false;
      }
    });

    byId("aiMoreBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = !state.moreMenuOpen;
      closeAllPopovers();
      if (willOpen) {
        state.moreMenuOpen = true;
        renderMoreMenu();
        const menu = byId("aiMoreMenu");
        if (menu) menu.hidden = false;
      }
    });

    byId("aiScopeBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleScopeMenu();
    });

    byId("aiAttachImageBtn")?.addEventListener("click", () => void pickAttachmentsViaDialog());
    byId("aiRevokeWriteBtn")?.addEventListener("click", () => revokeWriteAccess());
    byId("aiDictateBtn")?.addEventListener("click", () => void startDictation());
    byId("aiSendBtn")?.addEventListener("click", () => {
      if (state.busy) void cancelActiveRun();
      else void sendTypedMessage();
    });

    const input = byId("aiChatInput");
    input?.addEventListener("input", () => {
      autoResizeInput();
      updateSendButton();
    });
    input?.addEventListener("keydown", (e) => {
      if (e.isComposing) return;
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        void sendTypedMessage();
      } else if (e.key === "Escape" && state.busy) {
        e.preventDefault();
        void cancelActiveRun();
      }
    });
    input?.addEventListener("paste", (e) => {
      const items = e.clipboardData?.items;
      if (!items) return;
      // Images from the clipboard, or files copied in File Explorer.
      let attached = false;
      for (const item of items) {
        if (item.kind !== "file") continue;
        const file = item.getAsFile();
        if (file) {
          void attachAnyFile(file);
          attached = true;
        }
      }
      if (attached) e.preventDefault();
    });

    // Drag & drop files onto the composer: images, Outlook emails, PDFs, documents
    const composer = byId("aiComposerArea");
    composer?.addEventListener("dragover", (e) => {
      if (e.dataTransfer?.types?.includes("Files")) {
        e.preventDefault();
        composer.classList.add("is-dragover");
      }
    });
    composer?.addEventListener("dragleave", () => {
      composer.classList.remove("is-dragover");
    });
    composer?.addEventListener("drop", (e) => {
      composer.classList.remove("is-dragover");
      const files = e.dataTransfer?.files;
      if (!files || !files.length) return;
      e.preventDefault();
      for (const file of files) void attachAnyFile(file);
    });

    // Close popovers on outside click
    document.addEventListener("click", (e) => {
      if (!state.agentMenuOpen && !state.moreMenuOpen && !state.layoutMenuOpen && !state.scopeMenuOpen) return;
      const target = e.target;
      if (
        target?.closest?.("#aiAgentMenu") ||
        target?.closest?.("#aiMoreMenu") ||
        target?.closest?.("#aiLayoutMenu") ||
        target?.closest?.("#aiScopeMenu")
      ) {
        return;
      }
      closeAllPopovers();
    });

    // Global shortcut: Ctrl+Shift+A toggles AI Assistant drawer
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "a") {
        e.preventDefault();
        if (IS_POPOUT) byId("aiChatInput")?.focus();
        else toggleDrawer();
      } else if (e.key === "Escape" && state.open) {
        if (state.agentMenuOpen || state.moreMenuOpen || state.layoutMenuOpen || state.scopeMenuOpen) {
          e.preventDefault();
          closeAllPopovers();
        }
      }
    });

    window.addEventListener("pywebviewready", () => {
      updateDictationButton();
      void detectAgents({ silent: true });
    });

    getActiveChat();
    if (!IS_POPOUT && typeof window.getAciesSelectedContext === "function") {
      const sel = window.getAciesSelectedContext();
      if (sel?.project?.id) {
        syncFromSelection(sel);
      }
    }
    refreshScopeHeader();
    renderActiveChatsBar();
    updateAgentHeader();
    updateSendButton();
    updateDictationButton();
  }

  async function boot() {
    if (IS_POPOUT) {
      await mountPopoutMarkup();
      init();
      await initPopout();
      return;
    }
    init();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => void boot());
  } else {
    void boot();
  }

  // While the assistant is popped out, requests from the rest of the app go to
  // its window instead of the (empty) panel here.
  function selectionPayload({ project = null, deliverable = null } = {}) {
    return {
      project: project ? { id: String(project.id || "") } : null,
      deliverable: deliverable ? { id: String(deliverable.id || ""), name: String(deliverable.name || "") } : null,
    };
  }

  window.aciesAiAssistant = {
    open: openDrawer,
    close: closeDrawer,
    toggle: toggleDrawer,
    focusProject: (projectId, { deliverableId = "", deliverableName = "" } = {}) => {
      openDrawer({ focusProjectId: projectId, deliverableId, deliverableName });
    },
    syncFromSelection: (selection = {}) => {
      if (state.poppedOut) {
        void sendToPopout("syncFromSelection", selectionPayload(selection));
        return;
      }
      syncFromSelection(selection);
    },
    runQuickCommand: (commandId, options = {}) => {
      if (state.poppedOut) {
        return sendToPopout("runQuickCommand", { commandId, extraNote: options?.extraNote || "" });
      }
      return runQuickCommand(commandId, options);
    },
    reviewOutlookForIntake: () => {
      if (state.poppedOut) return sendToPopout("reviewOutlookForIntake");
      return reviewOutlookForIntake();
    },
    openIntegrations: () => {
      if (state.poppedOut) {
        void sendToPopout("openIntegrations");
        return;
      }
      openDrawer();
      void toggleIntegrationsView(true);
    },
    openWithPrompt: (promptText, { focusProjectId, deliverableId = "", deliverableName = "" } = {}) => {
      if (state.poppedOut) {
        void sendToPopout("prompt", { promptText: promptText || "", focusProjectId, deliverableId, deliverableName });
        return;
      }
      openDrawer({ focusProjectId, deliverableId, deliverableName });
      prefillInput(promptText || "");
    },
    popOut: () => popOutAssistant(),
    dockBack: () => dockBackToMain({ open: true }),
    setLayout: ({ mode, width, expanded } = {}) => {
      if (mode) setLayoutMode(mode);
      if (Number.isFinite(width)) setPanelWidth(width);
      if (typeof expanded === "boolean") setExpanded(expanded);
    },
    getLayout: () => ({ ...layout, docked: isEffectivelyDocked(), width: currentPanelWidth() }),
    refreshLayout: () => applyLayout(),
    // Cross-window plumbing (called by the desktop app or the other window).
    receiveDockBack,
    handleFromPopout,
    handleRemoteCommand,
    detectAgents,
    preferredAgent() {
      try { return window.localStorage?.getItem(STORAGE_AGENT_KEY); }
      catch { return null; }
    },
    async selectSetupAgent(kind) {
      await detectAgents();
      if (state.busy || !state.agents.some(agent => agent.kind === kind && agent.isInstalled)) {
        throw new Error("Assistant unavailable.");
      }
      if (state.chosenAgentKind === kind) {
        window.localStorage?.setItem(STORAGE_AGENT_KEY, kind);
      } else {
        switchAgent(kind);
      }
    },
    _state: state,
  };
})();
