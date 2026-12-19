(() => {
  "use strict";

  // Start Project: copy the electrical CAD templates, the Panels workbook and the
  // standard folders into a project. The backend (project_setup.py) proposes the
  // sheet naming style; nothing is written until the person presses Start project.

  const STYLE_FORMATTERS = {
    "E00.00": (major, minor) => `E${String(major).padStart(2, "0")}.${String(minor).padStart(2, "0")}`,
    "E0.0": (major, minor) => `E${major}.${minor}`,
    "E-0": (major, minor) => (minor ? `E-${major}.${minor}` : `E-${major}`),
    "E-0.0": (major, minor) => `E-${major}.${minor}`,
  };

  const state = {
    context: null,
    projectRootOverride: "",
    preview: null,
    style: "",
    templateSetId: "",
    folders: [],
    panelsWorkbook: "",
    templateFolder: "",
    includeTitleblock: true,
    autoSetupBackgrounds: false,
    cleanPower: false,
    backgroundSelection: { titleblockId: "", floorPlanId: "", rcpId: "", sitePlanId: "" },
    excludedSources: new Set(),
    styleTouched: false,
    loading: false,
  };

  const byId = (id) => document.getElementById(id);
  const api = () => window.pywebview?.api || null;

  function notify(message, duration = 4500) {
    if (typeof window.toast === "function") window.toast(message, duration);
    else console.info(`[start-project] ${message}`);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function lower(value) {
    return String(value || "").toLowerCase();
  }

  // ------------------------------------------------------------ preferences

  function getPrefs() {
    // userSettings is script.js's top-level settings object (shared global scope).
    const settings = typeof userSettings !== "undefined" ? userSettings : null;
    const prefs = settings && typeof settings.projectSetup === "object" ? settings.projectSetup : {};
    return { ...prefs };
  }

  async function savePrefs(patch) {
    if (typeof userSettings === "undefined" || !userSettings) return;
    userSettings.projectSetup = { ...getPrefs(), ...patch };
    if (typeof persistUserSettingsLocally === "function") {
      await persistUserSettingsLocally({ silent: true });
    }
  }

  function buildOptions() {
    const prefs = getPrefs();
    const options = { useAi: prefs.useAi !== false, lastStyle: prefs.lastStyle || "" };
    if (state.templateFolder || prefs.templateFolder) {
      options.templateFolder = state.templateFolder || prefs.templateFolder;
    }
    if (state.preview) options.panelsWorkbook = state.panelsWorkbook;
    else if (prefs.panelsWorkbook) options.panelsWorkbook = prefs.panelsWorkbook;
    if (Array.isArray(prefs.folders)) options.folders = prefs.folders;
    if (state.preview) options.folders = state.folders;
    return options;
  }

  // ------------------------------------------------------------ dialog shell

  function ensureDialog() {
    let dialog = byId("startProjectDlg");
    if (dialog) return dialog;
    dialog = el("dialog", "spx-dialog");
    dialog.id = "startProjectDlg";
    dialog.setAttribute("aria-labelledby", "startProjectTitle");
    dialog.innerHTML = `
      <div class="spx-shell">
        <header class="spx-header">
          <div class="spx-title-wrap">
            <div class="spx-mark" aria-hidden="true">
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
                stroke-linecap="round" stroke-linejoin="round">
                <path d="M4 20h16a1 1 0 0 0 1-1V8a1 1 0 0 0-1-1h-7.9a1 1 0 0 1-.8-.4L10.2 5.4a1 1 0 0 0-.8-.4H4a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1Z"></path>
                <path d="M12 10v6M9 13h6"></path>
              </svg>
            </div>
            <div>
              <div id="startProjectTitle" class="spx-title">Start Project</div>
              <div id="startProjectSubtitle" class="spx-subtitle"></div>
            </div>
          </div>
          <button class="icon-btn" id="startProjectCloseBtn" type="button" aria-label="Close Start Project" title="Close">X</button>
        </header>
        <div class="spx-body" id="startProjectBody"></div>
        <footer class="spx-footer">
          <div class="spx-footer-note" id="startProjectFooterNote"></div>
          <div class="spx-footer-actions">
            <button class="btn" id="startProjectCancelBtn" type="button">Cancel</button>
            <button class="btn btn-primary" id="startProjectRunBtn" type="button" disabled>Start project</button>
          </div>
        </footer>
      </div>`;
    document.body.appendChild(dialog);
    byId("startProjectCloseBtn").addEventListener("click", closeDialog);
    byId("startProjectCancelBtn").addEventListener("click", closeDialog);
    byId("startProjectRunBtn").addEventListener("click", () => void runSetup());
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      closeDialog();
    });
    return dialog;
  }

  function closeDialog() {
    const dialog = byId("startProjectDlg");
    if (dialog?.open) dialog.close();
  }

  function setBody(...nodes) {
    const body = byId("startProjectBody");
    body.replaceChildren(...nodes);
  }

  function showLoading(message) {
    state.loading = true;
    byId("startProjectRunBtn").disabled = true;
    const wrap = el("div", "spx-loading");
    wrap.append(el("div", "spx-spinner"), el("div", "spx-loading-text", message));
    setBody(wrap);
  }

  // Progress from preview_project_setup while the spinner is up.
  function updateLoading(message) {
    if (!state.loading || !message) return;
    const text = byId("startProjectDlg")?.querySelector(".spx-loading-text");
    if (text) text.textContent = message;
  }

  function showError(message, { allowFolderPick = false, allowTemplatePick = false } = {}) {
    state.loading = false;
    byId("startProjectRunBtn").disabled = true;
    const wrap = el("div", "spx-error");
    wrap.append(el("div", "spx-error-text", message || "Something went wrong."));
    const actions = el("div", "spx-error-actions");
    if (allowFolderPick) {
      const pick = el("button", "btn", "Choose project folder");
      pick.type = "button";
      pick.addEventListener("click", async () => {
        const path = await pickFolder(getContextRoot());
        if (path) {
          state.projectRootOverride = path;
          void loadPreview();
        }
      });
      actions.append(pick);
    }
    if (allowTemplatePick) {
      const pick = el("button", "btn", "Choose CAD Template folder");
      pick.type = "button";
      pick.addEventListener("click", async () => {
        const path = await pickFolder(state.templateFolder);
        if (path) {
          state.templateFolder = path;
          state.panelsWorkbook = "";
          await savePrefs({ templateFolder: path });
          void loadPreview();
        }
      });
      actions.append(pick);
    }
    const retry = el("button", "btn ghost", "Try again");
    retry.type = "button";
    retry.addEventListener("click", () => void loadPreview());
    actions.append(retry);
    wrap.append(actions);
    setBody(wrap);
  }

  // ------------------------------------------------------------ paths & pickers

  function getContextRoot() {
    if (state.projectRootOverride) return state.projectRootOverride;
    if (typeof getLaunchContextProjectRoot === "function") return getLaunchContextProjectRoot(state.context);
    return String(state.context?.rootProjectPath || state.context?.projectPath || "");
  }

  async function pickFolder(defaultPath) {
    const selection = await api()?.select_folder(defaultPath || null);
    if (!selection || selection.status !== "success" || !selection.path) return "";
    return String(selection.path).trim();
  }

  async function pickWorkbook() {
    const result = await api()?.select_files({
      default_directory: state.panelsWorkbook ? state.panelsWorkbook.replace(/[\\/][^\\/]*$/, "") : null,
      allow_multiple: false,
      file_types: ["Excel workbooks (*.xls;*.xlsx;*.xlsm)", "All files (*.*)"],
    });
    if (!result || result.status !== "success" || !result.paths?.length) return "";
    return String(result.paths[0]).trim();
  }

  // ------------------------------------------------------------ preview

  async function loadPreview() {
    const bridge = api();
    if (!bridge?.preview_project_setup) {
      showError("Start Project needs the desktop app.");
      return;
    }
    showLoading("Looking at the project, its drawings and past projects for the same client...");
    try {
      const result = await bridge.preview_project_setup(
        state.projectRootOverride || null,
        state.projectRootOverride ? null : state.context,
        buildOptions(),
        null
      );
      if (result?.status !== "success") {
        const code = String(result?.code || "");
        if (result?.templateFolder) state.templateFolder = result.templateFolder;
        showError(result?.message || "Could not read the project.", {
          allowFolderPick: ["manual_selection_required", "server_project_path_required"].includes(code) || !code,
          allowTemplatePick: ["template_folder_missing", "no_template_sheets"].includes(code),
        });
        return;
      }
      applyPreview(result);
    } catch (error) {
      showError(error?.message || "Could not read the project.", { allowFolderPick: true });
    }
  }

  function applyPreview(preview) {
    const previousStyle = state.preview && state.styleTouched ? state.style : "";
    const previousSet = state.preview?.projectRoot === preview.projectRoot ? state.templateSetId : null;
    if (preview.accountSet) {
      preview.templateSets = [preview.accountSet, ...preview.templateSets];
      preview.recommendedTemplateSet = preview.accountSet.id;
    }
    state.preview = preview;
    state.loading = false;
    state.templateFolder = preview.templateFolder || "";
    state.panelsWorkbook = preview.panelsWorkbookExists ? (preview.panelsWorkbook || "") : "";
    state.folders = Array.isArray(preview.folders) ? [...preview.folders] : [];
    state.style = previousStyle || preview.decision?.style || "E-0";
    const setIds = (preview.templateSets || []).map((item) => item.id);
    state.templateSetId =
      previousSet !== null && setIds.includes(previousSet) ? previousSet : preview.recommendedTemplateSet || setIds[0] || "";
    if (previousSet !== state.templateSetId || currentSet()?.preserve) resetSheetSelection();
    const bg = preview.cadBackgrounds || {};
    const rec = bg.recommended || {};
    const discoveredZones = Array.isArray(bg.zones) && bg.zones.length >= 2
      ? bg.zones.map((z) => ({ ...z, enabled: true }))
      : [];
    const hasAnyRec = Boolean(rec.titleblockId || rec.floorPlanId || rec.rcpId || rec.sitePlanId || discoveredZones.length);
    state.autoSetupBackgrounds = Boolean(bg.available && hasAnyRec);
    state.backgroundSelection = {
      titleblockId: rec.titleblockId || "",
      floorPlanId: rec.floorPlanId || "",
      rcpId: rec.rcpId || "",
      sitePlanId: rec.sitePlanId || "",
      zones: discoveredZones,
    };
    byId("startProjectSubtitle").textContent = [preview.projectId, preview.projectName].filter(Boolean).join("  ·  ");
    render();
  }

  function currentSet() {
    return (state.preview?.templateSets || []).find((item) => item.id === state.templateSetId) || null;
  }

  function resetSheetSelection() {
    state.excludedSources = new Set((currentSet()?.optional || []).map(lower));
    state.cleanPower = false;
    state.fullBranch = false;
    const refs = state.preview?.branchReferences || {};
    state.branchOptions = {demo:false, roof:Boolean(refs["roof plan.png"]), desk:Boolean(refs["Greeter4.png"]), prototype:true};
  }

  function sheetTargetName(sheet, style) {
    const format = STYLE_FORMATTERS[style] || STYLE_FORMATTERS["E-0"];
    return `${format(sheet.major, sheet.minor)}${sheet.rest}.dwg`;
  }

  function buildPlan() {
    const preview = state.preview;
    const electricalNames = new Set((preview.electricalEntries || []).map(lower));
    if (state.cleanPower) {
      const job = preview.branchPower;
      const folder = state.fullBranch ? "Schwab working set" : job.folder;
      return [{kind: "folder", label: folder, exists: electricalNames.has(lower(folder))}];
    }
    const xrefNames = new Set((preview.xrefsEntries || []).map(lower));
    const items = [];
    state.folders.forEach((name) => {
      items.push({ kind: "folder", label: name, exists: electricalNames.has(lower(name)) });
    });
    (currentSet()?.sheets || []).forEach((sheet) => {
      const label = currentSet()?.preserve ? sheet.fileName : sheetTargetName(sheet, state.style);
      items.push({
        kind: "sheet",
        label,
        sourceName: sheet.fileName,
        exists: electricalNames.has(lower(label)),
      });
    });
    if (!currentSet()?.preserve && state.includeTitleblock) {
      (preview.titleblocks || []).forEach((name) => {
        items.push({ kind: "titleblock", label: `Xrefs\\${name}`, sourceName: name, exists: xrefNames.has(lower(name)) });
      });
    }
    if (state.panelsWorkbook) {
      const base = state.panelsWorkbook.split(/[\\/]/).pop();
      const label = preview.projectId ? `${preview.projectId} ${base}` : base;
      items.push({ kind: "panels", label, sourceName: base, exists: electricalNames.has(lower(label)) });
    }
    return items;
  }

  // ------------------------------------------------------------ render

  function render() {
    const preview = state.preview;
    if (!preview) return;
    const body = el("div", "spx-grid");
    const left = el("div", "spx-col");
    const right = el("div", "spx-col");
    left.append(renderTarget(), renderTemplateSet());
    const account = currentSet();
    if (account?.preserve) {
      const guide = section(account.sourceLabel, "Copy editable DWGs intact. Generic CAD setup is off.");
      if (account.folder) guide.append(el("div", "spx-path", account.folder));
      else guide.append(el("p", "", "Add branch DWGs under CAD Template / Charles Schwab, reconnect to Novi, or select a generic set."));
      const job = preview.branchPower;
      if (job) {
        const mode = el("select", "spx-select");
        mode.setAttribute("aria-label", "Schwab setup workflow");
        ["Copy source drawings intact", "Clean and plot E2.1 only", "Clean and plot a branch set"].forEach((name, index) => {
          const option = el("option", "", name);
          option.value = String(index);
          mode.append(option);
        });
        mode.selectedIndex = state.fullBranch ? 2 : state.cleanPower ? 1 : 0;
        mode.addEventListener("change", () => {
          state.cleanPower = mode.selectedIndex > 0;
          state.fullBranch = mode.selectedIndex === 2;
          render();
        });
        guide.append(mode);
      } else if (account.sourceLabel.startsWith("Novi")) {
        guide.append(el("p", "", "For E2.1 cleanup, provide one matching X-…_BS.dwg and X-…_TB.dwg pair in the new project's Xrefs folder."));
      }
      if (state.cleanPower) {
        guide.append(el("p", "", "Preserves Novi’s keyed notes, title bars and sample details. Review them against this branch’s scope. Existing-area shading is a draft on E-EXISTING-REVIEW when the architectural ceiling PDF and CAD layers agree. Verify scope before use."));
      } else {
        account.instructions.forEach((line) => guide.append(el("p", "", line)));
        if (account.optional.length) guide.append(el("p", "", "Energy and coordination drawings are optional. Select them when in scope."));
      }
      left.append(guide);
    } else {
      left.append(renderNaming(), renderCadBackgrounds());
    }
    if (state.cleanPower) {
      const job = preview.branchPower;
      const count = 14 + ["demo", "roof", "desk"].filter(k => state.branchOptions[k]).length;
      const summary = section(state.fullBranch ? count + "-sheet branch set" : "Standalone E2.1", "Existing project drawings stay untouched.");
      if (state.fullBranch) {
        const refs = preview.branchReferences || {};
        summary.append(el("p", "", refs["Branch-RCP.dwg"] || "Missing coordinated ceiling plan"));
        for (const [key, label, file] of [
          ["demo", "E1.0 Demolition", "Branch-Demo.dwg"],
          ["roof", "E2.4 Roof", "roof plan.png"],
          ["desk", "E5.6 Dual greeter desk", "Greeter4.png"],
          ["prototype", "Keep prototype elevation details on E2.3", null]
        ]) {
          const row = el("label", "spx-check");
          const input = el("input");
          input.type = "checkbox";
          input.checked = state.branchOptions[key];
          input.disabled = Boolean(file && !refs[file]);
          input.addEventListener("change", () => {state.branchOptions[key] = input.checked; render();});
          row.append(input, el("span", "", label + (input.disabled ? " · reference unavailable" : "")));
          summary.append(row);
        }
      }
      summary.append(el("p", "", job.base), el("p", "", job.titleblock),
        el("p", "", state.fullBranch ? "Creates separate DWGs, Xrefs and a review PDF in Electrical / Schwab working set. One-line, schedules and energy reports remain pending." : "Creates a DWG, review PDF and local Xrefs in Electrical / " + job.folder + "."));
      if (buildPlan()[0].exists) summary.append(el("p", "spx-warning", "This output folder already exists."));
      right.append(summary);
    } else right.append(renderPlan(), renderSources());
    body.append(left, right);
    setBody(body);
    updateFooter();
  }

  function section(title, hint) {
    const wrap = el("section", "spx-section");
    const head = el("div", "spx-section-head");
    head.append(el("h3", "spx-section-title", title));
    if (hint) head.append(el("div", "spx-section-hint", hint));
    wrap.append(head);
    return wrap;
  }

  function renderTarget() {
    const preview = state.preview;
    const wrap = section("Project folder");
    const path = el("div", "spx-path", preview.projectRoot);
    path.title = preview.projectRoot;
    const row = el("div", "spx-row");
    row.append(path);
    const change = el("button", "btn ghost tiny", "Change");
    change.type = "button";
    change.addEventListener("click", async () => {
      const picked = await pickFolder(preview.projectRoot);
      if (picked) {
        state.projectRootOverride = picked;
        state.preview = null;
        void loadPreview();
      }
    });
    row.append(change);
    wrap.append(row);
    const sheetCount = (preview.existingDwgs || []).length;
    if (sheetCount) {
      wrap.append(
        el(
          "div",
          "spx-warning",
          `Electrical already has ${sheetCount} drawing${sheetCount === 1 ? "" : "s"}. Files with the same name are left as they are.`
        )
      );
    } else if (!preview.electricalExists) {
      wrap.append(el("div", "spx-note", "There is no Electrical folder yet; it will be created."));
    }
    return wrap;
  }

  function renderNaming() {
    const preview = state.preview;
    const decision = preview.decision || {};
    const wrap = section("Sheet naming");
    const options = el("div", "spx-styles");
    options.setAttribute("role", "radiogroup");
    options.setAttribute("aria-label", "Sheet naming style");
    const powerSheet = { major: 1, minor: 0, rest: " Power" };
    (preview.styles || []).forEach((style) => {
      const card = el("label", "spx-style");
      card.classList.toggle("is-selected", style.id === state.style);
      const input = el("input");
      input.type = "radio";
      input.name = "startProjectStyle";
      input.value = style.id;
      input.checked = style.id === state.style;
      input.addEventListener("change", () => {
        state.style = style.id;
        state.styleTouched = true;
        render();
      });
      const top = el("div", "spx-style-top");
      top.append(el("span", "spx-style-id", style.label));
      if (style.id === decision.style) {
        const badge = el("span", "spx-badge", "Recommended");
        top.append(badge);
      }
      card.append(input, top, el("div", "spx-style-example", sheetTargetName(powerSheet, style.id)));
      card.title = style.description || "";
      options.append(card);
    });
    wrap.append(options);

    const why = el("div", "spx-decision");
    const engine = decision.engine === "local" ? "Local rules" : decision.engine || "Local rules";
    const confidence = Number(decision.confidence || 0);
    const head = el("div", "spx-decision-head");
    head.append(el("span", "spx-engine", engine));
    if (confidence > 0) head.append(el("span", "spx-confidence", `${Math.round(confidence * 100)}% confident`));
    why.append(head);
    const reasons = el("ul", "spx-reasons");
    (decision.reasons || []).forEach((reason) => reasons.append(el("li", "", reason)));
    if (decision.engine !== "local" && decision.localStyle && decision.localStyle !== decision.style) {
      reasons.append(el("li", "", `Local rules alone would pick ${decision.localStyle}.`));
    }
    why.append(reasons);
    if (decision.fallbackReason) why.append(el("div", "spx-muted", decision.fallbackReason));

    const history = preview.evidence?.history || [];
    if (history.length) {
      const details = el("details", "spx-history");
      details.append(el("summary", "", `Past projects checked (${history.length})`));
      const list = el("ul", "spx-history-list");
      history.forEach((item) => {
        const li = el("li");
        const tags = [item.sameClient ? "client" : "", item.sameArchitect ? "architect" : ""].filter(Boolean).join(" + ");
        li.append(
          el("span", "spx-history-style", item.style),
          el("span", "spx-history-name", `${item.id} ${item.name}`),
          el("span", "spx-muted", tags)
        );
        li.title = (item.sheetNames || []).join("\n");
        list.append(li);
      });
      details.append(list);
      why.append(details);
    }
    wrap.append(why);
    return wrap;
  }

  function renderTemplateSet() {
    const preview = state.preview;
    const sets = preview.templateSets || [];
    const wrap = section("Template set");
    const select = el("select", "spx-select");
    select.setAttribute("aria-label", "Template set");
    sets.forEach((item) => {
      const option = el(
        "option",
        "",
        `${item.label} (${item.sheets.length} sheet${item.sheets.length === 1 ? "" : "s"})` +
          (item.id === preview.recommendedTemplateSet ? " · recommended" : "")
      );
      option.value = item.id;
      option.selected = item.id === state.templateSetId;
      select.append(option);
    });
    select.addEventListener("change", () => {
      state.templateSetId = select.value;
      resetSheetSelection();
      render();
    });
    wrap.append(select);
    return wrap;
  }

  async function openFloorPicker() {
    const selection = state.backgroundSelection;
    const id = selection.floorPlanId;
    if (!id) return;
    const dialog = el("dialog", "spx-dialog spx-picker");
    dialog.setAttribute("aria-label", "Floor area");
    const title = el("strong", "spx-title", "Choose floor area");
    const help = el("div", "spx-note", "Reading visible model geometry in AutoCAD...");
    const view = el("div", "spx-map");
    const foot = el("div", "spx-controls");
    const action = (label, fn, primary = false) => {
      const button = el("button", primary ? "btn btn-primary" : "btn", label);
      button.type = "button";
      button.onclick = fn;
      return button;
    };
    const close = () => dialog.close();
    const commit = crop => {
      if (selection === state.backgroundSelection && selection.floorPlanId === id) {
        if (crop) selection.floorCrop = crop;
        else delete selection.floorCrop;
        render();
      }
      close();
    };
    foot.append(action("Automatic", () => commit(null)), action("Cancel", close));
    dialog.append(title, help, view, foot);
    document.body.append(dialog);
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    dialog.showModal();
    try {
      const data = await api().preview_floor_regions(state.preview.projectRoot, id);
      if (!dialog.open) return;
      if (data?.status !== "success") throw new Error(data?.message || "Preview unavailable.");
      title.textContent = data.name;
      help.textContent = "Select a numbered area or drag a new rectangle. Scroll to zoom. Blocks and curves use simplified outlines." +
        (data.limited ? " Large drawing preview is partial." : "");
      if (data.backgroundStyle) {
        const style = data.backgroundStyle;
        help.textContent += " Saved DWG uses green linework (ACI 3) and gray hatches (ACI 9). " +
          style.frozen.length + " annotation layers frozen.";
        help.title = style.frozen.join(", ");
      }
      const canvas = el("canvas");
      const ctx = canvas.getContext("2d");
      canvas.setAttribute("aria-label", "Floor drawing preview");
      const list = el("div", "spx-areas");
      view.append(canvas, list);
      let box = selection.floorCrop?.digest === data.digest ? selection.floorCrop.box : null;
      const choices = data.candidates;
      if (!box) box = choices[0]?.box;
      let start, origin, scale, width, height, focus;
      const extent = { MinX: Infinity, MinY: Infinity, MaxX: -Infinity, MaxY: -Infinity };
      function include(x, y) {
        extent.MinX = Math.min(extent.MinX, x); extent.MaxX = Math.max(extent.MaxX, x);
        extent.MinY = Math.min(extent.MinY, y); extent.MaxY = Math.max(extent.MaxY, y);
      }
      for (const [x,y,u,v] of data.lines) { include(x,y); include(u,v); }
      for (const {box:b} of choices) { include(b.MinX,b.MinY); include(b.MaxX,b.MaxY); }
      const use = action("Use area", () => commit({sourceId:id, digest:data.digest, box}), true);
      const zoom = action("Fit selection", () => fit(box));
      zoom.classList.add("is-spacer");
      foot.prepend(action("Show all", () => fit(extent)), zoom);
      foot.append(use);
      const buttons = choices.map(({label,box:b}, i) => {
        const button = action((i+1) + "  " + label, () => { box = b; fit(b); });
        list.append(button);
        return button;
      });
      function fit(b) {
        focus = b;
        width = canvas.clientWidth; height = canvas.clientHeight;
        const ratio = window.devicePixelRatio || 1;
        canvas.width = width * ratio; canvas.height = height * ratio;
        ctx.setTransform(ratio,0,0,ratio,0,0);
        scale = .88 * Math.min(width/Math.max(1,b.MaxX-b.MinX), height/Math.max(1,b.MaxY-b.MinY));
        origin = [width/2 - (b.MinX+b.MaxX)*scale/2, height/2 + (b.MinY+b.MaxY)*scale/2];
        draw();
      }
      const px = x => origin[0]+x*scale;
      const py = y => origin[1]-y*scale;
      function draw() {
        ctx.clearRect(0,0,width,height);
        ctx.beginPath();
        for (const [x,y,u,v] of data.lines) { ctx.moveTo(px(x),py(y)); ctx.lineTo(px(u),py(v)); }
        ctx.strokeStyle = "#516877"; ctx.lineWidth = .85; ctx.stroke();
        function outline(b,active,i) {
          const x=px(b.MinX), y=py(b.MaxY), w=(b.MaxX-b.MinX)*scale, h=(b.MaxY-b.MinY)*scale;
          ctx.strokeStyle = active ? "#007b66" : "#6288ad";
          ctx.lineWidth = active ? 2.5 : 1;
          ctx.strokeRect(x,y,w,h);
          if (active) { ctx.fillStyle = "#00857018"; ctx.fillRect(x,y,w,h); }
          if (i >= 0) {
            ctx.fillStyle = ctx.strokeStyle; ctx.fillRect(x,y,22,18);
            ctx.fillStyle = "white"; ctx.font = "bold 12px sans-serif"; ctx.fillText(String(i+1),x+4,y+13);
          }
        }
        choices.forEach(({box:b},i) => {
          buttons[i].setAttribute("aria-pressed", String(b===box));
          if (b!==box) outline(b,false,i);
        });
        if (box) outline(box,true,choices.findIndex(c=>c.box===box));
        zoom.disabled = use.disabled = !box || Math.min(box.MaxX-box.MinX,box.MaxY-box.MinY)<1;
      }
      const point = e => {
        const r=canvas.getBoundingClientRect();
        return [(e.clientX-r.left-origin[0])/scale,(origin[1]-e.clientY+r.top)/scale];
      };
      canvas.onwheel = e => {
        e.preventDefault();
        const [x,y]=point(e), dx=px(x), dy=py(y);
        scale = Math.max(1e-9, Math.min(1e4,scale*(e.deltaY<0?1.25:.8)));
        origin = [dx-x*scale,dy+y*scale]; draw();
      };
      canvas.onpointerdown = e => {
        if (e.button!==0) return;
        start=point(e); canvas.setPointerCapture(e.pointerId);
      };
      canvas.onpointermove = e => {
        if (!start) return;
        const [x,y]=point(e), [a,b]=start;
        if (Math.abs(x-a)*scale<4 || Math.abs(y-b)*scale<4) return;
        box={MinX:Math.min(a,x),MinY:Math.min(b,y),MaxX:Math.max(a,x),MaxY:Math.max(b,y)};
        draw();
      };
      canvas.onpointerup = e => {
        if (!start) return;
        const [x,y]=point(e);
        if (Math.hypot(x-start[0],y-start[1])*scale<5) {
          const area = b => (b.MaxX-b.MinX)*(b.MaxY-b.MinY);
          const hit = choices.filter(({box:b}) => x>=b.MinX && x<=b.MaxX && y>=b.MinY && y<=b.MaxY)
            .sort((a,b) => area(a.box)-area(b.box))[0];
          if (hit) box=hit.box;
        }
        start=null; draw();
      };
      canvas.onpointercancel = () => { start=null; };
      fit(extent);
      const resize = new ResizeObserver(() => fit(focus));
      resize.observe(canvas);
      dialog.addEventListener("close", () => resize.disconnect(), {once:true});
    } catch (error) {
      help.textContent = error.message || "Could not preview this drawing.";
    }
  }

  function renderCadBackgrounds() {
    const bg = state.preview?.cadBackgrounds || {};
    const candidates = Array.isArray(bg.candidates) ? bg.candidates : [];
    const wrap = section(
      "Autonomous CAD background setup",
      "Attaches Arch Xrefs, creates matched viewports, and aligns sheet titles & view title bars."
    );

    if (!bg.hasCoreConsole) {
      wrap.append(el("div", "spx-note", "AutoCAD Core Console (accoreconsole.exe) was not found. Configure AutoCAD path in Settings to enable autonomous setup."));
      return wrap;
    }

    if (!candidates.length) {
      wrap.append(el("div", "spx-note", "No architectural DWGs found. Choose Auto to use a prior border, architectural PDF or selected size."));
    }

    const toggleRow = el("label", "spx-check");
    const toggle = el("input");
    toggle.type = "checkbox";
    toggle.checked = state.autoSetupBackgrounds;
    toggle.addEventListener("change", () => {
      state.autoSetupBackgrounds = toggle.checked;
      render();
    });
    toggleRow.append(toggle, el("span", "", `Configure backgrounds from Arch/ (${candidates.length} DWG${candidates.length === 1 ? "" : "s"} found)`));
    wrap.append(toggleRow);

    if (!state.autoSetupBackgrounds) {
      return wrap;
    }

    const grid = el("div", "spx-bg-grid");
    const fields = [
      { key: "titleblockId", label: "Architect Titleblock → Xrefs\\x-TB.dwg", emptyLabel: "(Keep template / existing x-TB.dwg)" },
      { key: "floorPlanId", label: "Floor Plan → E-1 Power & E-3 HVAC", emptyLabel: "(None)" },
      { key: "rcpId", label: "Reflected Ceiling Plan → E-2 Lighting", emptyLabel: "(Fallback to Floor Plan / None)" },
      { key: "sitePlanId", label: "Site Plan (optional)", emptyLabel: "(None)" },
    ];

    fields.forEach(({ key, label, emptyLabel }) => {
      const row = el("div", "spx-bg-row");
      row.append(el("label", "spx-source-label", label));
      const sel = el("select", "spx-select");
      sel.setAttribute("aria-label", label);
      const emptyOpt = el("option", "", emptyLabel);
      emptyOpt.value = "";
      sel.append(emptyOpt);
      if (key === "titleblockId") {
        const auto = el("option", "", "Auto - current DWG, prior architect titleblock, then temporary border");
        auto.value = "auto";
        auto.selected = state.backgroundSelection[key] === "auto";
        sel.append(auto);
      }
      candidates.forEach((cand) => {
        const opt = el("option", "", cand.label);
        opt.value = cand.id;
        opt.selected = state.backgroundSelection[key] === cand.id;
        sel.append(opt);
      });
      sel.addEventListener("change", () => {
        state.backgroundSelection[key] = sel.value;
        if (key === "floorPlanId" || key === "rcpId") {
          const active = (state.backgroundSelection.zones || []).filter(z => z.enabled !== false);
          if (active.length === 1) active[0][key] = sel.value;
        }
        if (key === "floorPlanId") {
          delete state.backgroundSelection.floorCrop;
          render();
        }
      });
      row.append(sel);
      if (key === "floorPlanId" && state.backgroundSelection.floorPlanId) {
        const button = el("button", "btn", state.backgroundSelection.floorCrop ?
          "Edit selected floor area" : "Preview or select floor area");
        button.type = "button";
        button.onclick = openFloorPicker;
        row.append(button);
      }
      grid.append(row);
    });

    const sizeRow = el("label", "spx-bg-row");
    sizeRow.append(el("span", "spx-source-label", "Architect titleblock size"));
    const size = el("select", "spx-select");
    for (const value of ["", "22x34", "24x36", "30x42", "36x48"]) {
      const opt = el("option", "", value ? value.replace("x", " × ") : "Detect from border");
      opt.value = value;
      opt.selected = state.backgroundSelection.titleblockSize === value;
      size.append(opt);
    }
    size.addEventListener("change", () => { state.backgroundSelection.titleblockSize = size.value; });
    sizeRow.append(size);
    grid.append(sizeRow);
    wrap.append(grid);

    const allZones = Array.isArray(state.backgroundSelection.zones) ? state.backgroundSelection.zones : [];
    if (allZones.length >= 2) {
      const zoneBox = el("div", "spx-zone-list");
      zoneBox.append(el("div", "spx-source-label", `Detected floors / buildings (${allZones.length}) — creates per-level Power/Lighting sheets:`));
      allZones.forEach((zone) => {
        const zRow = el("label", "spx-check");
        const zChk = el("input");
        zChk.type = "checkbox";
        zChk.checked = zone.enabled !== false;
        zChk.addEventListener("change", () => {
          zone.enabled = zChk.checked;
          const active = allZones.filter(z => z.enabled !== false);
          if (active.length) {
            const selection = state.backgroundSelection;
            if (selection.floorPlanId !== active[0].floorPlanId) delete selection.floorCrop;
            selection.floorPlanId = active[0].floorPlanId;
            selection.rcpId = active[0].rcpId || "";
          }
          render();
        });
        const summary = [zone.floorPlanLabel ? `Plan: ${zone.floorPlanLabel.split("\\").pop()}` : "", zone.rcpLabel ? `RCP: ${zone.rcpLabel.split("\\").pop()}` : ""].filter(Boolean).join(" · ");
        zRow.append(zChk, el("span", "", `${zone.label} — ${summary}`));
        zoneBox.append(zRow);
      });
      wrap.append(zoneBox);
    }

    wrap.append(el("div", "spx-note", "Auto reuses a completed same-architect titleblock and updates project fields when the current DWGs lack a border. Review reused graphics before issue. Temporary borders are the last resort."));
    return wrap;
  }

  function renderPlan() {
    const wrap = section("Will create", "Untick a sheet to leave it out. Nothing is overwritten.");
    const list = el("ul", "spx-plan");
    const kindLabels = { folder: "Folder", sheet: "Sheet", titleblock: "Titleblock", panels: "Panels" };
    buildPlan().forEach((item) => {
      const li = el("li", "spx-plan-item");
      const excluded = item.sourceName && state.excludedSources.has(lower(item.sourceName));
      li.classList.toggle("is-existing", item.exists);
      li.classList.toggle("is-excluded", Boolean(excluded));
      if (item.kind === "sheet") {
        const check = el("input");
        check.type = "checkbox";
        check.checked = !excluded;
        check.disabled = item.exists;
        check.setAttribute("aria-label", `Copy ${item.label}`);
        check.addEventListener("change", () => {
          if (check.checked) state.excludedSources.delete(lower(item.sourceName));
          else state.excludedSources.add(lower(item.sourceName));
          render();
        });
        li.append(check);
      } else {
        li.append(el("span", "spx-plan-spacer"));
      }
      li.append(el("span", `spx-kind spx-kind-${item.kind}`, kindLabels[item.kind] || item.kind));
      li.append(el("span", "spx-plan-label", item.label));
      if (item.exists) li.append(el("span", "spx-plan-state", "exists · skipped"));
      else if (item.kind === "sheet" && item.sourceName !== item.label) {
        const from = el("span", "spx-plan-state", `from ${item.sourceName}`);
        li.append(from);
      }
      if (item.kind === "folder") {
        const remove = el("button", "spx-remove", "×");
        remove.type = "button";
        remove.title = `Don't create ${item.label}`;
        remove.setAttribute("aria-label", `Don't create ${item.label}`);
        remove.addEventListener("click", () => {
          state.folders = state.folders.filter((name) => name !== item.label);
          render();
        });
        li.append(remove);
      }
      list.append(li);
    });
    wrap.append(list);

    const addRow = el("form", "spx-add-folder");
    const input = el("input", "spx-input");
    input.placeholder = "Add a folder, e.g. Photometrics";
    input.setAttribute("aria-label", "New folder name");
    const add = el("button", "btn ghost tiny", "Add folder");
    add.type = "submit";
    addRow.append(input, add);
    addRow.addEventListener("submit", (event) => {
      event.preventDefault();
      const name = input.value.replace(/[<>:"/\\|?*]+/g, " ").trim();
      if (name && !state.folders.some((existing) => lower(existing) === lower(name))) {
        state.folders.push(name);
        render();
      }
    });
    wrap.append(addRow);
    return wrap;
  }

  function renderSources() {
    const preview = state.preview;
    const wrap = section("Sources");

    const tplRow = el("div", "spx-source");
    tplRow.append(el("div", "spx-source-label", "CAD Template"));
    const tplPath = el("div", "spx-path", state.templateFolder);
    tplPath.title = state.templateFolder;
    const tplChange = el("button", "btn ghost tiny", "Change");
    tplChange.type = "button";
    tplChange.addEventListener("click", async () => {
      const picked = await pickFolder(state.templateFolder);
      if (picked) {
        state.templateFolder = picked;
        if (!state.preview?.panelsWorkbookExists) state.panelsWorkbook = "";
        state.excludedSources.clear();
        await savePrefs({ templateFolder: picked });
        void loadPreview();
      }
    });
    tplRow.append(tplPath, tplChange);
    wrap.append(tplRow);

    const tbRow = el("label", "spx-check");
    const tbInput = el("input");
    tbInput.type = "checkbox";
    tbInput.checked = state.includeTitleblock;
    tbInput.disabled = !(preview.titleblocks || []).length;
    tbInput.addEventListener("change", () => {
      state.includeTitleblock = tbInput.checked;
      render();
    });
    tbRow.append(
      tbInput,
      el(
        "span",
        "",
        (preview.titleblocks || []).length
          ? `Copy ${preview.titleblocks.join(", ")} into Xrefs`
          : "No x-TB.dwg titleblock in the template folder"
      )
    );
    if (!currentSet()?.preserve) wrap.append(tbRow);

    const xlsRow = el("div", "spx-source");
    xlsRow.append(el("div", "spx-source-label", "Panels workbook"));
    const xlsPath = el("div", "spx-path", state.panelsWorkbook || "Not copied");
    xlsPath.title = state.panelsWorkbook;
    xlsPath.classList.toggle("is-empty", !state.panelsWorkbook);
    const xlsChange = el("button", "btn ghost tiny", state.panelsWorkbook ? "Change" : "Choose");
    xlsChange.type = "button";
    xlsChange.addEventListener("click", async () => {
      const picked = await pickWorkbook();
      if (picked) {
        state.panelsWorkbook = picked;
        render();
      }
    });
    xlsRow.append(xlsPath, xlsChange);
    if (state.panelsWorkbook) {
      const skip = el("button", "btn ghost tiny", "Don't copy");
      skip.type = "button";
      skip.addEventListener("click", () => {
        state.panelsWorkbook = "";
        render();
      });
      xlsRow.append(skip);
    }
    wrap.append(xlsRow);
    if (!state.panelsWorkbook && preview.panelsWorkbook && !preview.panelsWorkbookExists) {
      wrap.append(
        el(
          "div",
          "spx-warning",
          `Default Panels workbook not found (${preview.panelsWorkbook}); skipped automatically. Click Choose to select one.`
        )
      );
    } else if (state.panelsWorkbook && state.panelsWorkbook === preview.panelsWorkbook && !preview.panelsWorkbookExists) {
      wrap.append(el("div", "spx-warning", "The Panels workbook was not found at this path."));
    }

    const aiRow = el("label", "spx-check");
    const aiInput = el("input");
    aiInput.type = "checkbox";
    aiInput.checked = getPrefs().useAi !== false;
    aiInput.addEventListener("change", async () => {
      await savePrefs({ useAi: aiInput.checked });
      void loadPreview();
    });
    aiRow.append(aiInput, el("span", "", "Check the naming with AI (sends file names only)"));
    wrap.append(aiRow);
    return wrap;
  }

  function updateFooter() {
    const plan = buildPlan();
    const toWrite = plan.filter(
      (item) => !item.exists && !(item.sourceName && state.excludedSources.has(lower(item.sourceName)))
    );
    const skipped = plan.filter((item) => item.exists).length;
    const note = byId("startProjectFooterNote");
    note.textContent =
      `${toWrite.length} item${toWrite.length === 1 ? "" : "s"} to create` +
      (skipped ? ` · ${skipped} already there` : "") +
      ` · into ${state.preview.electricalFolder}`;
    byId("startProjectRunBtn").disabled = state.loading || toWrite.length === 0 ||
      (currentSet()?.preserve && !currentSet().sheets.length);
  }

  // ------------------------------------------------------------ run

  async function runSetup() {
    const preview = state.preview;
    if (!preview || state.loading) return;
    const account = currentSet()?.preserve ? currentSet() : null;
    const request = {
      projectRoot: preview.projectRoot,
      projectId: preview.projectId,
      projectName: preview.projectName,
      style: account ? "E0.0" : state.style,
      accountSource: account?.folder,
      fullBranch: Boolean(state.fullBranch),
      branchOptions: state.branchOptions,
      branchPower: state.cleanPower ? preview.branchPower : null,
      accountFiles: account?.sheets.map((sheet) => sheet.fileName),
      templateSetId: state.templateSetId,
      templateFolder: state.templateFolder,
      panelsWorkbook: state.panelsWorkbook,
      folders: state.folders,
      includeTitleblock: !account && state.includeTitleblock,
      excludedSources: [...state.excludedSources],
      autoSetupBackgrounds: !account && state.autoSetupBackgrounds,
      backgroundSelection: !account && state.autoSetupBackgrounds ? { ...state.backgroundSelection } : null,
    };
    const defaultFolder =
      Boolean(preview.defaultTemplateFolder) &&
      lower(preview.defaultTemplateFolder) === lower(state.templateFolder);
    await savePrefs({
      lastStyle: state.style,
      folders: [...state.folders],
      // "Don't copy" applies to this project only; the workbook path is remembered when set.
      ...(state.panelsWorkbook ? { panelsWorkbook: state.panelsWorkbook } : {}),
      ...(defaultFolder ? {} : { templateFolder: state.templateFolder }),
    });
    closeDialog();

    const useActivity = typeof beginActivity === "function";
    const activityId = useActivity
      ? beginActivity({
          toolId: "toolStartProject",
          projectName: preview.projectName,
          message: "Creating folders and copying templates...",
          progress: 15,
          canCancel: false,
          rerunLaunchContext: state.context,
          rerunDefaultPath: preview.projectRoot,
        })
      : "";
    try {
      if (
        useActivity &&
        typeof waitForToolTurn === "function" &&
        !(await waitForToolTurn(activityId, "toolStartProject", state.context, [preview.projectRoot]))
      ) {
        return;
      }
      const result = await api().run_project_setup(request, activityId || null);
      if (result?.status !== "success" && result?.status !== "partial") {
        throw new Error(result?.message || "Start Project failed.");
      }
      if (useActivity) {
        completeActivity(activityId, {
          status: result.status === "partial" ? ACTIVITY_STATUS.WARNING : ACTIVITY_STATUS.SUCCESS,
          message: result.message,
          openFolderPath: result.electricalFolder || preview.projectRoot,
          rerunDefaultPath: preview.projectRoot,
        });
      } else {
        notify(result.message);
      }
    } catch (error) {
      if (useActivity) failActivity(activityId, { message: error?.message || "Start Project failed." });
      else notify(error?.message || "Start Project failed.");
    }
  }

  // ------------------------------------------------------------ open

  // Only Electrical CAD templates exist, so Start Project is Electrical-only.
  function getStartProjectBlockedMessage() {
    const discipline = typeof getActiveDiscipline === "function" ? String(getActiveDiscipline() || "") : "";
    if (!discipline || discipline === "Electrical") return "";
    return `Start Project only sets up Electrical drawings. There are no ${discipline} CAD templates yet. Switch to Electrical (E) in the header to use it.`;
  }

  function openStartProject(launchContext = null) {
    const blocked = getStartProjectBlockedMessage();
    if (blocked) {
      if (typeof toast === "function") toast(blocked, 6000);
      return;
    }
    const context =
      launchContext || (typeof resolveCadLaunchContextForTool === "function" ? resolveCadLaunchContextForTool() : null);
    state.context = context;
    state.projectRootOverride = "";
    state.preview = null;
    state.style = "";
    state.styleTouched = false;
    state.templateSetId = "";
    state.excludedSources = new Set();
    state.includeTitleblock = true;
    state.autoSetupBackgrounds = false;
    state.backgroundSelection = { titleblockId: "", floorPlanId: "", rcpId: "", sitePlanId: "" };
    state.templateFolder = getPrefs().templateFolder || "";
    const dialog = ensureDialog();
    byId("startProjectSubtitle").textContent = String(context?.projectName || "").trim();
    byId("startProjectFooterNote").textContent = "";
    if (!dialog.open) dialog.showModal();

    if (!getContextRoot()) {
      showLoading("Choose the project folder...");
      void pickFolder(null).then((path) => {
        if (!path) {
          closeDialog();
          return;
        }
        state.projectRootOverride = path;
        void loadPreview();
      });
      return;
    }
    void loadPreview();
  }

  function bindCard() {
    const card = byId("toolStartProject");
    if (!card || card.dataset.startProjectBound === "true") return;
    card.dataset.startProjectBound = "true";
    const handler = (event) => {
      if (event?.target?.closest?.(".tool-card-settings")) return;
      openStartProject();
    };
    card.addEventListener("click", handler);
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        handler(event);
      }
    });
  }

  function initialize() {
    bindCard();
    window.openStartProject = openStartProject;
    window.updateStartProjectLoading = updateLoading;
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialize, { once: true });
  } else {
    initialize();
  }
})();
