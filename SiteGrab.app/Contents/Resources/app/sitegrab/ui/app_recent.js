let librarySites = [];
let librarySort = "modified";

function sortLibrarySites(sites) {
  const items = sites.slice();
  if (librarySort === "name") {
    items.sort((a, b) => String(a.name || "").localeCompare(
      String(b.name || ""), undefined, {numeric: true, sensitivity: "base"}));
  } else if (librarySort === "size") {
    items.sort((a, b) => (Number(b.size) || 0) - (Number(a.size) || 0)
      || String(a.name || "").localeCompare(String(b.name || "")));
  } else {
    items.sort((a, b) => (Number(b.modified) || 0) - (Number(a.modified) || 0));
  }
  return items;
}

function renderLibrary() {
  const list = $("recent");
  if (!list) return;
  list.textContent = "";
  const sites = sortLibrarySites(librarySites || []);
  if (typeof updateLibrarySearchView === "function") updateLibrarySearchView();
  if (!sites.length) {
    const empty = document.createElement("li");
    empty.className = "site-empty";
    empty.textContent = "No saved sites yet.";
    list.appendChild(empty);
    return;
  }
  sites.forEach((site) => {
    const row = document.createElement("li");
    row.className = "site-card";

    const main = document.createElement("div");
    main.className = "site-main";
    const heading = document.createElement("div");
    heading.className = "site-name";
    heading.textContent = site.name;
    main.appendChild(heading);
    if (site.read_only) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = "Read-only copy";
      heading.appendChild(document.createTextNode(" "));
      heading.appendChild(badge);
    }
    if (site.url) {
      const address = document.createElement("div");
      address.className = "site-url";
      address.textContent = site.url;
      main.appendChild(address);
    }
    const meta = document.createElement("div");
    meta.className = "site-meta";
    const date = document.createElement("span");
    date.className = "date";
    date.textContent = "Last updated: " + fmtDateShort(site.modified);
    date.title = fmtDate(site.modified);
    meta.appendChild(date);
    const size = document.createElement("span");
    size.className = "size";
    size.textContent = fmtBytes(site.size);
    meta.appendChild(size);
    if (site.server_ambiguous) {
      const choose = document.createElement("span");
      choose.className = "badge";
      choose.textContent = "Choose server";
      meta.appendChild(choose);
    } else if (site.server_file) {
      const linked = document.createElement("span");
      linked.className = "badge";
      linked.textContent = "Server: " + (site.server_name || "saved");
      meta.appendChild(linked);
    }
    if (siteConnectionIsRelay(site)) {
      const relayBadge = document.createElement("span");
      relayBadge.className = "badge";
      relayBadge.textContent = "Live relay";
      meta.appendChild(relayBadge);
    }
    main.appendChild(meta);
    row.appendChild(main);

    const actions = document.createElement("div");
    actions.className = "site-actions";
    const open = document.createElement("button");
    open.className = "primary small-btn";
    open.type = "button";
    open.textContent = "Open";
    open.setAttribute("aria-label", "Open " + site.name);
    open.addEventListener("click", () => openSiteEntry(site));
    actions.appendChild(open);

    const settings = document.createElement("button");
    settings.className = "ghost small-btn";
    settings.type = "button";
    settings.textContent = "Settings";
    settings.title = "Server settings for this saved site";
    settings.setAttribute("aria-label", "Settings for " + site.name);
    settings.addEventListener("click", () => openSiteSettings(site));
    actions.appendChild(settings);

    const update = document.createElement("button");
    update.className = "ghost small-btn";
    update.type = "button";
    update.textContent = "Update";
    update.title = "Update this saved site with its next update settings";
    update.setAttribute("aria-label", "Update " + site.name);
    update.addEventListener("click", () => updateSite(site));
    actions.appendChild(update);

    const more = document.createElement("details");
    more.className = "more-menu";
    const moreSummary = document.createElement("summary");
    moreSummary.textContent = "More";
    moreSummary.setAttribute("aria-label", "More actions for " + site.name);
    more.appendChild(moreSummary);
    const moreActions = document.createElement("div");
    moreActions.className = "more-actions";
    const folder = document.createElement("button");
    folder.className = "ghost small-btn";
    folder.type = "button";
    folder.textContent = "Show folder";
    folder.setAttribute("aria-label", "Show folder for " + site.name);
    folder.addEventListener("click", () => openPath(site.path));
    moreActions.appendChild(folder);
    const remove = document.createElement("button");
    remove.className = "ghost small-btn danger";
    remove.type = "button";
    remove.textContent = "Delete";
    remove.setAttribute("aria-label", "Delete " + site.name);
    remove.addEventListener("click", () => deleteSite(site.name, site.size, site.servers || []));
    moreActions.appendChild(remove);
    more.appendChild(moreActions);
    actions.appendChild(more);
    row.appendChild(actions);
    appendSiteChangeCard(row, site);
    list.appendChild(row);
  });
}

