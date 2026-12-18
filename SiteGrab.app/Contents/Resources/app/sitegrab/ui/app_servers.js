const DEFAULT_SERVER_TEMPLATE = "files";
let serverTemplates = {};
let serverReady = false;
let serverItems = [];
let siteProfileChoices = [];
let settingsSite = null;
let appliedTemplateId = "";
let lastLikely = "";
let lastLiveCopy = null;
let aiProposal = null;

function showServerMessage(text, error) {
  const el = $("server-message");
  el.textContent = text || "";
  el.style.color = error ? "var(--err)" : "";
}

function showCheckResult(text, error) {
  const el = $("server-check-result");
  el.textContent = text || "";
  el.style.color = error ? "var(--err)" : "";
}

function showLiveOffer(yes) {
  $("server-live-offer").classList.toggle("hidden", !yes);
  if (!yes) {
    $("server-live-message").textContent = "";
    $("server-live-message").style.color = "";
    $("server-live-actions").classList.add("hidden");
    lastLiveCopy = null;
  }
}

async function saveLiveCopy(target, cookies) {
  const url = String(target || "").trim();
  if (!url) {
    showServerMessage("Enter the live address first.", true);
    return;
  }
  $("server-save-live").disabled = true;
  const offerVisible = !$("server-live-offer").classList.contains("hidden");
  $("server-live-message").textContent = "Saving what you see now in Chrome…";
  $("server-live-message").style.color = "";
  $("server-live-actions").classList.add("hidden");
  showServerMessage("Saving what you see now in Chrome…");
  try {
    const data = await api("/api/servers/save-live", {
      target: url, cookies: String(cookies || "").trim(),
    });
    lastLiveCopy = data;
    const summary = "Saved a read-only copy in " + data.site_dir
      + ". Links and forms do not work."
      + (data.errors ? " Some files did not save." : "");
    $("server-live-message").textContent = summary;
    $("server-live-message").style.color = "";
    $("server-live-actions").classList.remove("hidden");
    showServerMessage(offerVisible ? "" : summary);
    loadRecent();
  } catch (err) {
    $("server-live-message").textContent = err.message;
    $("server-live-message").style.color = "var(--err)";
    showServerMessage(offerVisible ? "" : err.message, true);
  }
  $("server-save-live").disabled = false;
}

function showServerField(id, yes) {
  $(id).classList.toggle("hidden", !yes);
}

function updateServerFields() {
  const mode = $("server-mode").value;
  const viewer = mode === "files" || mode === "relay";
  showServerField("server-folder-row", mode !== "open");
  showServerField("server-port-row", mode !== "open");
  showServerField("server-start-row", viewer || mode === "code");
  showServerField("server-starter", mode === "code");
  showServerField("server-target-row", mode === "relay" || mode === "open");
  showServerField("server-cookies-row", mode === "relay" || mode === "open");
  $("server-cookies-row").title = mode === "open"
    ? "Optional. Used by Save what I see now." : "";
  showServerField("server-command-row", mode === "command");
  showServerField("server-spa-row", viewer);
  showServerField("server-readonly-row", viewer);
  showServerField("server-code-note", mode === "code");
  $("server-folder-label").firstChild.nodeValue =
    mode === "command" ? "Folder to run in" : "Folder to serve";
  $("server-start-row").firstChild.nodeValue =
    mode === "code" ? "Python file" : "Start file";
  $("server-start").placeholder = mode === "code" ? "server.py" : "index.html";
  $("server-target-row").title = mode === "relay"
    ? "Optional. Empty uses the saved site's own address." : "";
  if (settingsSite) showSiteConnection(settingsSite, mode);
}

