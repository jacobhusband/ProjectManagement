/* ACIES Guided Design Copilot — Minimal One-Step-at-a-Time Walkthrough Controller */

(function () {
  "use strict";

  const STEP_META = [
    {
      id: "intake",
      phase: "Kickoff & Scope",
      headline: "Build your initial project scope",
      cta: "Yes, build initial scope",
    },
    {
      id: "setup",
      phase: "CAD & Backgrounds",
      headline: "Let's set up your backgrounds and sheets",
      cta: "Yes, set up my sheets",
    },
    {
      id: "lighting",
      phase: "Lighting Plan",
      headline: "Lay out and tag your lighting plan",
      cta: "Open Light Fixture Scheduler",
      toolHint: "lighting",
    },
    {
      id: "power",
      phase: "Power & Equipment",
      headline: "Lay out power and check code rules",
      cta: "Open Project Electrical Folder",
      toolHint: "power",
    },
    {
      id: "mep",
      phase: "Roof, Mech & Plumb",
      headline: "Recapture mechanical, plumbing & roof scope",
      cta: "Prepare New Backgrounds",
      toolHint: "mep",
    },
    {
      id: "distribution",
      phase: "Panels & Calcs",
      headline: "Sync panel schedules and run calculations",
      cta: "Open Panel Schedule AI Studio",
      toolHint: "panels",
    },
    {
      id: "qa",
      phase: "QA/QC & Issue",
      headline: "Clean drawings and publish your PDF set",
      cta: "Open Tools to Publish",
      toolHint: "publish",
    },
  ];

  const state = {
    projects: [],
    selectedProjectId: "",
    copilot: null,
    sheetPlan: null,
    stepIdx: 0,
    contextOpen: false,
    jumpOpen: false,
    loading: false,
    running: false,
    stepOutput: null, // transient result for current step
    errorMessage: "",
  };

  function hasPyApi(name) {
    return Boolean(window.pywebview && window.pywebview.api && typeof window.pywebview.api[name] === "function");
  }

  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function getRoot() {
    return document.getElementById("guidedCopilotRoot");
  }

  async function loadProjectList() {
    if (typeof db !== "undefined" && Array.isArray(db) && db.length > 0) {
      state.projects = db;
    } else if (hasPyApi("get_tasks")) {
      const res = await window.pywebview.api.get_tasks();
      if (Array.isArray(res)) state.projects = res;
    }
    if (!state.selectedProjectId && state.projects.length > 0) {
      // Prefer currently active project in Projects tab if available
      const selectedCtx =
        typeof window.getAciesSelectedContext === "function"
          ? window.getAciesSelectedContext()
          : null;
      const activeId =
        selectedCtx?.project?.id ||
        state.projects[0].id;
      state.selectedProjectId = String(activeId || state.projects[0].id || "");
    }
  }

  async function loadProjectCopilot(projectId, preserveStep) {
    state.selectedProjectId = String(projectId || "");
    state.loading = true;
    state.errorMessage = "";
    state.stepOutput = null;
    state.sheetPlan = null;
    render();

    if (!hasPyApi("copilot_get_state")) {
      state.loading = false;
      state.errorMessage = "Desktop backend is still loading. Try refreshing in a moment.";
      render();
      return;
    }

    try {
      const res = await window.pywebview.api.copilot_get_state(state.selectedProjectId);
      if (!res || res.status === "error") {
        state.errorMessage = (res && res.message) || "Could not inspect this project.";
        state.copilot = null;
      } else {
        state.copilot = res;
        if (!preserveStep) {
          const idx = STEP_META.findIndex((s) => s.id === res.activeStepId);
          state.stepIdx = idx >= 0 ? idx : 0;
        }
        if (STEP_META[state.stepIdx]?.id === "setup") {
          await loadSheetSetupPlan();
        }
      }
    } catch (err) {
      state.errorMessage = String(err && err.message ? err.message : err);
    } finally {
      state.loading = false;
      render();
    }
  }

  async function loadSheetSetupPlan(options) {
    if (!hasPyApi("copilot_plan_sheet_setup") || !state.selectedProjectId) return;
    try {
      const res = await window.pywebview.api.copilot_plan_sheet_setup(state.selectedProjectId, options || {});
      state.sheetPlan = res;
    } catch (err) {
      state.sheetPlan = { status: "error", message: String(err && err.message ? err.message : err) };
    }
  }

  async function persistProgress(activeStepId, addCompletedId) {
    if (!state.copilot || !hasPyApi("copilot_update_state")) return;
    const completed = Array.isArray(state.copilot.completedSteps) ? [...state.copilot.completedSteps] : [];
    if (addCompletedId && !completed.includes(addCompletedId)) {
      completed.push(addCompletedId);
    }
    state.copilot.completedSteps = completed;
    state.copilot.activeStepId = activeStepId;
    try {
      await window.pywebview.api.copilot_update_state(state.selectedProjectId, {
        activeStepId,
        completedSteps: completed,
      });
    } catch (_) {
      // Non-fatal persistence failure
    }
  }

  async function goToStep(idx) {
    if (state.running) return;
    const clamped = Math.max(0, Math.min(STEP_META.length - 1, idx));
    state.stepIdx = clamped;
    state.jumpOpen = false;
    state.stepOutput = null;
    state.errorMessage = "";
    const stepId = STEP_META[clamped].id;
    void persistProgress(stepId, null);
    if (stepId === "setup" && !state.sheetPlan) {
      state.loading = true;
      render();
      await loadSheetSetupPlan();
      state.loading = false;
    }
    render();
  }

  async function runPrimaryAction() {
    if (state.running || !state.copilot) return;
    const cur = STEP_META[state.stepIdx];
    state.errorMessage = "";

    if (cur.id === "intake") {
      state.running = true;
      render();
      try {
        const res = await window.pywebview.api.copilot_generate_initial_scope(state.selectedProjectId);
        if (res && res.status === "ok") {
          state.stepOutput = { kind: "intake", data: res };
          if (!state.copilot.completedSteps.includes("intake")) {
            state.copilot.completedSteps.push("intake");
          }
        } else {
          state.errorMessage = (res && res.message) || "Could not generate scope brief.";
        }
      } catch (err) {
        state.errorMessage = String(err);
      } finally {
        state.running = false;
        render();
      }
      return;
    }

    if (cur.id === "setup") {
      if (!state.sheetPlan || state.sheetPlan.status === "error") {
        state.errorMessage = (state.sheetPlan && state.sheetPlan.message) || "Sheet setup plan is not ready.";
        render();
        return;
      }
      state.running = true;
      render();
      try {
        const res = await window.pywebview.api.copilot_run_sheet_setup(state.selectedProjectId, state.sheetPlan);
        state.stepOutput = { kind: "setup", data: res };
        if (res && (res.status === "ok" || res.status === "partial")) {
          if (!state.copilot.completedSteps.includes("setup")) {
            state.copilot.completedSteps.push("setup");
          }
        } else {
          state.errorMessage = (res && res.message) || "Sheet setup encountered an error.";
        }
      } catch (err) {
        state.errorMessage = String(err);
      } finally {
        state.running = false;
        render();
      }
      return;
    }

    // Steps 3–7: launch the matching existing ACIES tool smoothly
    if (cur.id === "lighting") {
      document.querySelector('.main-tab-btn[data-tab="tools"]')?.click();
      document.getElementById("lightingPlanToolBtn")?.click();
    } else if (cur.id === "power") {
      if (hasPyApi("open_project_directory") && state.copilot.project) {
        await window.pywebview.api.open_project_directory("electrical", state.copilot.project);
      }
    } else if (cur.id === "mep") {
      document.querySelector('.main-tab-btn[data-tab="tools"]')?.click();
      document.getElementById("newBackgroundsToolBtn")?.click();
    } else if (cur.id === "distribution") {
      document.querySelector('.main-tab-btn[data-tab="tools"]')?.click();
      document.getElementById("panelScheduleAiBtn")?.click();
    } else if (cur.id === "qa") {
      document.querySelector('.main-tab-btn[data-tab="tools"]')?.click();
    }
  }

  async function draftMissingCadRfi() {
    if (!hasPyApi("copilot_draft_missing_cad_rfi") || !state.sheetPlan) return;
    try {
      const res = await window.pywebview.api.copilot_draft_missing_cad_rfi(
        state.selectedProjectId,
        state.sheetPlan.missingCadSheets || []
      );
      if (res && res.status === "error") {
        state.errorMessage = res.message || "Could not open Outlook draft.";
        render();
      }
    } catch (err) {
      state.errorMessage = String(err);
      render();
    }
  }

  function openAskInAssistant(question) {
    const q = String(question || "").trim();
    if (!q) return;
    const projLabel = state.copilot ? `${state.copilot.project.id} ${state.copilot.project.name}` : "";
    const stepLabel = STEP_META[state.stepIdx]?.phase || "";
    const prompt = projLabel ? `[${projLabel} — ${stepLabel}] ${q}` : q;
    const focusProjectId = state.copilot?.project?.id || state.selectedProjectId || undefined;
    if (window.aciesAiAssistant && typeof window.aciesAiAssistant.openWithPrompt === "function") {
      window.aciesAiAssistant.openWithPrompt(prompt, { focusProjectId });
      return;
    }
    const btn = document.getElementById("aiAssistantBtn");
    const drawer = document.getElementById("aiAssistantDrawer");
    if (drawer && drawer.hidden && btn) {
      btn.click();
    }
    const input = document.getElementById("aiChatInput");
    if (input) {
      input.value = prompt;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    }
  }

  function renderStepBody(cur, ctx) {
    const traits = ctx.traits || {};

    if (cur.id === "intake") {
      if (state.stepOutput && state.stepOutput.kind === "intake") {
        const d = state.stepOutput.data;
        return `
          <div class="gc-box">
            <div class="gc-box-title">Initial scope brief ready</div>
            <ul class="gc-bullets">
              ${(d.summaryLines || []).map((l) => `<li><span class="gc-bullet-arrow">✓</span><span>${escapeHtml(l)}</span></li>`).join("")}
            </ul>
            ${
              d.scopeFile
                ? `<div><button type="button" class="gc-link-btn accent" data-open-path="${escapeHtml(d.scopeFile)}">Open initial_scope.md →</button></div>`
                : ""
            }
          </div>
        `;
      }
      const desc = traits.hasAsBuilts
        ? "I found existing electrical as-builts in Survey/ and matched similar past projects. Ready to draft your initial scope brief?"
        : "I didn't find electrical as-builts in Survey/ yet. I can flag a site survey recommendation, pull similar past projects, and draft your initial scope.";
      const bullets = [
        traits.hasAsBuilts
          ? "Use electrical as-builts in Survey/ as your starting baseline"
          : "Recommend a Site Survey in AciesSurveyReports before layout",
        ctx.similarProjects && ctx.similarProjects.length
          ? `Reference ${ctx.similarProjects.length} similar past project(s): ${ctx.similarProjects.map((p) => p.id).join(", ")}`
          : "Use standard ACIES electrical baseline",
        traits.hasArchBackgrounds
          ? "Check your latest Arch/ backgrounds for Kitchen, Roof, and Title 24 scope"
          : "Note that Arch/ backgrounds are still pending",
      ];
      return `
        <p class="gc-desc">${escapeHtml(desc)}</p>
        <div class="gc-box">
          <div class="gc-box-title">What I'll handle for you</div>
          <ul class="gc-bullets">
            ${bullets.map((b) => `<li><span class="gc-bullet-arrow">›</span><span>${escapeHtml(b)}</span></li>`).join("")}
          </ul>
        </div>
      `;
    }

    if (cur.id === "setup") {
      if (state.stepOutput && state.stepOutput.kind === "setup") {
        const res = state.stepOutput.data || {};
        const rows = (res.results || [])
          .map((r) => {
            const ok = Boolean(r.success);
            const meta = ok
              ? `Scale: ${r.scaleLabel || "1/8\"=1'-0\""} · ${(r.placedTitleBars || []).length} title bar(s)`
              : r.error || "Failed";
            return `
              <div class="gc-result-row">
                <div>
                  <div class="gc-match-sheet">${ok ? "✓" : "✕"} ${escapeHtml(r.sheetNumber || r.targetName || "")}</div>
                  <div class="gc-result-meta">${escapeHtml(meta)}</div>
                </div>
                ${
                  ok && r.targetDwg
                    ? `<button type="button" class="gc-ghost-btn" data-open-path="${escapeHtml(r.targetDwg)}">Open in AutoCAD</button>`
                    : ""
                }
              </div>
            `;
          })
          .join("");

        const missing = res.missingCadSheets || [];
        const callout = missing.length
          ? `<div class="gc-callout">
              <span>Missing CAD file for: ${escapeHtml(missing.map((m) => m.sheetCode || m.label).join(", "))}</span>
              <button type="button" class="gc-callout-btn" id="gcDraftRfiBtn">Draft Architect RFI</button>
            </div>`
          : "";

        return `
          <p class="gc-desc">Your electrical sheets are ready. Open any sheet in AutoCAD to review the viewport framing, title block, and section title bar.</p>
          <div class="gc-result-list">${rows}</div>
          ${callout}
        `;
      }

      if (!state.sheetPlan || state.sheetPlan.status === "error") {
        const msg = (state.sheetPlan && state.sheetPlan.message) || "Scanning Arch/ backgrounds and CAD templates...";
        return `<p class="gc-desc">${escapeHtml(msg)}</p>`;
      }

      const plan = state.sheetPlan;
      const stylesHtml = (plan.availableStyles || [])
        .map(
          (st) =>
            `<button type="button" class="gc-style-pill ${st === plan.numberingStyle ? "is-active" : ""}" data-style="${escapeHtml(st)}">${escapeHtml(st)}</button>`
        )
        .join("");

      const taskRows = (plan.sheetTasks || [])
        .map((t) => {
          const srcText = t.matchedCad
            ? `← ${t.matchedCad.name}`
            : t.archPdf
              ? `PDF only (${t.archPdf.sheetCode || "no CAD"})`
              : "No Arch background found yet";
          const cls = t.matchedCad ? "" : "missing";
          return `
            <div class="gc-match-row">
              <span class="gc-match-sheet">${escapeHtml(t.sheetNumber)} ${escapeHtml(t.role === "power" ? "Power" : t.role === "lighting" ? "Lighting" : "Roof")}</span>
              <span class="gc-match-source ${cls}" title="${escapeHtml(srcText)}">${escapeHtml(srcText)}</span>
            </div>
          `;
        })
        .join("");

      const missing = plan.missingCadSheets || [];
      const missingCallout = missing.length
        ? `<div class="gc-callout">
            <span>Found PDF only (no CAD) for ${escapeHtml(missing.map((m) => m.sheetCode || m.label).join(", "))}.</span>
            <button type="button" class="gc-callout-btn" id="gcDraftRfiBtn">Draft Architect RFI</button>
          </div>`
        : "";

      return `
        <p class="gc-desc">I checked your Arch/ folder and matched your numbering style (${escapeHtml(plan.detectedNumberingStyle)}). Ready to copy templates, attach Xrefs in Model Space, place scaled viewports, and populate your title blocks and section title bars?</p>
        <div class="gc-box">
          <div class="gc-setup-row">
            <span class="gc-setup-label">Sheet numbering</span>
            <div class="gc-style-pills">${stylesHtml}</div>
          </div>
          <div class="gc-setup-row">
            <span class="gc-setup-label">Title block</span>
            <span class="gc-match-source">${escapeHtml((plan.titleBlockSource && plan.titleBlockSource.label) || "Template x-TB.dwg")}</span>
          </div>
          <div class="gc-match-list">${taskRows}</div>
        </div>
        ${missingCallout}
      `;
    }

    // Steps 3–7: Calm, single-step guidance wired to existing ACIES tools
    const stepCopy = {
      lighting: {
        desc: "Lay out luminaires on your cleaned RCP, then run LIGHTPLANSCAN in AutoCAD and validate room wattages and Title 24 controls in Light Fixture Scheduler.",
        bullets: [
          "Import fixture scan into Light Fixture Scheduler",
          "Check Title 24 dimming (>100 sf & >0.5 W/sf) and daylight zones",
          "Run LIGHTPLANAPPLY to place clean lighting tags on your drawing",
        ],
      },
      power: {
        desc: traits.hasKitchen
          ? "Lay out power on E01.00 and capture your commercial kitchen equipment connections, GFCI outlets, and Title 24 controlled receptacles."
          : "Lay out general, GFCI, TR, and Title 24 controlled receptacles on E01.00, plus furniture feeds and dedicated panel receptacles.",
        bullets: [
          "Verify controlled receptacles within 6 ft of uncontrolled outlets (T24 130.5(d))",
          "Check GFCI protection, tamper-resistant outlets, and dedicated panel receptacle",
          traits.hasKitchen ? "Capture commercial kitchen equipment voltages, phases & hood interlocks" : "Verify furniture feed POC and interior signage power",
        ],
      },
      mep: {
        desc: "Check for the latest Mechanical and Plumbing backgrounds so every RTU, exhaust fan, water heater, and sink disposer is powered and coordinated.",
        bullets: [
          "Verify rooftop units shown dashed on RCP + rooftop GFCI service receptacle",
          "Confirm duct smoke detectors for any air system >= 2,000 CFM",
          "Cross-check Mechanical MCA/MOCP ratings and Plumbing disposers/water heaters",
        ],
      },
      distribution: {
        desc: "Consolidate lighting, power, and MEP loads into balanced panel schedules, check service capacity, and verify <= 5% voltage drop.",
        bullets: [
          "Sync loads in Panel Schedule AI Studio",
          "Check feeder & branch voltage drop in WireSizerApplication",
          "Verify kAIC / AIC ratings on your Single-Line Diagram",
        ],
      },
      qa: {
        desc: "Run a final CAD and code checklist audit, clean drawings if needed, and batch-plot your permit PDF package.",
        bullets: [
          "Run Clean Drawings / ProjectAuditCommand across Electrical DWGs",
          "Batch-plot and merge PDFs via Publish DWGs",
          "Confirm sheet index matches every plotted sheet before sending",
        ],
      },
    }[cur.id];

    return `
      <p class="gc-desc">${escapeHtml(stepCopy.desc)}</p>
      <div class="gc-box">
        <div class="gc-box-title">Next up in this phase</div>
        <ul class="gc-bullets">
          ${stepCopy.bullets.map((b) => `<li><span class="gc-bullet-arrow">›</span><span>${escapeHtml(b)}</span></li>`).join("")}
        </ul>
      </div>
    `;
  }

  function render() {
    const root = getRoot();
    if (!root) return;

    if (!state.projects.length) {
      root.innerHTML = `<div class="gc-empty">Add a project in the <strong>Projects</strong> tab first, then come back here for step-by-step guidance.</div>`;
      return;
    }

    const cur = STEP_META[state.stepIdx] || STEP_META[0];
    const ctx = state.copilot;
    const completed = (ctx && ctx.completedSteps) || [];
    const isDone = completed.includes(cur.id);
    const pct = Math.round(((state.stepIdx + 1) / STEP_META.length) * 100);
    const isLast = state.stepIdx === STEP_META.length - 1;
    const hasCompletedOutput = Boolean(state.stepOutput && (state.stepOutput.kind === cur.id));

    const projectOptions = state.projects
      .map((p) => {
        const pid = String(p.id || "");
        const label = `${pid} — ${p.name || "Untitled"}`;
        return `<option value="${escapeHtml(pid)}" ${pid === state.selectedProjectId ? "selected" : ""}>${escapeHtml(label)}</option>`;
      })
      .join("");

    const contextItems = (ctx && ctx.contextItems) || [];
    const contextHtml = state.contextOpen
      ? `
        <section class="gc-context-panel">
          <div class="gc-context-header">
            <span>What AI sees for this project</span>
            <button type="button" class="gc-link-btn" id="gcCloseCtxBtn">Close</button>
          </div>
          <ul class="gc-context-list">
            ${contextItems
              .map(
                (c) => `<li><span class="gc-context-label">${escapeHtml(c.label)}</span><span title="${escapeHtml(c.detail || "")}">${escapeHtml(c.status)}</span></li>`
              )
              .join("")}
          </ul>
        </section>
      `
      : "";

    const jumpHtml = state.jumpOpen
      ? `
        <div class="gc-jump-menu">
          ${STEP_META.map((s, idx) => {
            const done = completed.includes(s.id);
            return `
              <button type="button" class="gc-jump-item ${idx === state.stepIdx ? "is-current" : ""}" data-jump-idx="${idx}">
                <span>${idx + 1}. ${escapeHtml(s.phase)}</span>
                <span class="${done ? "gc-jump-done" : ""}">${done ? "Done ✓" : idx === state.stepIdx ? "Current" : ""}</span>
              </button>
            `;
          }).join("")}
        </div>
      `
      : "";

    const bodyHtml = state.loading
      ? `<p class="gc-desc">Checking your project folders...</p>`
      : ctx
        ? renderStepBody(cur, ctx)
        : `<p class="gc-desc">${escapeHtml(state.errorMessage || "Select a project to begin.")}</p>`;

    const errorHtml = state.errorMessage && ctx
      ? `<div class="gc-callout error"><span>${escapeHtml(state.errorMessage)}</span></div>`
      : "";

    const primaryLabel = state.running ? "Working in AutoCAD..." : cur.cta;
    const showPrimary = !hasCompletedOutput && Boolean(ctx) && !state.loading;
    const showContinue = hasCompletedOutput || (cur.id !== "intake" && cur.id !== "setup");

    root.innerHTML = `
      <div class="gc-shell">
        <div class="gc-topbar">
          <select id="gcProjectSelect" class="gc-project-select" aria-label="Active project">${projectOptions}</select>
          <div class="gc-topbar-actions">
            <button type="button" class="gc-ghost-btn" id="gcContextBtn">AI Context (${contextItems.length})</button>
            <button type="button" class="gc-ghost-btn" id="gcRefreshBtn" title="Rescan project folders">Refresh</button>
          </div>
        </div>

        ${contextHtml}

        <div class="gc-progress-wrap">
          <div class="gc-progress-meta">
            <span class="gc-step-counter">Step ${state.stepIdx + 1} of ${STEP_META.length}</span>
            <div class="gc-progress-links">
              <button type="button" class="gc-link-btn" id="gcPrevBtn" ${state.stepIdx === 0 || state.running ? "disabled" : ""}>← Back</button>
              <button type="button" class="gc-link-btn accent" id="gcJumpBtn">All steps</button>
            </div>
          </div>
          <div class="gc-progress-track"><div class="gc-progress-fill" style="width:${pct}%"></div></div>
          ${jumpHtml}
        </div>

        <section class="gc-card">
          <div class="gc-card-eyebrow">
            <span class="gc-pill">${escapeHtml(cur.phase)}</span>
            ${isDone ? `<span class="gc-pill done">Done</span>` : ""}
          </div>
          <h2 class="gc-headline">${escapeHtml(cur.headline)}</h2>
          ${bodyHtml}
          ${errorHtml}

          <div class="gc-actions">
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
              ${showPrimary ? `<button type="button" class="gc-primary-btn" id="gcPrimaryBtn" ${state.running ? "disabled" : ""}>${escapeHtml(primaryLabel)}</button>` : ""}
              ${
                showContinue && !isLast && !state.loading && ctx
                  ? `<button type="button" class="${hasCompletedOutput ? "gc-primary-btn" : "gc-ghost-btn"}" id="gcNextBtn">${
                      hasCompletedOutput ? "Continue to Next Step →" : "Mark done & next →"
                    }</button>`
                  : ""
              }
            </div>
            ${!isLast && !hasCompletedOutput && !state.running ? `<button type="button" class="gc-link-btn" id="gcSkipBtn">Skip for now</button>` : ""}
          </div>
        </section>

        <form class="gc-ask-bar" id="gcAskForm">
          <input type="text" class="gc-ask-input" id="gcAskInput" placeholder="Have a question or want a different tool? Ask AI..." />
          <button type="submit" class="gc-ghost-btn">Ask</button>
        </form>
      </div>
    `;

    bindEvents(root);
  }

  function bindEvents(root) {
    root.querySelector("#gcProjectSelect")?.addEventListener("change", (e) => {
      void loadProjectCopilot(e.target.value, false);
    });
    root.querySelector("#gcContextBtn")?.addEventListener("click", () => {
      state.contextOpen = !state.contextOpen;
      render();
    });
    root.querySelector("#gcCloseCtxBtn")?.addEventListener("click", () => {
      state.contextOpen = false;
      render();
    });
    root.querySelector("#gcRefreshBtn")?.addEventListener("click", () => {
      void loadProjectCopilot(state.selectedProjectId, true);
    });
    root.querySelector("#gcPrevBtn")?.addEventListener("click", () => {
      void goToStep(state.stepIdx - 1);
    });
    root.querySelector("#gcJumpBtn")?.addEventListener("click", () => {
      state.jumpOpen = !state.jumpOpen;
      render();
    });
    root.querySelectorAll("[data-jump-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        void goToStep(Number(btn.dataset.jumpIdx));
      });
    });
    root.querySelector("#gcPrimaryBtn")?.addEventListener("click", () => {
      void runPrimaryAction();
    });
    root.querySelector("#gcNextBtn")?.addEventListener("click", async () => {
      const curId = STEP_META[state.stepIdx].id;
      const nextIdx = Math.min(STEP_META.length - 1, state.stepIdx + 1);
      await persistProgress(STEP_META[nextIdx].id, curId);
      await goToStep(nextIdx);
    });
    root.querySelector("#gcSkipBtn")?.addEventListener("click", () => {
      void goToStep(state.stepIdx + 1);
    });
    root.querySelectorAll("[data-style]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (state.running) return;
        state.loading = true;
        render();
        await loadSheetSetupPlan({ numberingStyle: btn.dataset.style });
        state.loading = false;
        render();
      });
    });
    root.querySelectorAll("[data-open-path]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (hasPyApi("open_path")) {
          void window.pywebview.api.open_path(btn.dataset.openPath);
        }
      });
    });
    root.querySelector("#gcDraftRfiBtn")?.addEventListener("click", () => {
      void draftMissingCadRfi();
    });
    root.querySelector("#gcAskForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = root.querySelector("#gcAskInput");
      if (input && input.value.trim()) {
        openAskInAssistant(input.value.trim());
        input.value = "";
      }
    });
  }

  window.GuidedCopilotUI = {
    async onTabActivated(projectId) {
      await loadProjectList();
      const targetId = projectId || state.selectedProjectId;
      if (targetId) {
        await loadProjectCopilot(targetId, false);
      } else {
        render();
      }
    },
  };
})();