async function loadRecent() {
  const request = ++recentRequest;
  const finishFocus = recentReturnFocus;
  recentReturnFocus = false;
  const errorBox = $("recent-error");
  const retry = $("recent-retry");
  retry.disabled = true;
  try {
    const data = await api("/api/recent");
    if (request !== recentRequest) return;
    errorBox.classList.add("hidden");
    retry.disabled = false;
    librarySites = Array.isArray(data.sites) ? data.sites : [];
    const countBadge = $("nav-library-count");
    if (countBadge) {
      countBadge.textContent = String(librarySites.length);
      countBadge.classList.toggle("hidden", !librarySites.length);
    }
    if (typeof updateLibrarySearchNote === "function") updateLibrarySearchNote();
    renderLibrary();
    if (typeof refreshLibrarySearch === "function") refreshLibrarySearch();
    if (finishFocus) $("refresh").focus();
  } catch (err) {
    if (request !== recentRequest) return;
    librarySites = [];
    $("recent").textContent = "";
    retry.disabled = false;
    const detail = err && err.message ? err.message : "unknown error";
    errorBox.classList.remove("hidden");
    $("recent-error-text").textContent = "Saved sites could not load: "
      + detail + ". Check that SiteGrab is still open, then press Retry.";
    if (finishFocus) retry.focus();
  }
}

async function updateSite(site) {
  try {
    const data = await api("/api/recent/update", {name: site.name});
    showView("home");
    lastDiscovery = null;
    setPickerOpen(false);
    if (data.started) {
      const url = data.site_url || data.url || site.url || site.name;
      resetJobView(url);
      setStage("Downloading");
      setActivity("Updating the saved copy.");
      setState("Starting…");
      setBusy(true);
    } else {
      $("queue-message").textContent = "Update for " + site.name + " added to the queue.";
      $("queue-message").style.color = "";
    }
    startPolling();
  } catch (err) {
    alert(err.message);
  }
}

async function deleteSite(name, size, servers) {
  const label = name || "this saved site";
  let items = servers || [];
  try {
    const recent = await api("/api/recent");
    const site = (recent.sites || []).find((item) => item.name === name);
    if (site) items = site.servers || [];
  } catch (err) {
    /* use the server list from the row */
  }
  const running = items.filter((item) => item.running);
  const stopped = items.filter((item) => !item.running);
  let text = "Delete \"" + label + "\" (" + fmtBytes(size) + ")?\n\n";
  const runningNames = running.map((item) => "\"" + (item.name || item.file) + "\"").join(", ");
  const stoppedNames = stopped.map((item) => "\"" + (item.name || item.file) + "\"").join(", ");
  if (running.length === 1) {
    text += "The server " + runningNames + " is running for this folder. "
      + "It stops before the folder is deleted. Its server file stays saved.\n\n";
  } else if (running.length > 1) {
    text += "These servers are running for this folder: " + runningNames + ". "
      + "They stop before the folder is deleted. Their server files stay saved.\n\n";
  }
  if (stopped.length === 1) {
    text += "The saved server " + stoppedNames + " uses this folder. "
      + "Its server file stays saved.\n\n";
  } else if (stopped.length > 1) {
    text += "These saved servers use this folder: " + stoppedNames + ". "
      + "Their server file stays saved.\n\n";
  }
  text += "This removes only this saved site's folder and its files. "
    + "It cannot be undone.";
  if (!confirm(text)) return;
  try {
    await api("/api/recent/delete", {
      name: name,
      stop_servers: running.map((item) => item.file)
    });
    await loadRecent();
    if (running.length) loadServers();
    if (settingsSite && settingsSite.name === name) clearSiteSettings();
  } catch (err) {
    alert(err.message);
  }
}