function applyTemplate(id, keepFolderAndName) {
  const template = serverTemplates[id];
  if (!template) return;
  const folder = $("server-folder").value;
  const name = $("server-name").value.trim();
  const cookiesValue = $("server-cookies").value.trim();
  const editingFile = $("server-file").value;
  const previous = serverTemplates[appliedTemplateId];
  const autoName = !name || (previous && name === previous.title);
  const f = template.fields || {};
  $("server-template").value = id;
  $("server-mode").value = template.mode;
  $("server-file").value = editingFile;
  $("server-name").value = (keepFolderAndName && !autoName)
    ? name : (template.title || "");
  $("server-folder").value = keepFolderAndName ? folder : "";
  $("server-port").value = f.port !== undefined ? f.port : "0";
  $("server-start").value = f.start || "";
  $("server-spa").checked = f.spa === "yes";
  $("server-readonly").checked = f.read_only === "yes";
  $("server-target").value = f.target || "";
  const allowsCookies = template.mode === "relay" || template.mode === "open";
  $("server-cookies").value = (keepFolderAndName && allowsCookies && cookiesValue)
    ? cookiesValue : (allowsCookies ? (f.cookies || "") : "");
  $("server-command").value = f.command || "";
  $("server-template-desc").textContent = template.description || "";
  appliedTemplateId = id;
  if (editingFile) {
    $("server-save").textContent = "Save changes";
    $("server-cancel").classList.remove("hidden");
  } else {
    $("server-save").textContent = "Add server";
    $("server-cancel").classList.add("hidden");
  }
  aiProposal = null;
  $("ai-apply").disabled = true;
  updateServerFields();
}

function markLikely(id) {
  lastLikely = id || "";
  for (const option of $("server-template").options) {
    const template = serverTemplates[option.value];
    const title = template ? template.title : option.value;
    option.textContent = title + (option.value === lastLikely ? " — Likely" : "");
  }
}

function serverFields() {
  return {
    file: $("server-file").value,
    name: $("server-name").value,
    template: $("server-template").value,
    mode: $("server-mode").value,
    folder: $("server-folder").value,
    port: $("server-port").value,
    start: $("server-start").value,
    spa: $("server-spa").checked ? "yes" : "no",
    read_only: $("server-readonly").checked ? "yes" : "no",
    cookies: $("server-cookies").value,
    target: $("server-target").value,
    command: $("server-command").value
  };
}

function resetServerForm() {
  clearSiteSettings();
  $("server-file").value = "";
  $("server-save").textContent = "Add server";
  $("server-cancel").classList.add("hidden");
  $("server-advanced").open = false;
  const defaultTemplate = serverTemplates[DEFAULT_SERVER_TEMPLATE]
    ? DEFAULT_SERVER_TEMPLATE : ($("server-template").value || DEFAULT_SERVER_TEMPLATE);
  $("server-template").value = defaultTemplate;
  applyTemplate(defaultTemplate, false);
  showCheckResult("");
  showLiveOffer(false);
  showServerMessage("");
}

function editServer(item, keepSite) {
  if (!keepSite) clearSiteSettings();
  let templateId = item.template;
  if (!serverTemplates[templateId]) {
    templateId = Object.keys(serverTemplates).find(
      (key) => serverTemplates[key].mode === item.mode) || "files";
  }
  $("server-file").value = item.file || "";
  $("server-template").value = templateId;
  appliedTemplateId = templateId;
  $("server-mode").value = item.mode || (serverTemplates[templateId] || {}).mode || "files";
  $("server-name").value = item.name || "";
  $("server-folder").value = item.folder || "";
  $("server-port").value = item.profile_port !== undefined ? item.profile_port : (item.port || 0);
  $("server-start").value = item.start || "";
  $("server-spa").checked = item.spa === true;
  $("server-readonly").checked = item.read_only === true;
  $("server-target").value = item.target || "";
  $("server-cookies").value = item.cookies || "";
  $("server-command").value = item.command || "";
  $("server-template-desc").textContent =
    (serverTemplates[templateId] || {}).description || "";
  $("server-save").textContent = "Save changes";
  $("server-cancel").classList.remove("hidden");
  const profilePort = item.profile_port !== undefined
    ? item.profile_port : (item.port || 0);
  const simple = templateId === "files"
    && (item.mode || (serverTemplates[templateId] || {}).mode || "files") === "files"
    && Number(profilePort) === 0 && !item.cookies && !item.command
    && !item.target && !item.spa && !item.read_only;
  $("server-advanced").open = !simple;
  updateServerFields();
  showLiveOffer(item.mode === "open");
  $("server-name").focus();
  const running = !!(serverItems || []).find(
    (entry) => entry.file === (item.file || "") && entry.running);
  showServerMessage("Editing " + (item.name || item.file) + "."
    + (running ? " This server is running on this Mac. Stop it and start it again after you save changes." : ""));
}

