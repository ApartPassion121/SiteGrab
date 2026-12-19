let appPreferences = null;

function applyAppearance(appearance) {
  const look = appearance || {};
  const theme = look.theme === "light" || look.theme === "dark" ? look.theme : "system";
  if (theme === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", theme);
  const systemDark = typeof window.matchMedia === "function"
    && window.matchMedia("(prefers-color-scheme: dark)").matches;
  const dark = theme === "dark" || (theme === "system" && systemDark);
  document.querySelectorAll('meta[name="theme-color"]').forEach((meta) => {
    meta.setAttribute("content", dark ? "#111815" : "#f1f0ea");
  });
  const size = look.text_size === "small" || look.text_size === "large"
    ? look.text_size : "medium";
  document.documentElement.setAttribute("data-text-size", size);
}

function applyHomeOptions(options) {
  const opt = options || {};
  if (opt.depth !== undefined) $("depth").value = opt.depth;
  if (opt.pages !== undefined) $("pages").value = opt.pages;
  if (opt.threads !== undefined) $("threads").value = opt.threads;
  if (opt.wait !== undefined) $("wait").value = opt.wait;
  if (opt.external !== undefined) $("external").checked = !!opt.external;
  if (opt.overwrite !== undefined) $("overwrite").checked = !!opt.overwrite;
  if (opt.sitemap !== undefined) $("sitemap").checked = !!opt.sitemap;
  if (opt.ignore_robots !== undefined) $("ignore-robots").checked = !!opt.ignore_robots;
  if (opt.render_js !== undefined) $("render").checked = !!opt.render_js;
  if (opt.render_scroll !== undefined) $("render-scroll").checked = !!opt.render_scroll;
  if (opt.user_agent !== undefined) $("user-agent").value = opt.user_agent || "";
  if (opt.cookies !== undefined) $("cookies").value = opt.cookies || "";
  if (opt.include !== undefined) $("include").value = opt.include || "";
  if (opt.exclude !== undefined) $("exclude").value = opt.exclude || "";
  $("render-scroll").disabled = !$("render").checked;
}

function fillSettingsForm(data) {
  const prefs = (data && data.preferences) || {};
  const options = prefs.download_options || {};
  const appearance = prefs.appearance || {};
  $("settings-depth").value = options.depth !== undefined ? options.depth : 5;
  $("settings-pages").value = options.pages !== undefined ? options.pages : 500;
  $("settings-render").checked = options.render_js !== false;
  $("settings-render-scroll").checked = !!options.render_scroll;
  $("settings-render-scroll").disabled = !$("settings-render").checked;
  $("settings-external").checked = !!options.external;
  $("settings-threads").value = options.threads !== undefined ? options.threads : 8;
  $("settings-wait").value = options.wait !== undefined ? options.wait : 0;
  $("settings-overwrite").checked = !!options.overwrite;
  $("settings-sitemap").checked = options.sitemap !== false;
  $("settings-ignore-robots").checked = !!options.ignore_robots;
  $("settings-cookies").value = options.cookies || "";
  $("settings-user-agent").value = options.user_agent || "";
  $("settings-include").value = options.include || "";
  $("settings-exclude").value = options.exclude || "";
  $("settings-theme").value = appearance.theme || "system";
  $("settings-text-size").value = appearance.text_size || "medium";
  $("settings-browser").value = prefs.default_browser === "chrome" ? "chrome" : "system";
  $("settings-chrome").value = prefs.chrome_path || "";
  if ($("settings-folder")) $("settings-folder").textContent = (data && data.folder) || $("out").textContent;
  if ($("out") && data && data.folder) $("out").textContent = data.folder;
}

async function loadPreferences(applyHomeForm) {
  try {
    const data = await api("/api/preferences");
    appPreferences = data.preferences || {};
    applyAppearance(appPreferences.appearance);
    fillSettingsForm(data);
    if (applyHomeForm) applyHomeOptions(appPreferences.download_options);
    return data;
  } catch (err) {
    if ($("settings-message")) {
      $("settings-message").textContent = "Cannot read app settings: " + err.message;
      $("settings-message").style.color = "var(--err)";
    }
    return null;
  }
}

function previewAppearance() {
  applyAppearance({
    theme: $("settings-theme").value,
    text_size: $("settings-text-size").value,
  });
}

async function saveAppSettings() {
  const button = $("settings-save");
  const message = $("settings-message");
  button.disabled = true;
  message.style.color = "";
  message.textContent = "Saving app settings…";
  const options = {
    depth: Number($("settings-depth").value || 0),
    pages: Number($("settings-pages").value || 500),
    threads: Number($("settings-threads").value || 8),
    wait: Number($("settings-wait").value || 0),
    render_js: $("settings-render").checked,
    render_scroll: $("settings-render-scroll").checked,
    external: $("settings-external").checked,
    overwrite: $("settings-overwrite").checked,
    sitemap: $("settings-sitemap").checked,
    ignore_robots: $("settings-ignore-robots").checked,
    cookies: $("settings-cookies").value.trim(),
    user_agent: $("settings-user-agent").value.trim(),
    include: $("settings-include").value,
    exclude: $("settings-exclude").value,
  };
  const payload = {
    download_options: options,
    appearance: {
      theme: $("settings-theme").value,
      text_size: $("settings-text-size").value,
    },
    default_browser: $("settings-browser").value,
    chrome_path: $("settings-chrome").value.trim(),
  };
  try {
    const data = await api("/api/preferences", payload);
    appPreferences = data.preferences || {};
    applyAppearance(appPreferences.appearance);
    fillSettingsForm(data);
    applyHomeOptions(appPreferences.download_options);
    message.textContent = "Saved. These preferences apply to every site.";
  } catch (err) {
    previewAppearance();
    message.textContent = err.message;
    message.style.color = "var(--err)";
  }
  button.disabled = false;
}

async function restoreDefaults() {
  const button = $("restore-defaults");
  const message = $("settings-message");
  button.disabled = true;
  message.style.color = "";
  message.textContent = "Restoring defaults…";
  try {
    const data = await api("/api/preferences", {reset: true});
    appPreferences = data.preferences || {};
    applyAppearance(appPreferences.appearance);
    fillSettingsForm(data);
    applyHomeOptions(appPreferences.download_options);
    message.textContent = "Defaults restored. Saved sites and server profiles are unchanged.";
  } catch (err) {
    message.textContent = err.message;
    message.style.color = "var(--err)";
  }
  button.disabled = false;
}

async function changeDefaultFolder() {
  const button = $("settings-folder-change");
  const message = $("settings-folder-message");
  button.disabled = true;
  message.style.color = "";
  try {
    const data = await api("/api/folder", {});
    if (data.path) {
      $("out").textContent = data.path;
      $("settings-folder").textContent = data.path;
      message.textContent = "Default download folder changed. Existing saved sites stay in their folders.";
    }
  } catch (err) {
    message.textContent = err.message;
    message.style.color = "var(--err)";
  }
  button.disabled = false;
}

function siteSelectedProfile() {
  if (!settingsSite) return null;
  return (serverItems || []).find((item) => item.file === settingsSite.server_file) || null;
}

$("quit").addEventListener("click", async () => {
  if (!confirm("Quit SiteGrab? This page stops working.")) return;
  try { await api("/api/quit", {}); } catch (err) { /* leaving anyway */ }
  running = false;
  clearTimeout(timer);
  stopElapsedTimer();
  document.querySelector(".wrap").innerHTML =
    '<header class="head"><div class="logo" aria-hidden="true">↓</div><div>' +
    '<h1>SiteGrab is closed</h1>' +
    '<p class="tagline">You can close this browser tab.</p></div></header>' +
    '<main id="main" tabindex="-1"><p class="hint">SiteGrab is closed. ' +
    'You can close this browser tab.</p></main>';
});

$("nav-home").addEventListener("click", () => {
  showView("home", true);
  loadPreferences(false);
});
$("nav-library").addEventListener("click", () => {
  showView("library", true);
  loadRecent();
  loadPreferences(false);
  loadServers();
});
$("nav-settings").addEventListener("click", async () => {
  if (settingsSite) clearSiteSettings();
  showView("settings", true);
  await loadPreferences(false);
});
$("site-back").addEventListener("click", () => {
  clearSiteSettings();
  showView("library", true);
  loadRecent();
  loadServers();
});
$("settings-profiles").addEventListener("click", openStandaloneProfiles);
$("settings-folder-change").addEventListener("click", changeDefaultFolder);
$("settings-save").addEventListener("click", saveAppSettings);
$("restore-defaults").addEventListener("click", restoreDefaults);
$("settings-theme").addEventListener("change", previewAppearance);
$("settings-text-size").addEventListener("change", previewAppearance);
$("settings-render").addEventListener("change", () => {
  $("settings-render-scroll").disabled = !$("settings-render").checked;
  if (!$("settings-render").checked) $("settings-render-scroll").checked = false;
});
$("render").addEventListener("change", () => {
  $("render-scroll").disabled = !$("render").checked;
  if (!$("render").checked) $("render-scroll").checked = false;
});

$("library-search").addEventListener("input", () => {
  setLibrarySearchQuery($("library-search").value);
});
$("library-search-retry").addEventListener("click", () => {
  runLibrarySearch();
});
$("library-rebuild-index").addEventListener("click", () => {
  rebuildLibraryIndex();
});
$("library-sort").addEventListener("change", () => {
  librarySort = $("library-sort").value;
  renderLibrary();
});

$("site-open").addEventListener("click", async () => {
  if (!settingsSite) return;
  await openSiteEntry(settingsSite);
  await refreshSelectedSite();
});
$("site-start-server").addEventListener("click", async () => {
  const profile = siteSelectedProfile();
  if (!profile) return;
  $("site-start-server").disabled = true;
  await startServer(profile.file);
  refreshSiteStatus();
});
$("site-stop-server").addEventListener("click", async () => {
  if (!settingsSite) return;
  $("site-stop-server").disabled = true;
  const profile = siteSelectedProfile();
  if (profile) {
    await stopServer(profile.file);
    refreshSiteStatus();
    return;
  }
  try {
    const data = await api("/api/recent/stop-viewer", {name: settingsSite.name});
    settingsSite = data.site || settingsSite;
    refreshSiteStatus();
  } catch (err) {
    showServerMessage(err.message, true);
    refreshSiteStatus();
  }
});
$("site-start-save").addEventListener("click", saveSiteStart);
$("site-update-save").addEventListener("click", saveSiteUpdate);
$("site-update-render").addEventListener("change", () => {
  $("site-update-render-scroll").disabled = !$("site-update-render").checked;
  if (!$("site-update-render").checked) $("site-update-render-scroll").checked = false;
});

$("server-template").addEventListener("change", () => {
  applyTemplate($("server-template").value, true);
  showLiveOffer(false);
});
$("server-save-live").addEventListener("click", () => {
  saveLiveCopy($("server-target").value, $("server-cookies").value);
});
$("server-live-open").addEventListener("click", async () => {
  if (!lastLiveCopy) return;
  try {
    await api("/api/open", {target: "site-path", path: lastLiveCopy.site_dir,
      start: lastLiveCopy.start_file || ""});
  } catch (err) { showServerMessage(err.message, true); }
});
$("server-live-folder").addEventListener("click", async () => {
  if (!lastLiveCopy) return;
  try {
    await api("/api/open", {target: "path", path: lastLiveCopy.site_dir});
  } catch (err) { showServerMessage(err.message, true); }
});
$("server-refresh").addEventListener("click", loadServers);
$("server-pick").addEventListener("click", pickServerFolder);
$("server-folder").addEventListener("change", () => {
  if ($("server-folder").value.trim() && !$("server-file").value) checkFolder();
});
$("server-check").addEventListener("click", checkFolder);
$("server-starter").addEventListener("click", writeStarter);
$("server-save").addEventListener("click", saveServer);
$("server-cancel").addEventListener("click", () => {
  if (settingsSite) {
    const site = settingsSite;
    openSiteSettings(site);
  } else {
    resetServerForm();
  }
});
$("site-connection-saved").addEventListener("change", () => {
  if ($("site-connection-saved").checked) saveSiteConnection(false);
});
$("site-connection-relay").addEventListener("change", () => {
  if ($("site-connection-relay").checked) saveSiteConnection(true);
});
$("server-site-choice").addEventListener("change", async () => {
  const select = $("server-site-choice");
  const file = select.value;
  if (!settingsSite || !file) return;
  const current = (serverItems || []).find((item) => item.file === file)
    || siteProfileChoices.find((item) => item.file === file);
  if (!current) return;
  select.disabled = true;
  try {
    const data = await api("/api/servers/select", {
      site: settingsSite.name, file,
    });
    renderServers(data);
    const updated = (serverItems || []).find((item) => item.file === file) || current;
    settingsSite.server_file = file;
    settingsSite.server_name = updated.name || file;
    settingsSite.server_ambiguous = false;
    if (data.site && data.site.start) settingsSite.start = data.site.start;
    applySiteConnectionInfo(settingsSite, data.site || {});
    editServer(updated, true);
    setSiteSettingsNote(settingsSite);
    showSiteConnection(settingsSite, updated.mode);
    populateSiteChoices(settingsSite, siteProfilesFor(settingsSite), file);
    populateStartChoices(settingsSite);
    showServerMessage("Open for saved site \u201c" + settingsSite.name
      + "\u201d uses " + (updated.name || file)
      + ". Press Save changes to edit this configuration.");
    refreshSiteStatus();
    loadRecent();
  } catch (err) {
    showServerMessage(err.message, true);
  }
  select.disabled = false;
});
$("ai-enabled").addEventListener("change", () => {
  $("ai-fill").disabled = !$("ai-enabled").checked;
});
$("ai-save").addEventListener("click", saveAI);
$("ai-forget").addEventListener("click", forgetAI);
$("ai-fill").addEventListener("click", fillAI);
$("ai-apply").addEventListener("click", applyAI);

$("url").value = {{prefill}};
loadPreferences(true);
loadRecent();
loadServers();
loadAI();
poll();