async function openPath(path) {
  try {
    await api("/api/open", {target: "path", path});
  } catch (err) {
    alert(err.message);
  }
}

async function openSite(siteDir, startFile) {
  try {
    await api("/api/open", {target: "site-path", path: siteDir,
      start: startFile || ""});
  } catch (err) {
    alert(err.message);
  }
}

async function openSiteEntry(site) {
  if (site && site.server_ambiguous) {
    await openSiteSettings(site);
    return;
  }
  await openSite(site.path, site.start_file);
}

function siteConnectionIsRelay(site) {
  return !!site && (site.connection === "relay" || site.relay === true);
}

function siteSelectionLocked(site) {
  return !!(site && site.server_ambiguous);
}

function applySiteConnectionInfo(site, info) {
  if (!site || !info || !info.connection) return;
  const relay = info.connection === "relay" || info.relay === true;
  site.connection = relay ? "relay" : "saved";
  site.relay = relay;
}

function showSiteConnection(site, mode) {
  const row = $("server-connection-row");
  if (!row) return;
  if (!site) {
    row.classList.add("hidden");
    return;
  }
  const local = !mode || mode === "files" || mode === "relay";
  $("server-connection-choices").classList.toggle("hidden", !local);
  const note = $("server-connection-note");
  const locked = siteSelectionLocked(site);
  $("site-connection-saved").disabled = locked;
  $("site-connection-relay").disabled = locked;
  if (locked) {
    note.textContent = "Several server profiles use this folder. Choose one under Advanced before changing the connection.";
    note.classList.remove("hidden");
  } else if (local) {
    note.textContent = "";
    note.classList.add("hidden");
  } else if (mode === "open") {
    note.textContent = "Live site only opens the live address, so it needs internet. The saved-files choice does not apply.";
    note.classList.remove("hidden");
  } else {
    note.textContent = "This server type does not use the saved-files connection choice.";
    note.classList.remove("hidden");
  }
  const relay = siteConnectionIsRelay(site);
  $("site-connection-saved").checked = !relay;
  $("site-connection-relay").checked = relay;
  row.classList.remove("hidden");
}

async function saveSiteConnection(relay) {
  if (!settingsSite) return;
  const previous = siteConnectionIsRelay(settingsSite);
  const siteName = settingsSite.name;
  try {
    const data = await api("/api/recent/connection", {
      name: siteName, connection: relay ? "relay" : "saved",
    });
    applySiteConnectionInfo(settingsSite, data.site || {});
    if (Array.isArray(data.servers)) renderServers(data);
    const restartNote = data.restarted
      ? " The running local server restarted with the new connection."
      : (data.stopped_viewer
        ? " The running built-in viewer stopped. Press Open to use the new connection." : "");
    if (settingsSite.server_file) {
      const profile = (serverItems || []).find(
        (item) => item.file === settingsSite.server_file);
      if (profile) {
        editServer(profile, true);
        setSiteSettingsNote(settingsSite);
        populateSiteChoices(settingsSite, siteProfilesFor(settingsSite), profile.file);
      }
    }
    showSiteConnection(settingsSite, $("server-mode").value);
    refreshSiteStatus();
    if (siteConnectionIsRelay(settingsSite)) {
      showServerMessage("Connection for saved site \u201c" + settingsSite.name
        + "\u201d: Fill missing files from the live site. This needs internet."
        + restartNote);
    } else {
      showServerMessage("Connection for saved site \u201c" + settingsSite.name
        + "\u201d: Use saved files. Saved scripts can still make their own network requests. "
        + "The saved live address and cookies file are kept for later and are not used while the relay is off."
        + restartNote);
    }
    loadRecent();
  } catch (err) {
    if (settingsSite) {
      settingsSite.connection = previous ? "relay" : "saved";
      settingsSite.relay = previous;
    }
    await refreshSelectedSite();
    if (settingsSite) showSiteConnection(settingsSite, $("server-mode").value);
    showServerMessage(err.message, true);
    refreshSiteStatus();
    loadServers();
    loadRecent();
  }
}