async function saveServer() {
  $("server-save").disabled = true;
  const payload = serverFields();
  if (settingsSite) payload.site = settingsSite.name;
  const wasRunning = !!payload.file && (serverItems || []).some(
    (entry) => entry.file === payload.file && entry.running);
  const restartNote = wasRunning
    ? " Stop it and start it again to use the new settings." : "";
  try {
    const data = await api("/api/servers/save", payload);
    const saved = data.saved || {};
    renderServers(data);
    $("server-file").value = "";
    $("server-save").textContent = "Add server";
    $("server-cancel").classList.add("hidden");
    const savedSite = data.site || {};
    if (settingsSite) {
      settingsSite.server_file = savedSite.server_file || "";
      settingsSite.server_name = savedSite.server_name || "";
      if (savedSite.linked && savedSite.start) settingsSite.start = savedSite.start;
      applySiteConnectionInfo(settingsSite, savedSite);
      showSiteConnection(settingsSite, $("server-mode").value);
      if (typeof populateStartChoices === "function") populateStartChoices(settingsSite);
      if (savedSite.linked) {
        setSiteSettingsNote(settingsSite);
        populateSiteChoices(settingsSite, siteProfilesFor(settingsSite),
          settingsSite.server_file);
        showServerMessage("Saved " + (saved.name || "server")
          + ". Open for saved site \u201c" + settingsSite.name
          + "\u201d uses this server." + restartNote);
      } else {
        showServerMessage("Saved " + (saved.name || "server")
          + ". Its folder is not this saved site's folder, so Open for \u201c"
          + settingsSite.name + "\u201d still uses the previous setup." + restartNote);
      }
      if (typeof refreshSiteStatus === "function") refreshSiteStatus();
      loadRecent();
    } else {
      showServerMessage("Saved " + (saved.name || "server") + "." + restartNote);
      loadRecent();
    }
  } catch (err) {
    showServerMessage(err.message, true);
  }
  $("server-save").disabled = false;
}

async function checkFolder() {
  const folder = $("server-folder").value.trim();
  if (!folder) {
    showCheckResult("Choose a folder first.", true);
    return;
  }
  const editingFile = $("server-file").value;
  $("server-check").disabled = true;
  $("server-save").disabled = true;
  showCheckResult("Checking the folder…");
  if (!editingFile && !settingsSite) showServerMessage("");
  try {
    const data = await api("/api/servers/check", {
      folder: folder, template: $("server-template").value
    });
    if ($("server-folder").value.trim() !== folder) return;
    const template = serverTemplates[data.template];
    if (template) {
      applyTemplate(data.template, true);
      if (!$("server-name").value.trim()) $("server-name").value = template.title;
    }
    if (data.template && data.template !== DEFAULT_SERVER_TEMPLATE) {
      $("server-advanced").open = true;
    }
    $("server-start").value = data.start || "";
    $("server-target").value = data.target || "";
    updateServerFields();
    markLikely(data.template);
    const title = template ? template.title : data.template;
    const live = Array.isArray(data.live_requests) ? data.live_requests : [];
    let checkText = "Hint: likely " + title + ". " + data.reason + " " + (data.network || "");
    if (live.length) {
      checkText += "\nPossible live requests: " + live.slice(0, 4).join("; ") + ".";
    }
    if (data.hint) checkText += "\n" + data.hint;
    showCheckResult(checkText);
    showLiveOffer(!!(data.needs_live || data.template === "live-only"));
    if (data.read_only) $("server-readonly").checked = true;
  } catch (err) {
    showCheckResult(err.message, true);
  } finally {
    $("server-check").disabled = false;
    $("server-save").disabled = false;
  }
}

async function writeStarter() {
  const folder = $("server-folder").value.trim();
  if (!folder) {
    showServerMessage("Choose a folder first.", true);
    return;
  }
  $("server-starter").disabled = true;
  try {
    const data = await api("/api/servers/starter", {folder});
    $("server-start").value = data.start || "server.py";
    if (data.created) {
      const next = $("server-file").value ? "Save changes" : "Add server";
      showServerMessage("Wrote server.py in the folder. Press " + next + ", then Start.");
    } else {
      showServerMessage("server.py is already in the folder. Nothing was changed.");
    }
  } catch (err) {
    showServerMessage(err.message, true);
  }
  $("server-starter").disabled = false;
}

async function startServer(file) {
  showServerMessage("Starting…");
  try {
    const data = await api("/api/servers/start", {file});
    renderServers(data);
    const started = data.server || {};
    if (started.kind === "open") {
      showServerMessage("Opened the live site.");
    } else if (started.warning) {
      showServerMessage("Started. The server is running on this Mac. " + started.warning
        + " Pages that need the live site will not work without it.");
    } else {
      showServerMessage("Started. The server is running on this Mac. Press Open to view it.");
    }
    if (typeof refreshSiteStatus === "function") refreshSiteStatus();
    return data;
  } catch (err) {
    showServerMessage(err.message, true);
    return null;
  }
}

async function stopServer(file) {
  showServerMessage("Stopping…");
  try {
    const data = await api("/api/servers/stop", {file});
    renderServers(data);
    showServerMessage("Stopped.");
    if (typeof refreshSiteStatus === "function") refreshSiteStatus();
    return data;
  } catch (err) {
    showServerMessage(err.message, true);
    return null;
  }
}

async function openServer(file) {
  try {
    await api("/api/servers/open", {file});
  } catch (err) {
    showServerMessage(err.message, true);
  }
}

async function deleteServer(file, name) {
  if (!confirm("Remove " + (name || "this server") + "? The folder is not touched. A running server stops.")) return;
  try {
    const data = await api("/api/servers/delete", {file});
    renderServers(data);
    showServerMessage("Removed.");
    loadRecent();
  } catch (err) {
    showServerMessage(err.message, true);
  }
}