function setSiteSettingsNote(site) {
  const note = $("server-site-note");
  if (!note) return;
  if (site) {
    note.textContent = "Settings for saved site \u201c" + site.name
      + "\u201d. Open uses this server configuration. Standalone profiles stay in this list.";
    note.classList.remove("hidden");
  } else {
    note.textContent = "";
    note.classList.add("hidden");
  }
}

function clearSiteSettings() {
  settingsSite = null;
  setSiteSettingsNote(null);
  showSiteConnection(null);
  const row = $("server-site-choice-row");
  if (row) row.classList.add("hidden");
  const choice = $("server-site-choice");
  if (choice) choice.textContent = "";
  siteProfileChoices = [];
  const config = $("site-server-config");
  if (config) config.textContent = "";
  const badge = $("site-server-badge");
  if (badge) badge.classList.add("hidden");
  const changesHost = $("site-changes");
  if (changesHost) {
    changesHost.textContent = "";
    changesHost.classList.add("hidden");
  }
}

function siteFolderKey(path) {
  return String(path || "").replace(/\/+$/, "");
}

function populateSiteChoices(site, profiles, selectedFile) {
  const row = $("server-site-choice-row");
  const select = $("server-site-choice");
  siteProfileChoices = profiles || [];
  if (!site || siteProfileChoices.length < 2) {
    select.textContent = "";
    row.classList.add("hidden");
    return;
  }
  select.textContent = "";
  const hasChoice = selectedFile
    && siteProfileChoices.some((item) => item.file === selectedFile);
  if (!hasChoice) {
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Choose a server profile";
    select.appendChild(placeholder);
  }
  siteProfileChoices.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.file;
    option.textContent = (item.name || item.file)
      + (item.running ? " (Running)" : " (Saved)");
    select.appendChild(option);
  });
  select.value = hasChoice ? selectedFile : "";
  row.classList.remove("hidden");
}

function siteProfilesFor(site) {
  const path = siteFolderKey(site.path);
  return (serverItems || []).filter(
    (item) => item.folder && siteFolderKey(item.folder) === path);
}

function siteProfileRecord(site) {
  if (!site || !site.server_file) return null;
  return (serverItems || []).find((item) => item.file === site.server_file) || null;
}

function updateSiteOverview(site) {
  if (!site) return;
  $("site-settings-title").textContent = "Settings for " + site.name;
  $("site-view-title").textContent = "Settings for " + site.name;
  $("site-url").textContent = site.url || "No original address saved";
  $("site-folder-view").textContent = site.path || "";
  $("site-size").textContent = fmtBytes(site.size);
  $("site-updated").textContent = fmtDate(site.modified);
  const startLabel = site.start || "No start page";
  $("site-start-view").textContent = startLabel;
  const badge = $("site-server-badge");
  if (badge) {
    const profile = siteProfileRecord(site);
    if (profile) {
      badge.textContent = profile.running ? "Server running" : "Server stopped";
      badge.classList.toggle("on", !!profile.running);
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }
}

function populateStartChoices(site) {
  const select = $("site-start-choice");
  const button = $("site-start-save");
  if (!select) return;
  select.textContent = "";
  const choices = Array.isArray(site && site.start_choices) ? site.start_choices.slice() : [];
  if (site && site.start && choices.indexOf(site.start) === -1) choices.unshift(site.start);
  if (!choices.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "No saved pages found";
    select.appendChild(option);
    select.disabled = true;
    button.disabled = true;
    return;
  }
  select.disabled = false;
  button.disabled = false;
  choices.forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.appendChild(option);
  });
  select.value = (site && site.start) || choices[0];
  const locked = siteSelectionLocked(site);
  select.disabled = locked;
  button.disabled = locked;
  select.title = locked ? "Choose a server profile under Advanced first." : "";
  button.title = locked ? "Choose a server profile under Advanced first." : "";
}

function fillNextUpdate(site) {
  const update = (site && site.update) || {};
  $("site-update-depth").value = update.depth !== undefined ? update.depth : 5;
  $("site-update-pages").value = update.pages !== undefined ? update.pages : 500;
  $("site-update-render").checked = update.render_js !== false;
  $("site-update-render-scroll").checked = !!update.render_scroll;
  $("site-update-render-scroll").disabled = !$("site-update-render").checked;
  const selected = Array.isArray(update.selected_pages) ? update.selected_pages : [];
  $("site-update-selected").value = selected.join("\n");
  const message = $("site-update-message");
  message.textContent = "";
  message.style.color = "";
}

function refreshSiteStatus() {
  const site = settingsSite;
  const status = $("site-server-status");
  if (!site || !status) return;
  updateSiteOverview(site);
  const profile = siteProfileRecord(site);
  const open = $("site-open");
  const start = $("site-start-server");
  const stop = $("site-stop-server");
  const note = $("site-opening-note");
  const config = $("site-server-config");
  if (profile) {
    const template = serverTemplates[profile.template];
    const kindLabel = template ? template.title : (profile.mode || "server");
    status.textContent = profile.running ? "Running on this Mac" : (profile.error ? "Needs attention" : "Stopped");
    status.classList.toggle("on", !!profile.running);
    open.hidden = false;
    open.classList.toggle("hidden", false);
    open.disabled = !!profile.error || profile.mode === "command";
    start.hidden = profile.mode === "open";
    start.classList.toggle("hidden", start.hidden);
    start.disabled = !!profile.error;
    stop.hidden = !profile.running;
    stop.classList.toggle("hidden", stop.hidden);
    stop.disabled = !profile.running;
    if (profile.running) {
      note.textContent = "The local server is running on this Mac. Press Open to view it, or Stop to stop it.";
    } else if (profile.mode === "open") {
      note.textContent = "This configuration opens the live website. It needs internet.";
    } else {
      note.textContent = "The local server is stopped. Press Open or Start to use it.";
    }
    if (config) {
      config.textContent = "Selected server configuration: " + (profile.name || profile.file)
        + " (" + kindLabel + ")" + (profile.running ? " - running." : " - stopped.");
    }
  } else {
    const viewing = !!site.viewer_running;
    status.textContent = viewing ? "Running on this Mac" : "Stopped";
    status.classList.toggle("on", viewing);
    open.hidden = false;
    open.classList.toggle("hidden", false);
    open.disabled = false;
    start.hidden = true;
    start.classList.add("hidden");
    start.disabled = true;
    stop.hidden = !viewing;
    stop.classList.toggle("hidden", !viewing);
    stop.disabled = !viewing;
    if (site.server_ambiguous) {
      note.textContent = "Several server profiles use this folder. Choose one under Advanced before changing the start page or connection.";
    } else if (viewing) {
      note.textContent = "The built-in local viewer is running on this Mac. Press Open to view it, or Stop to stop it.";
    } else {
      note.textContent = "No server profile is saved for this site. Press Open to use the built-in local viewer, or add a server under Advanced to choose a template.";
    }
    if (config) {
      config.textContent = "Selected server configuration: Built-in local viewer (no saved server profile)"
        + (viewing ? " - running." : " - stopped.");
    }
  }
}

async function refreshSelectedSite() {
  if (!settingsSite) return;
  try {
    const recent = await api("/api/recent");
    const found = (recent.sites || []).find((item) => item.name === settingsSite.name);
    if (found) {
      settingsSite = found;
      populateStartChoices(settingsSite);
      updateSiteOverview(settingsSite);
      showSiteConnection(settingsSite, $("server-mode").value);
      refreshSiteStatus();
      renderSettingsChangeCard(settingsSite);
    }
  } catch (err) {
    /* Keep the current values if the list cannot refresh. */
  }
}

async function saveSiteStart() {
  if (!settingsSite) return;
  const start = $("site-start-choice").value;
  if (!start) return;
  const button = $("site-start-save");
  const message = $("site-start-message");
  button.disabled = true;
  message.style.color = "";
  message.textContent = "Saving start page…";
  try {
    const data = await api("/api/recent/start", {name: settingsSite.name, start});
    settingsSite = data.site || settingsSite;
    const profile = siteProfileRecord(settingsSite);
    if (profile) {
      profile.start = settingsSite.start || start;
      if ($("server-file").value === profile.file) $("server-start").value = profile.start;
    }
    populateStartChoices(settingsSite);
    updateSiteOverview(settingsSite);
    message.textContent = "Saved. Open will use " + (settingsSite.start || start) + " first.";
    loadRecent();
    loadServers();
  } catch (err) {
    await refreshSelectedSite();
    message.textContent = err.message;
    message.style.color = "var(--err)";
  }
  button.disabled = siteSelectionLocked(settingsSite);
}