function renderServerList(items) {
  const list = $("servers");
  list.textContent = "";
  if (!items.length) {
    const empty = document.createElement("li");
    empty.className = "small";
    empty.style.color = "var(--muted)";
    empty.textContent = "No local servers yet.";
    list.appendChild(empty);
    return;
  }
  for (const item of items) {
    const row = document.createElement("li");
    const itemLabel = item.name || item.file;
    const main = document.createElement("div");
    main.style.flex = "1";
    main.style.minWidth = "210px";

    const top = document.createElement("div");
    top.className = "row";
    top.style.alignItems = "center";
    top.style.gap = "7px";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = item.name || item.file;
    const template = serverTemplates[item.template];
    const type = document.createElement("span");
    type.className = "badge";
    type.textContent = template ? template.title : (item.mode || "server");
    const state = document.createElement("span");
    state.className = "badge" + (item.running ? " on" : "");
    // /api/servers says "Running on this Mac" or "Stopped" for each server.
    state.textContent = item.status;
    top.append(name, type, state);
    main.appendChild(top);

    const detail = document.createElement("div");
    detail.className = "server-url";
    if (item.error) {
      const error = document.createElement("div");
      error.className = "error-text";
      error.textContent = item.error;
      detail.appendChild(error);
    } else if (item.running && item.url) {
      if (item.kind === "command") {
        detail.textContent = "Port " + item.port + " — connect to 127.0.0.1:" + item.port;
      } else {
        const link = document.createElement("a");
        link.href = item.url;
        link.target = "_blank";
        link.rel = "noopener";
        link.textContent = item.url;
        detail.appendChild(link);
      }
    } else {
      detail.textContent = item.mode === "open"
        ? (item.target || "No live address")
        : (item.folder || "");
    }
    main.appendChild(detail);

    if (item.running && (item.kind === "command" || item.kind === "code") && item.log) {
      const logBox = document.createElement("details");
      logBox.className = "server-log-details";
      const summary = document.createElement("summary");
      summary.textContent = "Advanced";
      const logLabel = document.createElement("div");
      logLabel.className = "small";
      logLabel.style.color = "var(--muted)";
      logLabel.textContent = "Log";
      const pre = document.createElement("pre");
      pre.className = "server-log";
      pre.tabIndex = 0;
      pre.setAttribute("role", "region");
      pre.setAttribute("aria-label", "Server log for " + itemLabel);
      pre.textContent = item.log;
      logBox.append(summary, logLabel, pre);
      main.appendChild(logBox);
    }
    row.appendChild(main);

    const actions = document.createElement("span");
    actions.className = "actions";
    if (item.running) {
      const stop = document.createElement("button");
      stop.className = "ghost small-btn";
      stop.type = "button";
      stop.textContent = "Stop";
      stop.setAttribute("aria-label", "Stop " + itemLabel);
      stop.addEventListener("click", () => stopServer(item.file));
      actions.appendChild(stop);
      if (item.kind !== "command" && item.url) {
        const open = document.createElement("button");
        open.className = "primary small-btn";
        open.type = "button";
        open.textContent = "Open";
        open.setAttribute("aria-label", "Open " + itemLabel);
        open.addEventListener("click", () => openServer(item.file));
        actions.appendChild(open);
      }
    } else {
      const start = document.createElement("button");
      start.className = "primary small-btn";
      start.type = "button";
      start.textContent = item.mode === "open" ? "Open live site" : "Start";
      start.disabled = !!item.error;
      start.setAttribute("aria-label", (item.mode === "open" ? "Open live site " : "Start ") + itemLabel);
      start.addEventListener("click", () => startServer(item.file));
      actions.appendChild(start);
    }
    if (item.mode === "open" && item.target) {
      const saveCopy = document.createElement("button");
      saveCopy.className = "ghost small-btn";
      saveCopy.type = "button";
      saveCopy.textContent = "Save what I see now";
      saveCopy.setAttribute("aria-label", "Save what I see now for " + itemLabel);
      saveCopy.addEventListener("click", () => saveLiveCopy(item.target, item.cookies || ""));
      actions.appendChild(saveCopy);
    }
    const edit = document.createElement("button");
    edit.className = "ghost small-btn";
    edit.type = "button";
    edit.textContent = "Edit";
    edit.setAttribute("aria-label", "Edit " + itemLabel);
    edit.addEventListener("click", () => editServer(item));
    actions.appendChild(edit);
    const remove = document.createElement("button");
    remove.className = "ghost small-btn danger";
    remove.type = "button";
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", "Remove " + itemLabel);
    remove.addEventListener("click", () => deleteServer(item.file, item.name));
    actions.appendChild(remove);
    row.appendChild(actions);
    list.appendChild(row);
  }
}

function renderServers(data) {
  serverTemplates = {};
  (data.templates || []).forEach((item) => { serverTemplates[item.id] = item; });
  const select = $("server-template");
  const selected = select.value;
  select.textContent = "";
  (data.templates || []).forEach((item) => {
    const option = document.createElement("option");
    option.value = item.id;
    option.textContent = item.title;
    select.appendChild(option);
  });
  if (selected && serverTemplates[selected]) select.value = selected;
  if (!select.value) select.value = DEFAULT_SERVER_TEMPLATE;
  if (!serverReady) {
    serverReady = true;
    applyTemplate(select.value, false);
  } else if (select.value) {
    const template = serverTemplates[select.value];
    $("server-template-desc").textContent = template ? template.description : "";
    updateServerFields();
  }
  if (lastLikely) markLikely(lastLikely);
  serverItems = data.servers || [];
  renderServerList(serverItems);
  if (settingsSite && typeof refreshSiteStatus === "function") refreshSiteStatus();
}

async function loadServers() {
  try {
    const data = await api("/api/servers");
    renderServers(data);
  } catch (err) {
    showServerMessage("Cannot load local servers: " + err.message, true);
  }
}

async function pickServerFolder() {
  $("server-pick").disabled = true;
  try {
    const data = await api("/api/servers/folder", {});
    if (data.path) {
      $("server-folder").value = data.path;
      if (!$("server-file").value) await checkFolder();
    }
  } catch (err) {
    showServerMessage(err.message, true);
  }
  $("server-pick").disabled = false;
}