async function saveSiteUpdate() {
  if (!settingsSite) return;
  const button = $("site-update-save");
  const message = $("site-update-message");
  const selected = $("site-update-selected").value.split(/\n+/)
    .map((line) => line.trim()).filter(Boolean);
  const update = {
    depth: Number($("site-update-depth").value || 0),
    pages: Number($("site-update-pages").value || 500),
    render_js: $("site-update-render").checked,
    render_scroll: $("site-update-render-scroll").checked,
    selected_pages: selected,
  };
  button.disabled = true;
  message.style.color = "";
  message.textContent = "Saving next update settings…";
  try {
    const data = await api("/api/recent/update-settings", {
      name: settingsSite.name, update,
    });
    if (data.site) settingsSite = data.site;
    else settingsSite.update = data.update || update;
    fillNextUpdate(settingsSite);
    message.textContent = "Saved. These settings are used for the next update.";
    loadRecent();
  } catch (err) {
    message.textContent = err.message;
    message.style.color = "var(--err)";
  }
  button.disabled = false;
}

async function openSiteSettings(site) {
  let fresh = site;
  try {
    const recent = await api("/api/recent");
    const found = (recent.sites || []).find((item) => item.name === site.name);
    if (found) fresh = found;
    const data = await api("/api/servers");
    renderServers(data);
  } catch (err) {
    showServerMessage(err.message, true);
    return;
  }
  const profiles = siteProfilesFor(fresh);
  const profile = fresh.server_file
    ? (serverItems || []).find((item) => item.file === fresh.server_file) : null;
  if (profile) {
    settingsSite = fresh;
    editServer(profile, true);
    setSiteSettingsNote(fresh);
    showSiteConnection(fresh, profile.mode);
    populateSiteChoices(fresh, profiles, profile.file);
    showServerMessage("Settings for saved site \u201c" + fresh.name
      + "\u201d. Server: " + (profile.name || profile.file)
      + ". Press Save changes to keep changes, or Cancel edit to close.");
  } else if (profiles.length) {
    settingsSite = null;
    resetServerForm();
    settingsSite = fresh;
    setSiteSettingsNote(fresh);
    showSiteConnection(fresh, "files");
    populateSiteChoices(fresh, profiles, "");
    $("server-folder").value = fresh.path || "";
    $("server-name").value = fresh.name || "";
    showServerMessage("Several server profiles use the folder of \u201c" + fresh.name
      + "\u201d. Choose one in Configuration for this site. Open uses the one you choose.");
  } else {
    settingsSite = null;
    resetServerForm();
    settingsSite = fresh;
    setSiteSettingsNote(fresh);
    showSiteConnection(fresh, $("server-mode").value);
    populateSiteChoices(fresh, profiles, "");
    $("server-folder").value = fresh.path || "";
    $("server-name").value = fresh.name || "";
    showServerMessage("No server is saved for \u201c" + fresh.name
      + "\u201d. The folder check shows a likely setup. Press Add server to save it.");
    checkFolder();
  }
  $("site-settings-empty").classList.add("hidden");
  $("site-settings-body").classList.remove("hidden");
  ["site-overview", "site-opening", "site-connection", "site-next-update",
    "site-changes"].forEach((id) => {
    $(id).classList.remove("hidden");
  });
  updateSiteOverview(fresh);
  renderSettingsChangeCard(fresh);
  populateStartChoices(fresh);
  fillNextUpdate(fresh);
  $("site-start-message").textContent = "";
  $("site-start-message").style.color = "";
  refreshSiteStatus();
  showView("site", true);
}

function openStandaloneProfiles() {
  settingsSite = null;
  resetServerForm();
  showView("site", true);
  $("site-view-title").textContent = "Standalone server profiles";
  $("site-settings-title").textContent = "Standalone server profiles";
  $("site-settings-empty").classList.add("hidden");
  $("site-settings-body").classList.remove("hidden");
  ["site-overview", "site-opening", "site-connection", "site-next-update",
    "site-changes"].forEach((id) => {
    $(id).classList.add("hidden");
  });
  $("site-changes").textContent = "";
  $("site-advanced").classList.remove("hidden");
  $("server-site-note").classList.add("hidden");
  $("server-message").style.color = "";
  showServerMessage("Standalone server profiles are not linked to a saved site. Pick a folder, then press Add server.");
  loadServers();
}
